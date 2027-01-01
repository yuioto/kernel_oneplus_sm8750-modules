#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Exercise RAM boot state transitions with disconnected process and USB doubles."""
import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ramtest.hummer import probe as p

ID = "ba1234567890"
KERNEL = "7.3.2-4k-ga382fd866538"
LABEL = f"H73-{ID} {KERNEL} cpu8 4K ko72/72 e0.0 T38000 disk0"
DAILY = "6.6.118-android15-8-o-g08f0f5bb4af9-yukire-4k"
SERIAL = "testonly"
MODEL = "Qualcomm Technologies, Inc. Sun MTP,hummer"


class TestRAMBoot(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.image = self.base / "boot.img"
        self.image.write_bytes(b"test")
        self.usb = self.base / "usb"
        self.usb.mkdir()
        self.port = self.usb / "1-1"
        self.port.mkdir()
        self.state(p.ANDROID)
        self.answers = dict(p.VARS, **{"max-download-size": "805306368"})
        self.transactions = {"16777215": 1, "1": 1, "2": 1, "4": 0, "6 i32 1": 1, "7 i32 1": 1}
        self.props = f"PKR110\n_b\n1\n{DAILY}"
        self.board = MODEL + "\0"
        self.battery = "100\n325"
        self.layout = "36507222016\n2359296\n262144\n2097152\n0\n0"
        self.reserved = "880000000-88023ffff : reserved"
        self.abl = p.ABL_B["16.0.10.500"]
        self.ota = "PKR110_11.F.11_2110_202610310143"
        self.update = "onStatusUpdate(UPDATE_STATUS_IDLE (0), 0)"
        self.calls = []
        self.descriptor = LABEL
        self.unit = SERIAL
        self.fastboot_error = False
        self.boot_seen = False
        self.patch(p, "USB", self.usb)
        self.patch(p, "command", self.command)
        self.patch(p.time, "sleep", self.step)
        output = contextlib.redirect_stdout(io.StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)

    def patch(self, obj, name, value):
        fix = mock.patch.object(obj, name, value)
        fix.start()
        self.addCleanup(fix.stop)

    def state(self, ids, serial=SERIAL):
        for name, data in zip(("idVendor", "idProduct", "serial"), (*ids, serial)):
            (self.port / name).write_text(data)

    def step(self, _):
        if p.identity(self.port) == p.PROBE:
            self.state(p.ANDROID)
            self.boot_seen = True

    def command(self, *args, timeout=0, errors="strict"):
        self.calls.append(args)
        if args == ("adb", "-d", "get-serialno"):
            return SERIAL
        if args == ("fastboot", "devices"):
            return ""
        if args == ("fastboot", "devices", "-l"):
            return f"{self.unit} fastboot usb:1-1"
        self.assertEqual(args[1:3], ("-s", SERIAL))
        if args[0] == "fastboot":
            if args[3] == "getvar":
                return f"{args[4]}: {self.answers[args[4]]}\nFinished. Total time: 0.02s"
            if args[3:] == ("reboot",):
                self.state(p.ANDROID)
                return ""
            self.assertEqual(args[3:], ("boot", self.image))
            if self.fastboot_error:
                raise ValueError("transport failed")
            self.state(p.PROBE, "H73-" + ID)
            (self.port / "product").write_text(self.descriptor)
            return ""
        self.assertEqual(args[0], "adb")
        if args[3:] == ("reboot", "bootloader"):
            self.state(p.BOOTLOADER, self.unit)
            return ""
        self.assertEqual(args[3], "shell")
        cmd = args[4]
        if cmd.startswith("getprop ro.product"):
            return self.props
        if "/base/model" in cmd:
            return self.board
        if cmd == "getprop ro.build.version.ota":
            return self.ota
        if cmd == "su -c 'sha256sum /dev/block/by-name/abl_b'":
            return self.abl + "  /dev/block/by-name/abl_b"
        if "/sys/module/ramoops" in cmd:
            return self.layout
        if "/proc/iomem" in cmd:
            return self.reserved
        if "/sys/fs/pstore" in cmd:
            return f"HUMMER-SMOKE {ID} modules=72/72 first=0.0"
        if "service call " in cmd:
            tx = cmd.split(p.BOOT + " ")[1].rstrip("'")
            return f"Result: Parcel(\t00000000 {self.transactions[tx]:08x}   '........')"
        if "update_engine_client" in cmd:
            return self.update
        if cmd.startswith("cmd battery get level"):
            return self.battery
        if cmd == "getprop sys.boot_completed":
            return "1"
        if cmd == "getprop sys.user.0.ce_available":
            return "true"
        self.fail(cmd)

    def run_probe(self):
        p.run(self.image, ID, KERNEL, 72)

    def test_single_ram_boot(self):
        self.run_probe()
        self.assertTrue(self.boot_seen)
        self.assertEqual(sum("boot" in a for a in self.calls), 1)
        self.assertEqual(sum("reboot" in a for a in self.calls), 1)
        self.assertEqual(sum("getvar" in a for a in self.calls), len(p.VARS) + 1)
        self.assertEqual(sum("abl_b" in str(a) for a in self.calls), 2)

    def test_stock_abl_requires_explicit_version_and_matching_release(self):
        self.abl = p.ABL_B["17.0.0.101"]
        with self.assertRaisesRegex(ValueError, "unrecognized B bootloader"):
            self.run_probe()
        with mock.patch.object(self, "ota", "different"), self.assertRaisesRegex(ValueError, "ColorOS"):
            p.run(self.image, ID, KERNEL, 72, abl="17.0.0.101")
        with mock.patch.object(self, "abl", p.ABL_B[p.DEFAULT_ABL]), self.assertRaisesRegex(ValueError, "bootloader"):
            p.run(self.image, ID, KERNEL, 72, abl="17.0.0.101")
        self.assertFalse(any("reboot" in a for a in self.calls))
        self.calls.clear()
        p.run(self.image, ID, KERNEL, 72, abl="17.0.0.101")
        self.assertTrue(self.boot_seen)
        self.assertEqual(sum("abl_b" in str(a) for a in self.calls), 2)
        self.assertEqual(sum("getprop ro.build.version.ota" in a for a in self.calls), 2)

    def test_stock_abl_change_after_restart(self):
        self.abl = p.ABL_B["17.0.0.101"]
        step = self.step

        def changed(delay):
            step(delay)
            if self.boot_seen:
                self.abl = p.ABL_B[p.DEFAULT_ABL]

        with mock.patch.object(p.time, "sleep", changed), self.assertRaisesRegex(ValueError, "bootloader"):
            p.run(self.image, ID, KERNEL, 72, abl="17.0.0.101")
        self.assertTrue(self.boot_seen)

    def test_android_rejection(self):
        for attr, bad in (("props", self.props.replace("PKR110", "PKR100")),
                          ("props", self.props.replace("_b", "_a")), ("board", "Sun SoC"),
                          ("props", self.props.replace("6.6", "7.3")), ("abl", "no match"),
                          ("battery", "40\n370"), ("battery", "80\n400"),
                          ("battery", "100\n-1"), ("battery", "101\n380"),
                          ("update", "onStatusUpdate(UPDATE_STATUS_DOWNLOADING (3), 0.3)")):
            with (self.subTest(attribute=attr, bad=bad), mock.patch.object(self, attr, bad),
                  self.assertRaises(ValueError)):
                self.run_probe()
        self.assertFalse(any("reboot" in a or "boot" in a for a in self.calls))

    def test_console_requires_the_matching_daily_layout(self):
        for attr, value in (("reserved", "880000000-88023ffff : System RAM"),
                            ("layout", self.layout.replace("262144", "327680")),
                            ("layout", self.layout.replace("36507222016", "36507226112")),
                            ("layout", self.layout.replace("2097152", "0"))):
            with self.subTest(attr=attr, value=value), mock.patch.object(self, attr, value), self.assertRaises(ValueError):
                p.run(self.image, ID, KERNEL, 72, console=True)
        self.assertFalse(any("reboot" in a for a in self.calls))
        p.run(self.image, ID, KERNEL, 72, console=True)
        self.assertTrue(self.boot_seen)

    def test_console_is_scoped_and_cannot_substitute_for_usb(self):
        output = io.StringIO()
        marker = f"HUMMER-SMOKE {ID} modules=72/72 first=0.0"
        with mock.patch.object(p, "command", return_value=marker), contextlib.redirect_stdout(output):
            self.assertFalse(p.read_console(SERIAL, "123456789012"))
            self.assertEqual(output.getvalue(), "")
            with self.assertRaises(ValueError):
                p.read_console(SERIAL, "not a build")
        damaged = marker + "\nother log\nHUMMER-SMOKE abc\x1b[33m\ufffd"
        with mock.patch.object(p, "command", return_value=damaged), contextlib.redirect_stdout(output):
            self.assertTrue(p.read_console(SERIAL, ID))
            self.assertEqual(output.getvalue(), marker + "\nHUMMER-SMOKE abc?[33m?\n")
        self.descriptor = ""
        with self.assertRaisesRegex(ValueError, "descriptor missing"):
            p.run(self.image, ID, KERNEL, 72, console=True)
        self.assertTrue(self.boot_seen)

    def test_boot_control_blockers(self):
        for tx, value in self.transactions.items():
            with (self.subTest(tx=tx), mock.patch.dict(self.transactions, {tx: 1 - value}),
                  self.assertRaises(ValueError)):
                self.run_probe()
        self.assertFalse(any("reboot" in a for a in self.calls))

    def test_fastboot_blockers(self):
        for key in self.answers:
            with self.subTest(key=key), mock.patch.dict(self.answers, {key: "0"}):
                self.calls.clear()
                with self.assertRaises(ValueError):
                    self.run_probe()
                self.assertEqual(p.identity(self.port), p.ANDROID)
                self.assertFalse(any("boot" in a for a in self.calls))

    def test_replaced_phone(self):
        self.unit = "another"
        with self.assertRaisesRegex(ValueError, "same single"):
            self.run_probe()
        self.assertFalse(any(a[0] == "fastboot" and "-s" in a for a in self.calls))

    def test_transport_failure(self):
        self.fastboot_error = True
        with self.assertRaisesRegex(ValueError, "transport"):
            self.run_probe()
        self.assertEqual(p.identity(self.port), p.ANDROID)
        self.assertEqual(sum("boot" in a for a in self.calls), 1)

    def test_descriptor_required_after_return(self):
        self.descriptor = ""
        with self.assertRaisesRegex(ValueError, "descriptor"):
            self.run_probe()
        self.assertTrue(self.boot_seen)
        self.assertEqual(sum("abl_b" in str(a) for a in self.calls), 2)

    def test_descriptor_binding_and_health(self):
        for old, bad in ((ID, ID[:-1] + "4"), (KERNEL, "7.3.1"), ("cpu8", "cpu0"),
                         ("4K", "16K"), ("ko72", "ko71"), ("/72", "/73"),
                         ("e0.0", "e3.17"), ("38000", "90000"), ("disk0", "disk1")):
            with self.subTest(field=old), self.assertRaises(ValueError):
                p.result(LABEL.replace(old, bad), ID, KERNEL, 72)
        p.result(LABEL, ID, KERNEL, 72)

    def test_no_device_without_explicit_action(self):
        with (mock.patch.object(p, "check_files", return_value=()),
              mock.patch.object(sys, "argv", ["probe", "--dist", str(self.base), str(self.base)])):
            p.main()
        self.assertFalse(self.calls)


if __name__ == "__main__":
    os.umask(0o022)
    unittest.main()
