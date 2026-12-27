#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Boot a verified ACK distribution or a separate upstream build on QEMU virt."""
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
from ramtest import android_cc, audio_probe, composer_probe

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


def cpio_tool(kout):
    for directory in ("scripts", "usr"):
        tool = kout / directory / "gen_init_cpio"
        if tool.is_file() and os.access(tool, os.X_OK):
            return tool
    raise ValueError(f"missing gen_init_cpio in {kout}")


def upstream_image(kout, *, art=False):
    config = set((kout / ".config").read_text().splitlines())
    required = ("ARM64_4K_PAGES", "VIRTIO_PCI", "VIRTIO_BLK", "BLK_DEV_INITRD",
                "ZSMALLOC", "ZRAM", "ZRAM_BACKEND_LZ4", "ANDROID_BINDER_IPC_RUST",
                "CPUSETS_V1", "UCLAMP_TASK_GROUP", "BLK_CGROUP", "MEMCG", "PSI")
    if art:
        required += ("BLK_DEV_LOOP", "TMPFS")
    missing = [name for name in required if f"CONFIG_{name}=y" not in config]
    if missing:
        raise ValueError(f"upstream VM requires built-in options: {', '.join(missing)}")
    image = kout / "arch/arm64/boot/Image"
    release = kout / "include/config/kernel.release"
    if not image.is_file() or not release.read_text().strip():
        raise ValueError(f"incomplete upstream build in {kout}")
    return image, release


def build_probe(work):
    source = BASE / "HummerProbe.java"
    subprocess.run(["javac", "--release", "11", "-g:source,lines", "-d", work, source],
                   check=True, timeout=60)
    subprocess.run(["d8", "--min-api", "35", "--output", work, work / "HummerProbe.class"],
                   check=True, timeout=90)


def copy_health_probe(probe, path):
    if not probe.is_file():
        raise ValueError(f"expected a regular Health probe: {probe}")
    with probe.open("rb") as source:
        data = source.read((1 << 20) + 1)
    if not 64 <= len(data) <= 1 << 20:
        raise ValueError("expected a local ARM64 Health probe up to 1 MiB")
    if (data[:6] != b"\x7fELF\x02\x01" or data[16:20] != b"\x03\x00\xb7\x00"
            or not any(data[24:32])):
        raise ValueError("expected a little-endian ARM64 PIE with a nonzero entry point")
    path.write_bytes(data)


def make_ramdisk(args, work, *, upstream=False, art=False, audio=False, health=None, composer=None,
                 binder_lifecycle=False):
    flags = ("-DPKR110_VM_MAINLINE",) if upstream else ()
    if binder_lifecycle:
        flags += ("-DPKR110_VM_BINDER_LIFECYCLE",)
    if art:
        flags += ("-DPKR110_VM_ART",)
    if audio:
        flags += ("-DPKR110_VM_AUDIO",)
    if composer is not None:
        flags += ("-DPKR110_VM_COMPOSER",)
    if health is not None:
        if not audio or not art:
            raise ValueError("Health check requires ART and vendor mounts")
        copy_health_probe(health, work / "health")
        flags += ("-DPKR110_VM_HEALTH",)
    android_cc.build(BASE / "virt_init.c", work / "init", ndk=args.ndk, prebuilts=args.prebuilts,
                     cflags=flags)
    entries = ["file /init init 755 0 0", "dir /dev 755 0 0", "dir /dev/binderfs 755 0 0",
               "dir /proc 755 0 0", "dir /sys 755 0 0", "dir /image 755 0 0",
               "nod /dev/console 600 0 0 c 5 1"]
    if composer is not None:
        entries.extend(composer_probe.prepare(composer, work))
    if art:
        build_probe(work)
        entries.append("file /probe.dex classes.dex 444 0 0")
    if audio:
        entries.append("file /audio audio 555 0 0")
    if health is not None:
        entries.append("file /health health 555 0 0")
    for name in (() if upstream else DRIVERS):
        filename = name + ".ko"
        (work / filename).symlink_to(args.dist / "system_dlkm/lib/modules" / filename)
        entries.append(f"file /{filename} {filename} 600 0 0")
    (work / "initramfs.list").write_text("\n".join(entries) + "\n")
    subprocess.run([cpio_tool(args.kout), "-t", "0", "-o", "init.cpio", "initramfs.list"],
                   check=True, cwd=work)
    return work / "init.cpio"


def disk_options(image, name):
    if not image.is_file():
        raise ValueError(f"expected a regular raw image: {image}")
    with image.open("rb") as stream:
        if stream.read(4) == b"\x3a\xff\x26\xed":
            raise ValueError(f"convert Android sparse image to raw before testing: {image}")
    disk = {"driver": "raw", "node-name": name, "read-only": True,
            "file": {"driver": "file", "filename": str(image), "read-only": True}}
    return ["-blockdev", json.dumps(disk),
            "-device", f"virtio-blk-pci,drive={name},serial={name},disable-legacy=on"]


def run_guest(dist, ramdisk, image, *, upstream=False, art=False, audio=None, health=False, composer=None,
              binder_lifecycle=False):
    if health and not audio:
        raise ValueError("Health check requires vendor mounts")
    command = ["qemu-system-aarch64", "-machine", "virt,gic-version=3,highmem=off",
               "-nodefaults", "-no-user-config", "-cpu", "max", "-accel", "tcg",
               "-m", "1024", "-smp", "2", "-kernel", dist / "Image", "-initrd", ramdisk,
               "-append", "console=ttyAMA0 panic=-1 loglevel=5", "-display", "none",
               "-nic", "none", "-no-reboot", "-serial", "stdio", "-monitor", "none",
               *disk_options(image, "system")]
    mounts = {"mounted": image.stat().st_size}
    if audio:
        if not art:
            raise ValueError("audio check requires ART and APEX mounts")
        if composer is not None and audio[0] != composer:
            raise ValueError("audio and Composer require the same vendor and odm images")
    if audio or composer is not None:
        target = audio[0] if audio else composer
        for part in audio_probe.PARTS:
            raw = target / "IMAGES" / f"{part}.img"
            command.extend(disk_options(raw, part))
            mounts[part] = raw.stat().st_size
    apex = art or composer is not None
    try:
        result = subprocess.run(command, timeout=240 if apex else 90, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8",
                                errors="replace", check=False)
    except subprocess.TimeoutExpired as exc:
        if exc.stdout:
            print(exc.stdout.decode("utf-8", errors="replace"), file=sys.stderr)
        raise ValueError(f"{image.name}: guest timeout after {exc.timeout}s") from exc
    release = (dist / "kernel.release").read_text().strip()
    expected = {RESULT, f"PKR110_VM release={release} arch=aarch64 page=4096",
                "PKR110_VM Android init libraries resolved", "PKR110_VM Android shell uid=65534",
                "PKR110_VM cgroups=hybrid shares=20480 uclamp=1 memcg_depth=3 psi=1",
                "PKR110_VM zram=lz4 bytes=4294967296 verified_pages=32",
                *(f"PKR110_VM binder={name} protocol=8" for name in BINDERS),
                *(f"PKR110_VM ipc={name} rounds=32" for name in BINDERS)}
    if binder_lifecycle:
        expected.add("PKR110_VM binder lifecycle=reply,BR_DEAD_REPLY,reply peer_exit=73")
    if apex:
        expected.update(f"PKR110_VM APEX com.android.{name} read_only=1"
                        for name in ("runtime", "art", "i18n", "tzdata", "os.statsd", "tethering", "conscrypt"))
    if art:
        expected.add("PKR110_VM ART uid=65534 bits=64 icu=zh-CN tz=Asia/Shanghai thread=ok tmp=ok")
    if audio:
        expected.update(audio_probe.expected(audio[1]))
    if health:
        expected.add("PKR110_VM health time_to_full=10")
        expected.add("PKR110_VM health AIDL v5 current=12 overflow=2 invalid=1 average=120000 capacity=52 full=6100000")
    expected.add("PKR110_VM drivers=builtin" if upstream else "PKR110_VM drivers=modules")
    try:
        lines = guest_lines(result.stdout)
        if composer is not None:
            providers = composer_probe.verify_listing(lines)
        hints = {line for line in lines if line.startswith("PKR110_VM cpu.uclamp.latency_sensitive=")}
        active = {"PKR110_VM cpu.uclamp.latency_sensitive=1"}
        absent = {"PKR110_VM cpu.uclamp.latency_sensitive=absent"}
        if hints != active and not (upstream and hints == absent):
            raise ValueError(f"unexpected latency hint report: {hints}")
        missing = expected.difference(lines)
        for name, size in mounts.items():
            reports = {f"PKR110_VM {name}={fs} bytes={size} read_only=1" for fs in ("ext4", "erofs")}
            if not reports.intersection(lines):
                missing.add(f"{name} read-only disk report")
        if result.returncode or missing:
            raise ValueError(f"status={result.returncode}, missing={sorted(missing)}")
    except ValueError as exc:
        print(result.stdout, file=sys.stderr)
        raise ValueError(f"isolated boot check failed for {image.name}: {exc}") from exc
    if composer is not None:
        for name, path in sorted(providers.items()):
            print(f"PKR110_VM composer dependency={name} provider={path}")
    for line in result.stdout.splitlines():
        if "deprecated workqueue" in line:
            print(line[line.find("["):])
    for line in lines:
        if line.startswith("PKR110_VM"):
            print(line)
    print(f"{image.name}: {sum(' => ' in line for line in lines)} linker entries. No Android services started.")


def main():
    os.umask(0o022)
    root = android_cc.kernel_root()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--art", action="store_true",
                        help="run a Java probe using the image's ART, ICU and time zones (needs javac and d8)")
    parser.add_argument("--binder-lifecycle", action="store_true",
                        help="exercise Binder manager death and rebind on a private guest endpoint")
    parser.add_argument("--composer-target", type=Path,
                        help="check Hummer Composer3 files and linker dependencies without starting the service")
    parser.add_argument("--audio-target", type=Path,
                        help="also test libraries in a Hummer target_files directory (requires --art)")
    parser.add_argument("--health-probe", type=Path,
                        help="run the Hummer Health test from this build in the vendor namespace")
    parser.add_argument("--dist", type=Path)
    parser.add_argument("--kout", type=Path)
    parser.add_argument("--upstream-out", type=Path,
                        help="independent ARM64 Linux build with built-in virtio, Binder and zram")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--ndk", type=Path, help="full Android NDK, defaults to ANDROID_NDK_HOME")
    group.add_argument("--prebuilts", type=Path, help="OnePlus kernel platform prebuilts")
    parser.add_argument("image", type=Path, nargs="+")
    args = parser.parse_args()
    if args.health_probe and not args.audio_target:
        parser.error("--health-probe requires --audio-target")
    if args.audio_target and not args.art:
        parser.error("--audio-target requires --art")
    composer = args.composer_target.resolve() if args.composer_target else None
    if composer and args.audio_target and composer != args.audio_target.resolve():
        parser.error("--audio-target and --composer-target must refer to the same target_files tree")
    upstream = args.upstream_out is not None
    if upstream and (args.dist is not None or args.kout is not None):
        parser.error("--upstream-out cannot be combined with --dist or --kout")
    with tempfile.TemporaryDirectory(prefix="hummer-virt-") as tmp:
        work = Path(tmp)
        if upstream:
            args.kout = args.upstream_out.resolve()
            kernel, release = upstream_image(args.kout, art=args.art or composer is not None)
            args.dist = work
            (work / "Image").symlink_to(kernel)
            (work / "kernel.release").symlink_to(release)
        else:
            args.dist = (args.dist or root / "out/dist").resolve()
            args.kout = (args.kout or root / "out/ack-7.3").resolve()
            verify_dist.verify(args.dist)
        audio = None
        if args.audio_target:
            target = args.audio_target.resolve()
            audio = target, audio_probe.build(args, work, target)
        ramdisk = make_ramdisk(args, work, upstream=upstream, art=args.art, audio=bool(audio),
                               health=args.health_probe, composer=composer, binder_lifecycle=args.binder_lifecycle)
        for image in args.image:
            run_guest(args.dist, ramdisk, image.resolve(), upstream=upstream, art=args.art, audio=audio,
                      health=bool(args.health_probe), composer=composer, binder_lifecycle=args.binder_lifecycle)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"ARM64 check failed: {error}")
