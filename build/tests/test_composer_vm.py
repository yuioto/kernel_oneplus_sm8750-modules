# SPDX-License-Identifier: GPL-2.0-only
"""Check the Hummer Composer3 probe without starting a vendor executable."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ramtest import check_image, composer_probe as probe

RC = f"service {probe.SERVICE} /vendor/{probe.BINARY}\n    class hal animation\n".encode()
XML = b"""<manifest version="8.0" type="device"><hal format="aidl">
    <name>android.hardware.graphics.composer3</name>
    <version>3</version><fqname>IComposer/default</fqname>
</hal></manifest>"""
ELF = b"\x7fELF\x02\x01" + bytes(10) + b"\x03\0\xb7\0" + bytes(4) + b"\x80" + bytes(39)
ROWS = [f"\t{lib} => {folder}/{lib} (0x123456)" for lib, folder in probe.PROVIDERS.items()]
LISTING = [probe.BEGIN, *ROWS, probe.END]


class ComposerTests(unittest.TestCase):
    def test_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, data in ((probe.RC, RC), (probe.XML, XML), (probe.BINARY, ELF)):
                path = root / "VENDOR" / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            entries = probe.prepare(root, root)
            self.assertEqual(len(entries), 3)
            self.assertTrue(all(entry.endswith(" 444 0 0") for entry in entries))
            self.assertEqual((root / "composer.elf").read_bytes(), ELF)
            for name, invalid in ((probe.RC, RC.replace(b"/vendor/", b"/odm/")),
                                  (probe.RC, RC + RC), (probe.BINARY, ELF[:20]),
                                  (probe.BINARY, ELF.replace(b"\xb7", b"\x3e")),
                                  (probe.XML, b"<!DOCTYPE manifest>" + XML),
                                  (probe.XML, XML.replace(b">3<", b">2<")),
                                  (probe.XML, XML.replace(b"/default", b"/secondary"))):
                path = root / "VENDOR" / name
                original = path.read_bytes()
                path.write_bytes(invalid)
                with self.subTest(name=name), self.assertRaises(ValueError):
                    probe.prepare(root, root)
                path.write_bytes(original)

    def test_guest_file_comparison(self):
        source = (check_image.BASE / "virt_composer.h").read_text()
        start = source.index("static void match_composer_file(")
        body = source[start:source.index("\n}", start) + 2]
        harness = """
#include <errno.h>
#include <fcntl.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
static void fail(const char *name) { (void)name; _exit(9); }
""" + body + """
int main(int argc, char **argv) {
    if (argc != 3) return 2;
    match_composer_file(argv[1], argv[2]);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe, ref, mounted = (root / name for name in ("compare", "reference", "mounted"))
            subprocess.run([os.environ.get("HOSTCC", "cc"), "-std=gnu11", "-O1", "-Wall", "-Wextra",
                            "-Werror", "-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-no-pie",
                            "-x", "c", "-", "-o", exe], text=True, input=harness, check=True, timeout=30)
            # This stack-only probe needs no ptrace-based leak scan.
            env = os.environ.copy()
            env.setdefault("ASAN_OPTIONS", "detect_leaks=0:quarantine_size_mb=16")
            data = b"a" * 4096 + b"b"
            ref.write_bytes(data)
            for candidate, code in ((data, 0), (data[:-1], 9), (data[:-1] + b"c", 9), (data + b"c", 9)):
                mounted.write_bytes(candidate)
                self.assertEqual(subprocess.run([exe, ref, mounted], timeout=10, env=env).returncode, code)
            for path in (mounted, root, root / "missing"):
                if path == mounted:
                    mounted.unlink()
                    mounted.symlink_to(ref)
                self.assertEqual(subprocess.run([exe, ref, path], timeout=10, env=env).returncode, 9)
            ref.write_bytes(b"")
            self.assertEqual(subprocess.run([exe, ref, ref], timeout=10, env=env).returncode, 9)

    def test_library_providers(self):
        self.assertEqual(len(probe.verify_listing(LISTING)), 6)
        for index in range(len(LISTING)):
            with self.subTest(index=index), self.assertRaises(ValueError):
                probe.verify_listing(LISTING[:index] + LISTING[index + 1:])
        for invalid in ([probe.END, *ROWS, probe.BEGIN], [probe.BEGIN, *LISTING],
                        [ROWS[0], probe.BEGIN, *ROWS[1:], probe.END],
                        [probe.BEGIN, ROWS[0], *ROWS, probe.END],
                        [line.replace("/vendor/", "/system/") for line in LISTING]):
            with self.assertRaises(ValueError):
                probe.verify_listing(invalid)

    def test_vm(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch("subprocess.run") as launch, \
                mock.patch("builtins.print"):
            root = Path(tmp)
            (root / "kernel.release").write_text("7.3.test")
            images = root / "IMAGES"
            images.mkdir()
            for name in ("system", "vendor", "odm"):
                (images / f"{name}.img").write_bytes(bytes(4096))
            lines = ["PKR110_VM release=7.3.test arch=aarch64 page=4096", "PKR110_VM drivers=modules",
                     "PKR110_VM cpu.uclamp.latency_sensitive=1", "PKR110_VM Android init libraries resolved",
                     "PKR110_VM Android shell uid=65534", "PKR110_VM_PASS",
                     "PKR110_VM cgroups=hybrid shares=20480 uclamp=1 memcg_depth=3 psi=1",
                     "PKR110_VM zram=lz4 bytes=4294967296 verified_pages=32"]
            for name in check_image.BINDERS:
                lines.extend([f"PKR110_VM binder={name} protocol=8", f"PKR110_VM ipc={name} rounds=32"])
            lines.extend(f"PKR110_VM {disk}=erofs bytes=4096 read_only=1" for disk in ("mounted", "vendor", "odm"))
            lines.extend(f"PKR110_VM APEX com.android.{p} read_only=1" for p in
                         ("runtime", "art", "i18n", "tzdata", "os.statsd", "tethering", "conscrypt"))
            launch.return_value.returncode = 0
            launch.return_value.stdout = "\n".join(lines + LISTING)
            check_image.run_guest(root, root, images / "system.img", composer=root)
            cmd = launch.call_args.args[0]
            self.assertEqual(cmd[cmd.index("-m") + 1], "1024")
            self.assertEqual(cmd[cmd.index("-nic") + 1], "none")
            self.assertIn("-nodefaults", cmd)
            self.assertFalse(any(flag in cmd for flag in ("-usb", "-netdev", "-virtfs", "-fsdev", "-drive")))
            disks = [json.loads(cmd[i+1]) for i, token in enumerate(cmd) if token == "-blockdev"]
            self.assertEqual([d["node-name"] for d in disks], ["system", "vendor", "odm"])
            self.assertTrue(all(d["driver"] == "raw" and d["read-only"] and d["file"]["read-only"] for d in disks))
            for token in ("vendor=erofs", "odm=erofs", "com.android.runtime", "libEGL.so"):
                launch.return_value.stdout = "\n".join(line for line in lines + LISTING if token not in line)
                with self.subTest(token=token), self.assertRaises(ValueError):
                    check_image.run_guest(root, root, images / "system.img", composer=root)
            (images / "vendor.img").write_bytes(b"\x3a\xff\x26\xed")
            with self.assertRaisesRegex(ValueError, "sparse"):
                check_image.run_guest(root, root, images / "system.img", composer=root)
