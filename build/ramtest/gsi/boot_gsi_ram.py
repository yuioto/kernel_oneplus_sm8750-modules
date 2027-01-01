#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Check Android images offline, or run a separate kernel-only RAM diagnostic."""
import argparse
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if HERE.parts[-3:] == ("build", "ramtest", "gsi"):
    sys.path.insert(0, str(HERE.parent))
    import android_cc
    ROOT = android_cc.kernel_root()
else:
    ROOT = HERE.parents[1]
CHECK = ROOT / "build/ramtest/check_image.py"


def main():
    os.umask(0o022)
    parser = argparse.ArgumentParser(
        description=__doc__, allow_abbrev=False,
        epilog="Android image tests are offline only. The RAM kernel never accepts a system image.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--prep-only", action="store_true", help="inspect local raw files without mounting")
    mode.add_argument("--vm", action="store_true", help="check Binder, zram, init libraries and the image shell in QEMU")
    mode.add_argument("--vm-init", type=Path, metavar="TARGET",
                      help="boot Android 17 GSI init with vendor and ODM from target-files on QEMU virt")
    parser.add_argument("--log", type=Path, help="new console log for --vm-init")
    mode.add_argument("--kernel-only", action="store_true",
                      help="verify a RAM kernel offline by default")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--preflight", action="store_true", help="read-only phone checks, no reboot")
    action.add_argument("--verify-only", action="store_true", help="validate the RAM build on the host only")
    action.add_argument("--boot", action="store_true", help="explicitly boot the temporary kernel once")
    parser.add_argument("--probe-dir", type=Path, help="isolated output of build/ramtest/hummer/build.sh")
    parser.add_argument("--abl", choices=("16.0.10.500", "17.0.0.101"),
                        help="installed bootloader to verify in --kernel-only mode")
    parser.add_argument("--packet", type=Path,
                        help="signed USB module batch for a matching --kernel-only stream diagnostic")
    parser.add_argument("--art", action="store_true", help="also test the image's ART and Java libraries in QEMU")
    parser.add_argument("--dist", type=Path, default=ROOT / "out/dist")
    parser.add_argument("--kout", type=Path, default=ROOT / "out/ack-7.3")
    parser.add_argument("image", type=Path, nargs="*", help="raw ext4 or EROFS system image")
    args = parser.parse_args()
    if args.art and not args.vm:
        parser.error("--art requires --vm")
    if bool(args.vm_init) != bool(args.log) or (args.vm_init and len(args.image) != 1):
        parser.error("--vm-init requires one GSI and --log, which is exclusive to this mode")
    if args.kernel_only:
        if args.image or not args.probe_dir:
            parser.error("--kernel-only requires --probe-dir and does not accept Android images")
        flags = ["--preflight"] if args.preflight else ["--boot"] if args.boot else []
        if args.abl:
            flags.extend(["--abl", args.abl])
        if args.packet:
            if args.packet.is_symlink() or not args.packet.is_file():
                parser.error("expected a regular signed packet file")
            flags.extend(["--packet", args.packet.absolute()])
        return subprocess.run([sys.executable, "-B", ROOT / "build/ramtest/hummer/probe.py",
                               "--dist", args.dist.resolve(), *flags, args.probe_dir.resolve()],
                              check=False).returncode
    if args.probe_dir or args.abl or args.packet or args.preflight or args.verify_only or args.boot or not args.image:
        parser.error("pass one or more images without kernel-only options")
    if not (HERE / "gsi_boot").is_file():
        parser.error("install the ARM64 inspector from the ACK root with build/ramtest/gsi/install.sh")
    images = [path.absolute() for path in args.image]
    for image in images:
        if image.is_symlink() or not image.is_file():
            parser.error(f"expected a regular file: {image}")
        subprocess.run(["qemu-aarch64", HERE / "gsi_boot", "--inspect", image],
                       stdin=subprocess.DEVNULL, timeout=30, check=True)
    if args.vm_init:
        subprocess.run([sys.executable, "-B", CHECK.with_name("check_init.py"),
                        "--gsi", images[0], "--log", args.log.absolute(),
                        "--dist", args.dist.resolve(), "--kout", args.kout.resolve(),
                        "--", args.vm_init.resolve()], check=True)
    if args.vm:
        options = ["--art"] if args.art else []
        subprocess.run([sys.executable, "-B", CHECK, *options, "--dist", args.dist.resolve(),
                        "--kout", args.kout.resolve(), "--", *images], check=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"Image check failed: {error}")
