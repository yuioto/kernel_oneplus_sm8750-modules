#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Boot the exact distribution with one read-only Android image on QEMU virt."""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE.parent))
import verify_dist
from ramtest import android_cc

DRIVERS = ("virtio_pci_legacy_dev", "virtio_pci_modern_dev", "virtio_pci", "virtio_blk",
           "zsmalloc", "zram")
RESULT = "PKR110_VM_PASS"
BINDERS = ("binder", "hwbinder", "vndbinder")
PRINTK = re.compile(r"\[\s*\d+\.\d{6}\]\[\s*[TC]\d+\] [^\r\n]*\r?\n")
FAILURES = ("PKR110_VM_FAIL", "module verification failed", "Kernel panic", "BUG:", "Oops:",
            "Problem loading in-kernel X.509 certificate", "Problem parsing in-kernel X.509")


def guest_lines(console):
    # printk may split a userspace write on the shared PL011 console.
    userspace = PRINTK.sub("", console)
    for failure in FAILURES:
        if failure in console or failure in userspace:
            raise ValueError(f"guest console reported {failure}")
    return userspace.splitlines()


def make_ramdisk(args, work):
    android_cc.build(BASE / "virt_init.c", work / "init", ndk=args.ndk, prebuilts=args.prebuilts)
    entries = ["file /init init 755 0 0", "dir /dev 755 0 0", "dir /dev/binderfs 755 0 0",
               "dir /proc 755 0 0", "dir /sys 755 0 0", "dir /image 755 0 0",
               "nod /dev/console 600 0 0 c 5 1"]
    for name in DRIVERS:
        filename = name + ".ko"
        (work / filename).symlink_to(args.dist / "system_dlkm/lib/modules" / filename)
        entries.append(f"file /{filename} {filename} 600 0 0")
    (work / "initramfs.list").write_text("\n".join(entries) + "\n")
    subprocess.run([args.kout / "usr/gen_init_cpio", "-t", "0", "-o", "init.cpio", "initramfs.list"],
                   check=True, cwd=work)
    return work / "init.cpio"


def run_guest(dist, ramdisk, image):
    if not image.is_file():
        raise ValueError(f"expected a regular raw image: {image}")
    with image.open("rb") as stream:
        if stream.read(4) == b"\x3a\xff\x26\xed":
            raise ValueError(f"convert Android sparse image to raw before testing: {image}")
    disk = {"driver": "raw", "node-name": "testdisk", "read-only": True,
            "file": {"driver": "file", "filename": str(image), "read-only": True}}
    command = ["qemu-system-aarch64", "-machine", "virt,gic-version=3,highmem=off",
               "-nodefaults", "-no-user-config", "-cpu", "max", "-accel", "tcg",
               "-m", "1024", "-smp", "2", "-kernel", dist / "Image", "-initrd", ramdisk,
               "-append", "console=ttyAMA0 panic=-1 loglevel=5", "-display", "none",
               "-nic", "none", "-no-reboot", "-serial", "stdio", "-monitor", "none",
               "-blockdev", json.dumps(disk), "-device", "virtio-blk-pci,drive=testdisk,disable-legacy=on"]
    result = subprocess.run(command, timeout=90, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", check=False)
    release = (dist / "kernel.release").read_text().strip()
    expected = {RESULT, f"PKR110_VM release={release} arch=aarch64 page=4096",
                "PKR110_VM Android init libraries resolved", "PKR110_VM Android shell uid=65534",
                "PKR110_VM cgroups=hybrid shares=20480 uclamp=1 memcg_depth=3 psi=1",
                "PKR110_VM zram=lz4 bytes=4294967296 verified_pages=32",
                *(f"PKR110_VM binder={name} protocol=8" for name in BINDERS),
                *(f"PKR110_VM ipc={name} rounds=32" for name in BINDERS)}
    try:
        lines = guest_lines(result.stdout)
        missing = expected.difference(lines)
        mounts = {f"PKR110_VM mounted={fs} bytes={image.stat().st_size} read_only=1"
                  for fs in ("ext4", "erofs")}
        if result.returncode or missing or not mounts.intersection(lines):
            raise ValueError(f"status={result.returncode}, missing={sorted(missing)} or bad disk")
    except ValueError as exc:
        print(result.stdout, file=sys.stderr)
        raise ValueError(f"isolated boot check failed for {image.name}: {exc}") from exc
    for line in result.stdout.splitlines():
        if "deprecated workqueue" in line:
            print(line[line.find("["):])
    for line in lines:
        if line.startswith("PKR110_VM"):
            print(line)
    print(f"{image.name}: {sum(' => ' in line for line in lines)} linker entries. No Android services started.")


def main():
    os.umask(0o022)
    root = BASE.parents[2]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, default=root / "out/dist")
    parser.add_argument("--kout", type=Path, default=root / "out/ack-7.3")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--ndk", type=Path, help="full Android NDK, defaults to ANDROID_NDK_HOME")
    group.add_argument("--prebuilts", type=Path, help="OnePlus kernel platform prebuilts")
    parser.add_argument("image", type=Path, nargs="+")
    args = parser.parse_args()
    args.dist = args.dist.resolve()
    args.kout = args.kout.resolve()
    verify_dist.verify(args.dist)
    with tempfile.TemporaryDirectory(prefix="hummer-virt-") as tmp:
        ramdisk = make_ramdisk(args, Path(tmp))
        for image in args.image:
            run_guest(args.dist, ramdisk, image.resolve())


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"ARM64 check failed: {error}")
