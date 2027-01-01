#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Local checks for the retired physical GSI routes and image bounds."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import boot_gsi_ram

HERE = Path(__file__).resolve().parent
PYTHON = [sys.executable, "-BO", HERE / "boot_gsi_ram.py"]
GSI = ["qemu-aarch64", HERE / "gsi_boot"]


def invoke(command):
    return subprocess.run(command, timeout=10, input=b"", capture_output=True, check=False)


class Tests(unittest.TestCase):
    def test_frontend(self):
        for flags in [[], ["image.img"], ["--exec-only"], ["--v", "file"],
                      ["--prep-only", "--vm", "file"], ["--prep-only"], ["--vm"],
                      ["--art", "file"], ["--prep-only", "--art", "file"],
                      ["--vm", "--vendor-ro", "file"], ["--prep-only", "/dev/null"],
                      ["--vm-init", "target", "image"], ["--vm-init", "target", "--log", "log"],
                      ["--vm", "--log", "log", "image"], ["--kernel-only"],
                      ["--kernel-only", "--probe-dir", "p", "system.img"],
                      ["--kernel-only", "--probe-dir", "p", "--vm"], ["--preflight", "--vm", "file"],
                      ["--kernel-only", "--verify-only", "--preflight", "--probe-dir", "p"],
                      ["--kernel-only", "--boot", "--preflight", "--probe-dir", "p"],
                      ["--kernel-only", "--boot", "--verify-only", "--probe-dir", "p"],
                      ["--prep-only", "--boot", "file"], ["--vm", "--boot", "file"],
                      ["--prep-only", "--packet", "m", "system.img"],
                      ["--vm", "--packet", "m", "system.img"],
                      ["--vm", "--abl", "17.0.0.101", "system.img"],
                      ["--kernel-only", "--probe-dir", "p", "--abl", "17.0.0.102", "--verify-only"],
                      ["--kernel-only", "--probe-dir", "p", "--packet", "/dev/null"],
                      ["--kernel-only", "--packet", "m", "--probe-dir", "p", "system.img"],
                      ["--kernel-only", "--art", "--probe-dir", "p"], ["--vm", "--probe-dir", "p", "f"]]:
            with self.subTest(flags=flags):
                result = invoke([*PYTHON, *flags])
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(b"usage:", result.stderr)

    def test_vm_init(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image, log = root / "gsi.img", root / "guest.log"
            image.write_bytes(b"test")
            prefix = ["boot_gsi_ram.py", "--vm-init", tmp, "--dist", tmp, "--kout", tmp]
            with patch.object(sys, "argv", [*prefix, "--log", str(log), str(image)]), \
                    patch.object(boot_gsi_ram.subprocess, "run") as run:
                self.assertEqual(boot_gsi_ram.main(), 0)
                self.assertEqual(run.call_count, 2)
                self.assertEqual(run.call_args_list[0].args[0], [*GSI, "--inspect", image])
                run.assert_called_with([
                    sys.executable, "-B", boot_gsi_ram.CHECK.with_name("check_init.py"),
                    "--gsi", image, "--log", log, "--dist", root.resolve(), "--kout", root.resolve(),
                    "--", root.resolve()], check=True)

            for options in (["--kernel-only", "--probe-dir", tmp], ["--vm"], ["--prep-only"],
                            ["--preflight"], ["--verify-only"], ["--packet", str(image)],
                            ["--probe-dir", tmp], ["--abl", "17.0.0.101"], ["--art"], [str(image)]):
                with self.subTest(opts=options), patch.object(sys, "stderr"), \
                        patch.object(sys, "argv", [*prefix, "--log", str(log), str(image), *options]), \
                        patch.object(boot_gsi_ram.subprocess, "run") as run:
                    with self.assertRaises(SystemExit) as error:
                        boot_gsi_ram.main()
                    self.assertEqual(error.exception.code, 2)
                    run.assert_not_called()

    def test_packet_forwarding(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            packet = root / "batch.ram"
            packet.write_bytes(b"mock")
            prefix = ["boot_gsi_ram.py", "--kernel-only", "--probe-dir", tmp,
                      "--dist", tmp, "--packet", str(packet)]
            abl = ["--abl", "17.0.0.101"]
            for options, action in [(["--verify-only"], []), (["--preflight"], ["--preflight"]),
                                    ([], []), (["--boot"], ["--boot"]), (["--verify-only", *abl], abl),
                                    (["--preflight", *abl], ["--preflight", *abl]),
                                    (abl, abl), (["--boot", *abl], ["--boot", *abl])]:
                with self.subTest(options=options), patch.object(sys, "argv", prefix + options), \
                        patch.object(boot_gsi_ram.subprocess, "run") as run:
                    run.return_value.returncode = 7
                    self.assertEqual(boot_gsi_ram.main(), 7)
                    run.assert_called_once_with([
                        sys.executable, "-B", boot_gsi_ram.ROOT / "build/ramtest/hummer/probe.py",
                        "--dist", root.resolve(), *action, "--packet", packet.absolute(), root.resolve()], check=False)
            link = root / "link"
            link.symlink_to(packet)
            self.assertEqual(invoke([*PYTHON, *prefix[1:-1], str(link), "--verify-only"]).returncode, 2)

    def test_argv(self):
        for flags in [[], ["--exec-only"], ["--vendor-ro"], ["--test-selinux"],
                      ["--prep-only", "--exec-only"], ["--selftest", "--exec-only"],
                      ["--inspect"], ["--random"]]:
            with self.subTest(flags=flags):
                result = invoke([*GSI, *flags])
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(b"Stock vendor", result.stderr)
        self.assertEqual(invoke(["qemu-aarch64", "-0", "gsi_exec", GSI[1]]).returncode, 2)
        self.assertEqual(invoke([*GSI, "--selftest"]).returncode, 0)

    def test_bounds(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "image"
            check = [*GSI, "--inspect", path]
            for data in (b"", b"\x3a\xff\x26\xed" + bytes(4092), bytes(4096)):
                path.write_bytes(data)
                self.assertEqual(invoke(check).returncode, 1)
            image = bytearray(4096)
            image[1024:1028] = bytes.fromhex("e2e1f5e0")
            image[1036] = 12
            image[1060] = 2
            path.write_bytes(image)
            self.assertEqual(invoke(check).returncode, 1)
            path.write_bytes(image + bytes(4096))
            self.assertEqual(invoke(check).returncode, 0)
            alias = Path(temp) / "link"
            alias.symlink_to(path)
            self.assertEqual(invoke([*PYTHON, "--prep-only", alias]).returncode, 2)
            pipe = Path(temp) / "pipe"
            os.mkfifo(pipe)
            for item in (alias, pipe, temp, "/dev/null"):
                self.assertEqual(invoke([*GSI, "--inspect", item]).returncode, 1)

    def test_no_legacy_trigger(self):
        for name in ("boot_gsi_ram.py", "gsi_boot.c"):
            data = (HERE / name).read_text()
            self.assertNotIn(".pid1_exec", data)
            for token in ("adbkey", "yukire_usb_ctl", "all_modules.yuk", "execve(",
                          "finit_module", "/dev/block", "remoteproc", "mount("):
                self.assertNotIn(token, data)


if __name__ == "__main__":
    os.umask(0o022)
    unittest.main()
