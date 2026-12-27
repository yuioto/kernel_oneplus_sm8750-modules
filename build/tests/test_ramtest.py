#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Offline checks for the PKR110 RAM test tools."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ramtest import android_cc, audio_probe, check_image, make_stage0
from ramtest import audit_platform as audit


class PlatformTests(unittest.TestCase):
    def test_workspace_layouts(self):
        with tempfile.TemporaryDirectory() as tmp:
            for path in ("kernel_oneplus_sm8750-modules", "kernel/oneplus/sm8750-modules",
                         "private/devices/oneplus/sm8750-modules"):
                with self.subTest(path=path):
                    root = Path(tmp).resolve() / path.split("/")[0]
                    build = root / path / "build"
                    (build / "ramtest").mkdir(parents=True)
                    (root / "build").symlink_to(build)
                    linked = root / "build/ramtest/android_cc.py"
                    with mock.patch.object(android_cc, "__file__", str(linked)):
                        self.assertEqual(android_cc.kernel_root(), root)

    def test_multiplexed_console(self):
        warning = "[    2.083714][    T1] workqueue: use another queue\n"
        event = "PKR110_VM binder=hwbinder protocol=8"
        for split in range(len(event) + 1):
            log = event[:split] + warning + event[split:] + "\n"
            self.assertEqual(check_image.guest_lines(log), [event])
        for output in (warning.replace("workqueue", "Kernel panic"),
                       warning.replace("workqueue", "Problem parsing in-kernel X.509 certificate list"),
                       "PKR110_VM_" + warning + "FAIL init\n",
                       "[    1.110000][    C0] module verification failed\n"):
            with self.assertRaises(ValueError):
                check_image.guest_lines(output)

    def test_stage0(self):
        normal = ["qcom-gki-compat.ko", "phy.ko", "dwc3-msm.ko"]
        full = [*normal, "qcom-glink-spss.ko", "nxp-nci.ko", "display.ko"]
        graph = {"qcom_gki_compat": set(), "phy": set(), "dwc3_msm": {"phy"},
                 "qcom_glink_spss": set(), "nxp_nci": set(), "display": {"nxp_nci"}}
        self.assertEqual(make_stage0.stage0(full, graph, normal[::-1]), normal)
        for extra in full[3:] + ["missing.ko", "phy.ko"]:
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                make_stage0.stage0(full, graph, [*normal, extra])
        for selected in ([], normal[:-1], [normal[0], normal[2]]):
            with self.subTest(selected=selected), self.assertRaises(ValueError):
                make_stage0.stage0(full, graph, selected)
        with self.assertRaises(ValueError):
            make_stage0.stage0(normal[::-1], graph, normal)

    def test_init(self):
        lines = list(audit.init_inventory(
            "# start vendor.soter \\\n"
            "service benign /system/bin/benign\n"
            "    interface aidl vendor.hardware.weaver/default\n"
            "    onrestart start vendor.qseecomd\n"
            "on init\n"
            "    exec -- /vendor/bin/\\\n"
            "        esepmdaemon\n"
            "    chmod 0600 /dev/bsg/ufs-bsg0\n"
            "    start normal # vendor.soter\n"
            "import /odm/etc/$" "{ro.boot.sku}.rc\n"))
        self.assertEqual([row["line"] for row in lines], [3, 4, 6, 8, 10])
        self.assertEqual([row.get("service") for row in lines], ["benign", "benign", None, None, None])
        self.assertEqual(lines[-1]["kind"], "dynamic import")

    def test_malformed(self):
        for text in ['service vendor.nfc', 'import ', 'import a b', 'start "', 'start \\', '\\']:
            with self.subTest(text=text), self.assertRaises(ValueError):
                list(audit.init_inventory(text))

    def test_components(self):
        for item in ("nxpnfc", "qseecomd", "weaver", "strongbox", "secure_element",
                     "gatekeeper", "keymint", "soter", "secureprocessor", "spcom",
                     "/dev/nq-nci", "/dev/p73", "/dev/bsg/ufs-bsg0", "esepmdaemon"):
            with self.subTest(name=item):
                self.assertTrue(list(audit.init_inventory(f"service example {item}")))
        self.assertFalse(list(audit.init_inventory("service ok /vendor/bin/qsap_qapeservice")))

    def test_vintf(self):
        xml = """<manifest>
          <hal><name>android.hardware.radio</name><fqname>IRadioModem/slot1</fqname></hal>
          <hal><name>android.hardware.security.keymint</name>
            <fqname>IKeyMintDevice/default</fqname><fqname>IKeyMintDevice/strongbox</fqname></hal>
          <hal><name>vendor.hw</name><interface><instance>eSE1</instance></interface></hal>
          <hal><name>vendor.another</name><interface><name>IGateKeeper</name></interface></hal>
        </manifest>"""
        matches = list(audit.declarations(xml))
        self.assertEqual(len(matches), 3)
        self.assertEqual(matches[0]["instances"], ["IKeyMintDevice/default", "IKeyMintDevice/strongbox"])
        self.assertFalse(list(audit.declarations("<compatibility-matrix/>")))
        for text in ["<other/>", "<manifest><hal/></manifest>", "<!DOCTYPE foo><manifest/>"]:
            with self.subTest(xml=text), self.assertRaises(ValueError):
                list(audit.declarations(text))

    def test_reverse_closure(self):
        modules = {"nxp_nci", "spcom", "provider", "intermediate", "client", "ok"}
        deps = {name: set() for name in modules}
        deps["spcom"].add("provider")
        deps["intermediate"].update(["spcom", "client"])
        deps["client"].add("intermediate")
        self.assertEqual(audit.excluded_modules(modules, deps),
                         ["client", "intermediate", "nxp_nci", "spcom"])

    def test_missing_or_linked_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for part in ("vendor", "odm"):
                for folder in ("init", "vintf"):
                    (root / part / "etc" / folder).mkdir(parents=True)
            with self.assertRaises(ValueError):
                audit.inspect_tree(root)
            for part in ("vendor", "odm"):
                (root / part / "etc/init/init.rc").write_text("on init\n")
                (root / part / "etc/vintf/manifest.xml").write_text("<manifest/>")
            (root / "vendor/etc/init/hw").symlink_to(root)
            (root / "vendor/etc/init/loop.rc").symlink_to("loop.rc")
            (root / "odm/etc/vintf/live.xml").symlink_to("/proc/does-not-exist")
            (root / "odm/etc/vintf/invalid.xml").write_text("<manifest>")
            (root / "odm/etc/init/invalid.rc").write_text("service")
            report = audit.inspect_tree(root)
            self.assertEqual(report["scanned"], {"init": 3, "vintf": 3})
            kinds = [row["kind"] for row in report["findings"]]
            self.assertEqual(kinds.count("unresolved file"), 3)
            self.assertEqual(kinds.count("unparsed"), 2)

    def test_ndk_selection(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict("os.environ", {}, clear=True):
            root = Path(directory)
            ndk = root / "ndk"
            tools = ndk / android_cc.HOST
            clang = tools / "bin/clang"
            clang.parent.mkdir(parents=True)
            clang.touch(mode=0o755)
            static = tools / "sysroot/usr/lib/aarch64-linux-android/libc.a"
            static.parent.mkdir(parents=True)
            static.touch()
            with mock.patch.dict("os.environ", {"ANDROID_NDK_HOME": str(ndk)}):
                self.assertEqual(android_cc.compiler()[0], clang)
                with self.assertRaises(ValueError):
                    android_cc.compiler(root / "missing")
                pre = root / "prebuilts"
                constants = root / "common/build.config.constants"
                constants.parent.mkdir()
                constants.write_text('CLANG_VERSION="r700000"\nAARCH64_NDK_TRIPLE=aarch64-linux-android35\n')
                legacy = pre / "clang/host/linux-x86/clang-r700000/bin/clang"
                legacy.parent.mkdir(parents=True)
                legacy.touch(mode=0o755)
                (pre / "ndk-r29").symlink_to(ndk)
                flags = android_cc.compiler(prebuilts=pre)
                self.assertEqual(flags[:2], [legacy, "--target=aarch64-linux-android35"])
                with self.assertRaises(ValueError):
                    android_cc.compiler(ndk=ndk, prebuilts=pre)
                (pre / "ndk-r30").symlink_to(ndk)
                with self.assertRaises(ValueError):
                    android_cc.compiler(prebuilts=pre)

    def test_audio_xml(self):
        plugin = b'<library libraryName="libfoo.so" method="registerService" />'
        odm = plugin.replace(b'libfoo', b'/odm/lib64/hw/libbar')
        xml = b"<libraries>" + plugin + odm + b"</libraries>"
        self.assertEqual(audio_probe.interfaces(xml), {"libfoo.so": "registerService",
                                                      "/odm/lib64/hw/libbar.so": "registerService"})
        for bad in (b"", b"<libraries/>", b"<bad>", b"<!DOCTYPE a>" + xml,
                    xml.replace(odm, plugin), xml.replace(b"/odm/", b"../"),
                    xml.replace(b"libfoo", b"/data/foo"), xml.replace(b"Service", b"&#10;"),
                    xml.replace(b"/hw/", b"/../"), xml.replace(b"method=", b"ignored="),
                    xml.replace(b"libfoo", b"libfoo&quot;"), xml + bytes(65536)):
            with self.subTest(data=bad[:95]), self.assertRaises(ValueError):
                audio_probe.interfaces(bad)

    def test_guest_report(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch("subprocess.run") as run, \
                mock.patch("builtins.print"):
            work = Path(directory)
            (work / "kernel.release").write_text("7.3.example\n")
            image = work / "system.img"
            image.write_bytes(bytes(1024))
            lines = ["PKR110_VM release=7.3.example arch=aarch64 page=4096",
                     "PKR110_VM mounted=erofs bytes=1024 read_only=1",
                     "PKR110_VM drivers=modules", "PKR110_VM cpu.uclamp.latency_sensitive=1",
                     "PKR110_VM cgroups=hybrid shares=20480 uclamp=1 memcg_depth=3 psi=1",
                     "PKR110_VM zram=lz4 bytes=4294967296 verified_pages=32",
                     "PKR110_VM Android init libraries resolved",
                     "PKR110_VM Android shell uid=65534", "PKR110_VM_PASS"]
            for name in ("binder", "hwbinder", "vndbinder"):
                lines.extend([f"PKR110_VM binder={name} protocol=8",
                              f"PKR110_VM ipc={name} rounds=32"])
            run.return_value.returncode = 0
            run.return_value.stdout = "\n".join(lines)
            check_image.run_guest(work, work, image)
            with self.assertRaisesRegex(ValueError, "BR_DEAD_REPLY"):
                check_image.run_guest(work, work, image, binder_lifecycle=True)
            run.return_value.stdout += "\nPKR110_VM binder lifecycle=reply,BR_DEAD_REPLY,reply peer_exit=73"
            check_image.run_guest(work, work, image, binder_lifecycle=True)
            self.assertEqual(run.call_args.args[0].count("-blockdev"), 1)
            for missing in lines:
                run.return_value.stdout = "\n".join(line for line in lines if line != missing)
                with self.subTest(missing=missing), self.assertRaises(ValueError):
                    check_image.run_guest(work, work, image)

            with self.assertRaises(ValueError):
                check_image.run_guest(work, work, image, art=True)
            runtime = [f"PKR110_VM APEX com.android.{name} read_only=1" for name in
                       ("runtime", "art", "i18n", "tzdata", "os.statsd", "tethering", "conscrypt")]
            runtime.append("PKR110_VM ART uid=65534 bits=64 icu=zh-CN tz=Asia/Shanghai thread=ok tmp=ok")
            run.return_value.stdout = "\n".join(lines + runtime)
            check_image.run_guest(work, work, image, art=True)
            command = run.call_args.args[0]
            self.assertEqual(command[command.index("-nic") + 1], "none")
            self.assertEqual(command.count("-blockdev"), 1)
            disk = json.loads(command[command.index("-blockdev") + 1])
            self.assertTrue(disk["read-only"] and disk["file"]["read-only"])
            self.assertEqual(disk["file"]["filename"], str(image))
            for missing in runtime:
                run.return_value.stdout = "\n".join(lines + [line for line in runtime if line != missing])
                with self.subTest(missing=missing), self.assertRaises(ValueError):
                    check_image.run_guest(work, work, image, art=True)

            images = work / "IMAGES"
            images.mkdir()
            libraries = {"libfoo.so": "registerPlugin"}
            audio = work, libraries
            reports = ["PKR110_VM audio=libfoo.so entry=registerPlugin",
                       "PKR110_VM audio service libraries resolved",
                       "PKR110_VM audio uid=65534 plugins=1 oprec=ok"]
            with self.assertRaisesRegex(ValueError, "requires ART"):
                check_image.run_guest(work, work, image, audio=audio)
            for size, part in enumerate(("vendor", "odm"), 1):
                with self.assertRaisesRegex(ValueError, f"{part}.img"):
                    check_image.run_guest(work, work, image, art=True, audio=audio)
                (images / f"{part}.img").write_bytes(bytes(size * 4096))
                reports.append(f"PKR110_VM {part}=erofs bytes={size * 4096} read_only=1")
            run.return_value.stdout = "\n".join(lines + runtime + reports)
            check_image.run_guest(work, work, image, art=True, audio=audio)
            command = run.call_args.args[0]
            disks = [json.loads(command[i + 1]) for i, v in enumerate(command) if v == "-blockdev"]
            self.assertEqual([d["node-name"] for d in disks], ["system", "vendor", "odm"])
            for disk in disks:
                self.assertTrue(disk["read-only"] and disk["file"]["read-only"])
                self.assertTrue(any(f",serial={disk['node-name']}," in str(x) for x in command))
            with self.assertRaisesRegex(ValueError, "requires vendor"):
                check_image.run_guest(work, work, image, art=True, health=True)
            with self.assertRaisesRegex(ValueError, "health AIDL"):
                check_image.run_guest(work, work, image, art=True, audio=audio, health=True)
            run.return_value.stdout += ("\nPKR110_VM health time_to_full=10"
                                        "\nPKR110_VM health AIDL v5 current=12 overflow=2 invalid=1 "
                                        "average=120000 capacity=52 full=6100000\n")
            check_image.run_guest(work, work, image, art=True, audio=audio, health=True)
            for missing in reports:
                run.return_value.stdout = "\n".join(lines + runtime + [s for s in reports if s != missing])
                with self.subTest(missing=missing), self.assertRaises(ValueError):
                    check_image.run_guest(work, work, image, art=True, audio=audio)
            (images / "odm.img").write_bytes(b"\x3a\xff\x26\xed")
            with self.assertRaisesRegex(ValueError, "sparse"):
                check_image.run_guest(work, work, image, art=True, audio=audio)

            report = "\n".join(lines).replace("drivers=modules", "drivers=builtin")
            run.return_value.stdout = report.replace("latency_sensitive=1", "latency_sensitive=absent")
            check_image.run_guest(work, work, image, upstream=True)
            with self.assertRaises(ValueError):
                check_image.run_guest(work, work, image)
            run.return_value.stdout = run.return_value.stdout.replace("builtin", "modules")
            with self.assertRaises(ValueError):
                check_image.run_guest(work, work, image)
            with self.assertRaises(ValueError):
                check_image.run_guest(work, work, image, upstream=True)

    def test_guest_timeout(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch("subprocess.run") as run, \
                mock.patch("builtins.print") as log:
            root = Path(directory)
            image = root / "system.img"
            image.write_bytes(bytes(1024))
            for art, limit in ((False, 90), (True, 240)):
                run.side_effect = subprocess.TimeoutExpired("qemu", limit, output=b"last line \xff")
                with self.assertRaisesRegex(ValueError, f"system.img: guest timeout after {limit}s"):
                    check_image.run_guest(root, root, image, art=art)
                self.assertEqual(run.call_args.kwargs["timeout"], limit)
                log.assert_called_with("last line \ufffd", file=sys.stderr)

    def test_cpio_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(ValueError):
                check_image.cpio_tool(root)
            for folder in ("usr", "scripts"):
                script = root / folder / "gen_init_cpio"
                script.parent.mkdir()
                script.touch(mode=0o755)
                self.assertEqual(check_image.cpio_tool(root), script)

    def test_no_external_modules(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            (out / ".config").write_text("CONFIG_VIRTIO_BLK=m\n")
            with self.assertRaisesRegex(ValueError, "VIRTIO_BLK"):
                check_image.upstream_image(out)
            args = mock.Mock(kout=out, dist=None)
            with mock.patch.object(check_image.android_cc, "build"), \
                    mock.patch.object(check_image, "cpio_tool"), mock.patch("subprocess.run"):
                check_image.make_ramdisk(args, out, upstream=True)
            self.assertNotIn(".ko", (out / "initramfs.list").read_text())
            self.assertEqual(list(out.glob("*.ko")), [])

    def test_runtime_is_optional(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch("subprocess.run"), \
                mock.patch.object(check_image, "cpio_tool"), \
                mock.patch.object(check_image.android_cc, "build") as cc, \
                mock.patch.object(check_image, "build_probe") as probe:
            work = Path(directory)
            args = mock.Mock(kout=work, dist=None)
            entries = work / "initramfs.list"
            check_image.make_ramdisk(args, work, upstream=True)
            probe.assert_not_called()
            self.assertNotIn("probe.dex", entries.read_text())
            self.assertNotIn("-DPKR110_VM_ART", cc.call_args.kwargs["cflags"])
            check_image.make_ramdisk(args, work, upstream=True, art=True)
            probe.assert_called_once_with(work)
            self.assertIn("file /probe.dex classes.dex 444 0 0", entries.read_text())
            self.assertIn("-DPKR110_VM_ART", cc.call_args.kwargs["cflags"])
            self.assertIn("-DPKR110_VM_MAINLINE", cc.call_args.kwargs["cflags"])
            self.assertNotIn(".ko", entries.read_text())

    def test_health_guest(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch("subprocess.run"), \
                mock.patch.object(check_image, "cpio_tool"), \
                mock.patch.object(check_image.android_cc, "build") as cc, \
                mock.patch.object(check_image, "build_probe"):
            work = Path(directory)
            args = mock.Mock(kout=work, dist=None)
            path = work / "probe"
            with self.assertRaisesRegex(ValueError, "vendor mounts"):
                check_image.make_ramdisk(args, work, upstream=True, art=True, health=path)
            data = bytearray(64)
            data[:6] = b"\x7fELF\x02\x01"
            data[16:20] = b"\x03\x00\xb7\x00"
            for bad in (b"", bytes(64), bytes(data), bytes((1 << 20) + 1)):
                path.write_bytes(bad)
                with self.assertRaises(ValueError):
                    check_image.copy_health_probe(path, work / "health")
            data[25] = 0x80
            path.write_bytes(data)
            check_image.make_ramdisk(args, work, upstream=True, art=True, audio=True, health=path)
            self.assertIn("-DPKR110_VM_HEALTH", cc.call_args.kwargs["cflags"])
            self.assertIn("file /health health 555 0 0", (work / "initramfs.list").read_text())
            path.unlink()
            self.assertEqual((work / "health").read_bytes(), data)

    def test_nonraw_input(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch("subprocess.run") as run:
            work = Path(directory)
            image = work / "system.img"
            for item in (work, image):
                with self.assertRaises(ValueError):
                    check_image.run_guest(work, work, item)
            image.write_bytes(b"\x3a\xff\x26\xed")
            with self.assertRaises(ValueError):
                check_image.run_guest(work, work, image)
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
