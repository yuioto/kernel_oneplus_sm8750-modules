#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Read the finished Android boot image and test its own embedded init, without a phone."""
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from verify_dist import image_size, require

EXPECTED = "printk.devkmsg=on loglevel=7 panic=5 fw_devlink.strict=0 deferred_probe_timeout=5 rdinit=/init"


def validate(out):
    boot = out / "boot-ram.img"
    require(4096 < boot.stat().st_size < 40 * 2**20, "unexpected boot image size")
    raw = boot.read_bytes()
    require(raw[:8] == b"ANDROID!", "bad magic")
    ksz, rsz, ver, hsz = struct.unpack_from("<4I", raw, 8)
    require(0 < ksz and rsz == ver == 0 and hsz == 1584, "unexpected payload")
    require(not any(raw[24:40]) and struct.unpack_from("<I", raw, 40)[0] == 4, "bad boot header")
    require(raw[44:1580].rstrip(b"\0") == EXPECTED.encode(), "bad cmdline")
    require(not any(raw[1580:4096]) and len(raw) == 4096 + ((ksz + 4095) & ~4095), "bad padding")
    require(not any(raw[4096+ksz:]), "trailing data")
    image = raw[4096:4096 + ksz]
    require(image == (out / "Image").read_bytes(), "wrong Image")
    embedded = (out / "initramfs.cpio.gz").read_bytes()
    require(embedded and image.count(embedded) == 1, "wrong embedded archive")
    size = image_size(out / "Image")
    require(size < 39 * 2**20, "too large for hummer")
    print(f"boot-v4 file={len(raw)} kernel={ksz} runtime={size} spare={39 * 2**20-size}")
    return image


def run(kernel, initrd, logfile, success):
    cmd = ["qemu-system-aarch64", "-machine", "virt,gic-version=3,highmem=off",
           "-nodefaults", "-no-user-config", "-cpu", "max", "-accel", "tcg",
           "-m", "640", "-smp", "2", "-kernel", kernel, "-append",
           "console=ttyAMA0 loglevel=7 " + EXPECTED, "-display", "none",
           "-nic", "none", "-no-reboot", "-serial", "stdio", "-monitor", "none"]
    if initrd:
        cmd += ["-initrd", initrd]
    with logfile.open("w") as log:
        subprocess.run(cmd, timeout=40, check=True, stdout=log, stderr=subprocess.STDOUT)
    txt = logfile.read_text(errors="replace")
    rows = [s for s in txt.splitlines() if "HUMMER-SMOKE" in s]
    print(logfile.name, " ".join(rows), flush=True)
    require(all(s not in txt for s in ("Kernel panic", "BUG:", "Oops:", "WARNING:", "Call trace:")),
            f"kernel diagnostics, inspect {logfile}")
    require("HUMMER-SMOKE restart" in txt, "no normal restart")
    if success:
        require("HUMMER-SMOKE child=0" in txt and "VM label verified" in txt and "disk0" in txt,
                "embedded init failed")
    else:
        require("HUMMER-SMOKE child=512" in txt and "VM label verified" not in txt,
                "external marker control was not detected")


def check(out, kout):
    source = {row for row in (kout / "Module.symvers").read_text().splitlines()
              if row.split()[2] == "vmlinux"}
    built = set((out / "obj/vmlinux.symvers").read_text().splitlines())
    require(source and source == built, "vmlinux exports changed")
    print(f"vmlinux exports unchanged {len(built)}")
    payload = validate(out)
    with tempfile.TemporaryDirectory(dir=out) as temp:
        work = Path(temp)
        kernel = work / "Image"
        kernel.write_bytes(payload)
        spec = work / "initramfs.list"
        initrd = work / "canary.cpio"
        spec.write_text("dir /dev 0755 0 0\ndir /proc 0755 0 0\ndir /sys 0755 0 0\n"
                        "dir /external-marker 0755 0 0\n"
                        f"file /init {out}/root/init 0755 0 0\n")
        with initrd.open("wb") as archive:
            subprocess.run([kout / "usr/gen_init_cpio", spec], check=True, stdout=archive)
        run(kout / "arch/arm64/boot/Image", initrd, out / "vm-control.log", False)
        run(kernel, initrd, out / "vm-extra.log", True)
        run(kernel, None, out / "vm-bare.log", True)


if __name__ == "__main__":
    os.umask(0o022)
    if sys.argv[1:] == ["--cmdline"]:
        print(EXPECTED)
    else:
        check(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
