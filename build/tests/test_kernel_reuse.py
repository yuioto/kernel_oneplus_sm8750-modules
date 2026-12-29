#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the ACK cache check without compiling or changing a real kernel."""
import gzip
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest

BUILD = Path(__file__).resolve().parents[1]
RELEASE = "7.3.2-4k-gabcdef123456"


class KernelReuse(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.src = root / "common"
        self.out = root / "out"
        self.bin = root / "build"
        self.src.mkdir()
        self.bin.mkdir()
        self.env = dict(PATH=os.environ["PATH"], ROOT=str(root), KSRC=str(self.src),
                        KOUT=str(self.out), CLANG=shutil.which("true"), LC_ALL="C")
        for name in ("build.sh", "common.sh", "check_kernel.py",
                     "verify_dist.py", "gki_signing.py"):
            shutil.copy(BUILD / name, self.bin)
        for name in ("build_kernel", "build_modules", "build_dtbs", "pack_dist"):
            stub = self.bin / (name + ".sh")
            stub.write_text(f"#!/bin/sh\necho {name}\n")
            stub.chmod(0o755)
        self.makefile = self.src / "Makefile"
        self.makefile.write_text(f"kernelrelease:\n\t@echo '{RELEASE}'\n")
        config = b'CONFIG_LOCALVERSION="-4k"\nCONFIG_IKCONFIG=y\n'
        image = bytearray(64)
        image[56:60] = b"ARMd"
        struct.pack_into("<QQ", image, 16, 1 << 20, 2)
        image += b"\0\xffLinux version " + RELEASE.encode() + b" (test)\0"
        image += b"IKCFG_ST" + gzip.compress(config) + b"IKCFG_ED"
        self.inputs = {
            ".config": config,
            "arch/arm64/boot/Image": bytes(image).ljust(1 << 20, b"\0"),
            "Module.symvers": b"symbol\n",
            "include/config/auto.conf": b"CONFIG_LOCALVERSION_AUTO=y\n",
            "include/config/kernel.release": RELEASE.encode() + b"\n",
            "include/generated/utsrelease.h": f'#define UTS_RELEASE "{RELEASE}"\n'.encode(),
        }
        for name, data in self.inputs.items():
            path = self.out / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    def check_build(self, rebuild):
        proc = subprocess.run(["bash", self.bin / "build.sh"], env=self.env, text=True,
                              capture_output=True, timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        stages = ["build_modules", "build_dtbs", "pack_dist"]
        if rebuild:
            stages.insert(0, "build_kernel")
        self.assertEqual(proc.stdout.splitlines(), stages)

    def test_matching_or_missing_inputs(self):
        self.check_build(False)
        for name, saved in self.inputs.items():
            with self.subTest(name=name):
                path = self.out / name
                path.unlink()
                self.check_build(True)
                path.write_bytes(saved)

    def test_mismatched_outputs(self):
        for name, saved in self.inputs.items():
            if RELEASE.encode() in saved:
                with self.subTest(name=name):
                    path = self.out / name
                    old = RELEASE[:-3].encode() + b"old"
                    path.write_bytes(saved.replace(RELEASE.encode(), old))
                    self.check_build(True)
                    path.write_bytes(saved)

    def test_same_release_different_config(self):
        config = self.out / ".config"
        config.write_bytes(config.read_bytes() + b"CONFIG_TEST=y\n")
        self.check_build(True)
        config.write_bytes(self.inputs[".config"])
        image = self.out / "arch/arm64/boot/Image"
        original = image.read_bytes()
        for before, after in ((b"IKCFG_ST", b"missing!"), (b"IKCFG_ED", b"missing!"),
                              (b"ARMd", b"oops"), (b"\x1f\x8b", b"\x1f\x00")):
            with self.subTest(marker=before):
                image.write_bytes(original.replace(before, after))
                self.check_build(True)

    def test_checkout_or_query_changes(self):
        for command in ("echo " + RELEASE + "-dirty", "echo 7.3.2-4k-g987654321abc", "false"):
            with self.subTest(command=command):
                self.makefile.write_text(f"kernelrelease:\n\t@{command}\n")
                self.check_build(True)


if __name__ == "__main__":
    unittest.main()
