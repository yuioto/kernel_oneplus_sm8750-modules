#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Replay two signed provider batches over a private QEMU dummy_hcd and CDC ACM pair."""
import argparse
import filecmp
import hashlib
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
import check_kernel
import gki_signing
from ramtest import android_cc
from ramtest.hummer import probe, ram_sign, smoke_stage, transfer
from verify_dist import require

SUPPORT = ("cdc-acm", "virtio_pci_modern_dev", "virtio_pci_legacy_dev",
           "virtio_pci", "virtio_console")


def build_guest(args, root, modules):
    src, out = args.ksrc, args.kout
    check_kernel.check(src, out)
    for source, name in (("arch/arm64/boot/Image", "Image"), ("Module.symvers", "Module.symvers")):
        require(filecmp.cmp(out / source, args.dist / name, shallow=False),
                f"{name} differs between kernel build and dist")
    require(not subprocess.check_output(["git", "-C", src, "--no-optional-locks",
                                         "status", "--porcelain"]), "need clean ACK checkout")
    shutil.copyfile(src / "drivers/usb/gadget/udc/dummy_hcd.c", root / "dummy_hcd.c")
    (root / "Kbuild").write_text("obj-m := dummy_hcd.o\n")
    subprocess.run(["make", "-s", "-j1", "-C", src, f"O={out}", f"M={root}", "ARCH=arm64",
                    "LLVM=1", "LLVM_IAS=1", "modules"], timeout=120, check=True)
    (root / "Image").symlink_to(args.dist / "Image")
    gki_signing.sign(out, root, [root / "dummy_hcd.ko"])
    android_cc.build(HERE / "vm_stream.c", root / "init", cflags=transfer.flags(args.image))
    files = [f"dir /{d} 0755 0 0" for d in ("dev", "proc", "sys", "modules", "vm")]
    files += ["nod /dev/kmsg 0600 0 0 c 1 11", "nod /dev/console 0600 0 0 c 5 1",
              f"file /init {root}/init 0755 0 0", f"file /vm/dummy_hcd.ko {root}/dummy_hcd.ko 0400 0 0"]
    for name in modules:
        files.append(f"file /modules/{name} {args.image}/root/modules/{name} 0400 0 0")
    for name in SUPPORT:
        path, = args.dist.glob(f"*/lib/modules/{name}.ko")
        files.append(f"file /vm/{path.name} {path} 0400 0 0")
    (root / "spec").write_text("\n".join(files) + "\n")
    initrd = root / "guest.cpio"
    subprocess.run([out / "usr/gen_init_cpio", "-t", "0", "-o", initrd, root / "spec"],
                   timeout=20, check=True)
    return initrd


def send_negative(link, key, batch, mode):
    link.send(f"H73/{key}/s\n".encode())
    if mode == "unsigned-manifest":
        link.send(batch.manifest[:-ram_sign.SIG_LEN] + bytes(ram_sign.SIG_LEN))
        link.expect("REJECT manifest")
        return
    link.send(batch.manifest)
    link.expect(f"READY {key} {len(batch.entries)}")
    last = len(batch.entries) - 1
    for i, (name, signature, data) in enumerate(batch.entries):
        if i == last:
            if mode == "unsigned-module":
                signature = bytes(ram_sign.SIG_LEN)
            elif mode == "changed-module":
                data = data[:-1] + bytes([data[-1] ^ 1])
            else:
                raise ValueError(mode)
        link.send(signature)
        link.send(data)
        link.expect(f"REJECT {i}" if i == last else f"VERIFIED {i} {name} {len(data)}")


def run(args, initrd, key, batch, mode):
    ok = mode in ("first", "second")
    log = args.logs / (mode + ".log")
    print("Running", mode, flush=True)
    host, guest = socket.socketpair()
    with host, guest, log.open("xb") as output:
        host.setblocking(False)
        command = [
            "qemu-system-aarch64", "-machine", "virt,gic-version=3,highmem=off", "-nodefaults",
            "-no-user-config", "-cpu", "max", "-accel", "tcg", "-m", "1024", "-smp", "2",
            "-kernel", args.dist / "Image", "-initrd", initrd, "-display", "none", "-nic", "none",
            "-append", "console=ttyAMA0 panic=-1 loglevel=7 rdinit=/init printk.devkmsg=on",
            "-no-reboot", "-serial", "stdio", "-monitor", "none", "-device", "virtio-serial-pci",
            "-chardev", f"socket,fd={guest.fileno()},id=usbrelay",
            "-device", "virtserialport,chardev=usbrelay,name=hummer",
        ]
        with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output,
                              stderr=subprocess.STDOUT, pass_fds=(guest.fileno(),)) as proc:
            guest.close()
            try:
                link = transfer.Channel(host.fileno(), 60)
                link.expect("BRIDGE")
                if ok:
                    transfer.exchange(link, key, batch)
                else:
                    send_negative(link, key, batch, mode)
                host.close()
                require(proc.wait(timeout=15) == 0, f"guest failed, see {log}")
            finally:
                if proc.poll() is None:
                    proc.kill()
    text = log.read_text(errors="replace")
    # The unmodified vendor boot list begins with an unsigned external module.
    taint = ("qcom_gki_compat: module verification failed: signature and/or required key "
             "missing - tainting kernel")
    before, _, after = text.partition("ttyACM0: USB ACM device")
    require("verification failed" not in (before.replace(taint, "", 1) + after),
            f"unexpected kernel module signature failure in {log}")
    for bad in ("Kernel panic", "BUG:", "WARNING:", "Oops:", "Call trace:", "Unknown symbol",
                "HUMMER-SMOKE failed"):
        require(bad not in text, f"{bad} in {log}")
    for event in (f"HUMMER-SMOKE VM USB {key}", "idVendor=1d6b, idProduct=0104", f"H73-{key}",
                  "ttyACM0: USB ACM device", "HUMMER-SMOKE VM restart",
                  "HUMMER-SMOKE VM USB " + ("complete" if ok else "rejected")):
        require(event in text, f"missing {event} in {log}")
    actual = re.findall(r"HUMMER-SMOKE RAM (\w+) (\d+) (\d+)", text)
    expected = [(n, "0", "1") for n, _, _ in batch.entries] if ok else []
    require(actual == expected and text.count("HUMMER-SMOKE RAM ") == len(expected),
            f"unexpected module loads {actual} in {log}")
    print(f"PASS {mode}: {len(actual)} live, guest restarted")


def changed_providers(first, second):
    old, new = [{n: data for n, _, data in batch.entries} for batch in (first, second)]
    names = set(old)
    providers = ram_sign.GROUPS["providers"] - {"oplus_project", "ipclite"}
    require(len(names) > 1 and names <= providers,
            "use at least two providers without project or IPC hardware dependencies")
    require(old.keys() == new.keys() and old != new, "need the same set with changed module bytes")
    return sorted(n for n in names if old[n] != new[n])


def main():
    os.umask(0o022)
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("ksrc", "kout", "dist", "image", "logs"):
        p.add_argument("--" + name, type=lambda s: Path(s).resolve(), required=True)
    p.add_argument("packets", nargs=2, type=Path)
    args = p.parse_args()
    for src in (args.ksrc, args.kout, args.dist, args.image):
        require(not args.logs.is_relative_to(src), "keep the test log directory outside the inputs")
    args.logs.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(prefix="hummer-usb-") as tmp:
        root = Path(tmp)
        key, _, modules, _, _ = smoke_stage.recipe(args.dist, args.image, stream=True)
        batches = []
        for i, packet in enumerate(args.packets):
            check = root / f"check-{i}"
            check.mkdir()
            _, verified, _, _, _, batch = probe.check_files(args.image, args.dist, check, packet)
            require(verified == key, "diagnostic changed during verification")
            batches.append(batch)
        first, second = batches
        print("Image", key, "different module bytes", changed_providers(first, second))
        initrd = build_guest(args, root, modules)
        digest = hashlib.sha256(initrd.read_bytes()).digest()
        run(args, initrd, key, first, "first")
        run(args, initrd, key, second, "second")
        for mode in ("unsigned-manifest", "unsigned-module", "changed-module"):
            run(args, initrd, key, second, mode)
        require(digest == hashlib.sha256(initrd.read_bytes()).digest(), "guest archive changed")
        print("PASS one virtual USB setup", digest.hex(), "no physical device used")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"Virtual USB test failed: {error}")
