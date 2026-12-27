# SPDX-License-Identifier: GPL-2.0-only
"""Simulate sysfs discovery and post-transfer supervision. No access to physical ports."""

import io
import os
import pty
import select
import sys
import tempfile
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest import SkipTest, TestCase, main, skipUnless
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ramtest.hummer import probe, smoke_stage, transfer
from ramtest.hummer import ram_sign as s

key = "0123456789ab"
release = "7.3.2-4k-ga382fd866538"
label = "H73-" + key + " " + release + " cpu8 4K ko74/74 e0.0 T35000 disk0"


class TestDiscovery(TestCase):
    def setUp(self):
        w = tempfile.TemporaryDirectory()
        self.addCleanup(w.cleanup)
        self.root = Path(w.name)
        self.usb = self.root / "device"
        self.usb.mkdir()
        for attr, data in {"idVendor": "1d6b", "idProduct": "0104", "serial": "H73-" + key}.items():
            (self.usb / attr).write_text(data + "\n")
        self.tty = self.root / "tty"
        self.tty.mkdir()
        self.node = self.usb / "1.1/tty/ttyACM9"
        self.node.mkdir(parents=True)
        (self.tty / "ttyACM9").symlink_to(self.node)
        other = self.root / "unrelated"
        other.mkdir()
        (self.tty / "ttyACM1").symlink_to(other)
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        st = os.fstat(slave)
        self.master = master
        (self.node / "dev").write_text(f"{os.major(st.st_rdev)}:{os.minor(st.st_rdev)}")
        real = os.open

        def open_device(path, flags):
            self.assertEqual(path, "/dev/ttyACM9")
            return real(os.ttyname(slave), flags)

        ctx = ExitStack()
        self.addCleanup(ctx.close)
        self.opener = ctx.enter_context(patch.object(transfer.os, "open", side_effect=open_device))
        ctx.enter_context(
            patch.object(
                transfer,
                "Path",
                side_effect=lambda path: self.tty if path == "/sys/class/tty" else Path(path),
            )
        )

    def test_raw(self):
        fd = transfer.serial(self.usb, key)
        self.addCleanup(os.close, fd)
        expected = bytes(range(256)) * 6
        link = transfer.Channel(fd, 1)
        link.send(expected)
        self.assertTrue(select.select([self.master], [], [], 1)[0])
        self.assertEqual(os.read(self.master, 4096), expected)
        os.write(self.master, b"ONE\nTWO\n")
        link.expect("ONE")
        link.expect("TWO")
        os.write(self.master, b"BAD\x01\n")
        with self.assertRaises(ValueError):
            link.line()

    def test_wrong_serial(self):
        with self.assertRaises(ValueError):
            transfer.serial(self.usb, "ffffffffffff")
        self.opener.assert_not_called()

    def test_ambiguous(self):
        (self.tty / "ttyACM8").symlink_to(self.node)
        with self.assertRaises(ValueError):
            transfer.serial(self.usb, key)
        self.opener.assert_not_called()

    def test_mismatch(self):
        (self.node / "dev").write_text("0:0")
        with self.assertRaises(ValueError):
            transfer.serial(self.usb, key)

    def test_follow(self):
        info = {"product": label, "serial": "H73-" + key, "configuration": "test"}
        for clean in (True, False):
            info["product"] = label if clean else label.replace("disk0", "disk1")
            with (
                patch.object(
                    probe, "identity", side_effect=[probe.PROBE, probe.PROBE, probe.ANDROID]
                ),
                patch.object(probe, "field", side_effect=lambda p, k: info[k]),
                patch.object(transfer, "serial", side_effect=OSError("unavailable")) as mock,
            ):
                product, failed = probe.observe(self.usb, key, release, 74, [("test", b"")])
                self.assertEqual(product, info["product"])
                self.assertIsNotNone(failed)
                self.assertEqual(mock.call_count, 1 if clean else 0)


class Link:
    def __init__(self, lines):
        self.responses = iter(lines)
        self.sent = []

    def line(self):
        return next(self.responses)

    def expect(self, expected):
        if self.line() != expected:
            raise ValueError("wrong acknowledgement")

    def send(self, data):
        self.sent.append(data)


class BatchTest(TestCase):
    def fixture(self, group):
        entries = [(n, b"sig", n.encode()) for n in sorted(s.GROUPS[group])]
        count = len(entries)
        responses = [f"READY {key} {count}"]
        responses += [f"VERIFIED {i} {n} {len(data)}" for i, (n, _, data) in enumerate(entries)]
        responses += [f"LIVE {i} {n} errno=0 live=1 ms=2" for i, (n, _, _) in enumerate(entries)]
        if s.GROUPS[group] & s.RADIO:
            responses.append("BUS uart=1 bt=1 rc=1 cnss=1 pci=1 wlan=1")
        responses.append(f"DONE {key} {count} disk=0 temp=40000 project=1 ipc=1")
        return s.Batch(b"MANIFEST", entries), responses

    def test_exact_order(self):
        for group in s.GROUPS:
            batch, lines = self.fixture(group)
            link = Link(lines)
            transfer.exchange(link, key, batch)
            self.assertEqual(
                link.sent,
                [
                    f"H73/{key}/s\n".encode(), batch.manifest,
                    *(d for _, sig, raw in batch.entries for d in (sig, raw)),
                    f"LOAD/{key}\n".encode(),
                    f"ACK/{key}\n".encode(),
                ],
            )

    def test_no_commit_on_rejection(self):
        batch, lines = self.fixture("wireless")
        for i in range(len(batch.entries) + 1):
            link = Link([*lines[:i], "REJECT"])
            with self.subTest(i=i), self.assertRaises(ValueError):
                transfer.exchange(link, key, batch)
            self.assertNotIn(f"LOAD/{key}\n".encode(), link.sent)

    def test_binding(self):
        batch, lines = self.fixture("wireless")
        for name in ("uart", "bt", "rc", "cnss", "pci", "wlan", "project"):
            replies = [line.replace(f"{name}=1", f"{name}=0") for line in lines]
            if name == "bt":
                replies.insert(-1, "BT node=1 driver=1 waiting=1 deferred=1 source=dev stage=dt err=-517")
            failed = Link(replies)
            with self.subTest(node=name), self.assertRaises(ValueError):
                transfer.exchange(failed, key, batch)
            self.assertEqual(failed.sent[-1], f"ACK/{key}\n".encode())

    def test_invalid_final(self):
        batch, lines = self.fixture("providers")
        for src, dst in (
            ("disk=0", "disk=1"),
            ("40000", "90000"),
            ("ipc=1", "ipc=0"),
            ("live=1", "live=0"),
            ("errno=0", "errno=19"),
            ("DONE " + key, "DONE abc"),
        ):
            link = Link([line.replace(src, dst) for line in lines])
            with self.subTest(field=dst), self.assertRaises(ValueError):
                transfer.exchange(link, key, batch)

    def test_reject_hardware(self):
        self.assertFalse(s.ALLOWED & {"ufs_qcom", "ufshcd_crypto_qti", "phy_qcom_ufs",
                                      "nfc", "nxp_nci", "spcom", "spss_utils", "qcom_spss",
                                      "qseecom_dlkm", "open_dice", "oplus_bsp_uff_fp_driver"})
        self.assertEqual(set().union(*s.GROUPS.values()), s.ALLOWED)
        self.assertTrue(0 < len(s.ALLOWED) < 256)


@skipUnless(os.environ.get("TEST_DIST"), "set TEST_DIST to a verified module release")
class SignatureTest(TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import cryptography  # noqa: F401
        except ImportError:
            raise SkipTest("install cryptography for USB signing") from None
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.out = Path(cls.tmp.name)
        keys = cls.out / "keys"
        s.new_key(keys)
        cls.pub = s.public_key((keys / "hummer.pub").read_bytes())
        cls.sec = s.private_key(keys / "hummer.pem", cls.pub)
        (cls.out / "verify.pem").write_bytes((keys / "hummer.pub").read_bytes())
        cls.dist = Path(os.environ["TEST_DIST"])
        cls.recipe = smoke_stage.recipe(cls.dist.resolve(), cls.out, stream=True)
        _, _, cls.base, header, cls.cat = cls.recipe
        (cls.out / "smoke_modules.h").write_text(header)
        cls.packet = s.make(cls.cat, cls.sec, ["btpower"], [])

    def test_dynamic_order(self):
        for names in [s.GROUPS["providers"], s.GROUPS["wireless"], {"oplus_project"}, {"btpower"}]:
            order = s.select(self.cat, names)
            have = set()
            for name in order:
                self.assertTrue(self.cat.deps[name] <= have)
                have.add(name)
            self.assertTrue(names <= have)
            self.assertEqual(len(order), len(have))
        self.assertEqual(s.select(self.cat, s.ALLOWED), self.cat.order)
        self.assertFalse(set(self.base) & {p.name for p in self.cat.paths.values()})

    def test_public_listing(self):
        output = io.StringIO()
        args = ["ram_sign.py", "list", "--dist", str(self.dist), "--image", str(self.out)]
        with patch.object(sys, "argv", args), patch.object(s, "private_key") as signer, \
                patch.object(smoke_stage, "recipe", return_value=self.recipe), redirect_stdout(output):
            s.main()
        signer.assert_not_called()
        rows = [r.split("\t") for r in output.getvalue().splitlines()[1:]]
        self.assertEqual([r[2] for r in rows], self.cat.order)
        self.assertEqual(sum(r[1] == "build" for r in rows), 48)
        self.assertEqual(sum(r[1] == "pinned" for r in rows), 62)
        for i, (idx, mode, name, filename, sha) in enumerate(rows, 1):
            self.assertEqual(idx, str(i))
            self.assertEqual(filename, self.cat.paths[name].name)
            self.assertEqual(sha, self.cat.hashes[name].hex())
            if name == "gpio_shared_proxy":
                self.assertEqual(mode, "pinned")

    def test_peach_gpio_supplier(self):
        for target in ("btpower", "cnss2", "qca_cld3_peach_v2"):
            order = s.select(self.cat, [target])
            self.assertLess(order.index("gpio_shared_proxy"), order.index(target))
        selected = s.select(self.cat, s.GROUPS["wireless"])
        self.assertEqual(len(selected), 28)
        with self.assertRaisesRegex(ValueError, "missing dependency"):
            s.compatible(self.cat, {n: self.cat.paths[n].read_bytes() for n in selected
                                    if n != "gpio_shared_proxy"})

    def test_signature(self):
        batch = s.decode(self.cat, self.packet)
        self.assertEqual([n for n, _, _ in batch.entries], s.select(self.cat, ["btpower"]))
        for offset in (0, 6, s.PREFIX.size, len(batch.manifest)-1, len(batch.manifest), -1):
            modified = bytearray(self.packet)
            modified[offset] ^= 1
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                s.decode(self.cat, bytes(modified))
        for bad in (self.packet[:-1], self.packet + b"x", b""):
            with self.assertRaises(ValueError):
                s.decode(self.cat, bad)

    def test_keys(self):
        with self.assertRaises(FileExistsError):
            s.new_key(self.out / "keys")
        other = self.out / "other"
        s.new_key(other)
        with self.assertRaises(ValueError):
            s.private_key(other / "hummer.pem", self.pub)
        (other / "hummer.pem").chmod(0o640)
        with self.assertRaises(ValueError):
            s.private_key(other / "hummer.pem", s.public_key((other / "hummer.pub").read_bytes()))

    def test_selection(self):
        for names in ([], ["ufs_qcom"], ["nxp_nci"], ["qcom_scm"], ["../btpower"]):
            with self.subTest(names=names), self.assertRaises(ValueError):
                s.select(self.cat, names)
        with self.assertRaises(ValueError):
            s.make(self.cat, self.sec, ["btpower"], [self.cat.paths["oplusboot"]])
        path = self.cat.paths["btpower"]
        with self.assertRaises(ValueError):
            s.make(self.cat, self.sec, ["btpower"], [path, path])
        with self.assertRaises(ValueError):
            s.compatible(self.cat, {"btpower": path.read_bytes()})

    def test_wrong_identity(self):
        target = self.out / "btpower.ko"
        target.write_bytes(self.cat.paths["oplusboot"].read_bytes())
        with self.assertRaisesRegex(ValueError, "changed name"):
            s.make(self.cat, self.sec, ["btpower"], [target])
        target.write_bytes(self.cat.paths["btpower"].read_bytes().replace(b"vermagic=7.", b"vermagic=6."))
        with self.assertRaisesRegex(ValueError, "changed vermagic"):
            s.make(self.cat, self.sec, ["btpower"], [target])
        pinned = self.out / self.cat.paths["bluetooth"].name
        pinned.write_bytes(self.cat.paths["bluetooth"].read_bytes() + b"\0")
        with self.assertRaisesRegex(ValueError, "immutable GKI"):
            s.make(self.cat, self.sec, ["bluetooth"], [pinned])


if __name__ == "__main__":
    main()
