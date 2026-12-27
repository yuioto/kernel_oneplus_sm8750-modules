#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Build a static ARM64 userspace probe with the configured Android NDK."""
import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

HOST = Path("toolchains/llvm/prebuilt/linux-x86_64")
NDK_VARS = ("ANDROID_NDK_HOME", "ANDROID_NDK_ROOT", "ANDROID_NDK")


def kernel_root():
    """Mirror common.sh for repo linkfiles, platform trees and flat checkouts."""
    modules = Path(__file__).resolve().parents[2]
    if modules.parts[-4:] == ("private", "devices", "oneplus", "sm8750-modules"):
        return modules.parents[3]
    if modules.parts[-3:] == ("kernel", "oneplus", "sm8750-modules"):
        return modules.parents[2]
    return modules.parent


def compiler(ndk=None, prebuilts=None):
    if ndk is not None and prebuilts is not None:
        raise ValueError("choose either a full NDK or the kernel prebuilts")
    if ndk is None and prebuilts is None:
        ndk = next((Path(os.environ[k]) for k in NDK_VARS if os.environ.get(k)), None)

    if ndk is not None:
        tools = ndk.resolve() / HOST
        clang, sysroot = tools / "bin/clang", tools / "sysroot"
        target = "aarch64-linux-android31"
    else:
        if prebuilts is None:
            workspace = kernel_root().parent
            reference = Path(os.environ.get("OPLUS_HOST_REF", workspace / "oneplusoss_sm8750"))
            prebuilts = reference / "kernel_platform/prebuilts"
        prebuilts = prebuilts.resolve()
        constants = prebuilts.parent / "common/build.config.constants"
        fields = r"""^(CLANG_VERSION|AARCH64_NDK_TRIPLE)=["']?([-.a-zA-Z0-9_]+)["']?$"""
        config = dict(re.findall(fields, constants.read_text(), re.MULTILINE))
        target = config.get("AARCH64_NDK_TRIPLE", "")
        if not re.fullmatch(r"aarch64-linux-android[0-9]+", target) or not config.get("CLANG_VERSION"):
            raise ValueError(f"missing ARM64 NDK settings in {constants}")
        clang = prebuilts / "clang/host/linux-x86" / ("clang-" + config["CLANG_VERSION"]) / "bin/clang"
        roots = list(prebuilts.glob(f"ndk-r*/{HOST}/sysroot"))
        if len(roots) != 1:
            raise ValueError(f"expected one kernel NDK sysroot under {prebuilts}, or set ANDROID_NDK_HOME")
        sysroot = roots[0]

    if not clang.is_file() or not os.access(clang, os.X_OK):
        raise ValueError(f"missing executable Android compiler: {clang}")
    if not (sysroot / "usr/lib/aarch64-linux-android/libc.a").is_file():
        raise ValueError(f"missing ARM64 static libc under {sysroot}")
    return [clang, "--target=" + target, "--sysroot=" + str(sysroot)]


def build(source, output, *, ndk=None, prebuilts=None, cflags=()):
    cmd = compiler(ndk, prebuilts)
    print(f"ARM64 probe compiler: {cmd[0]} {cmd[1]}", flush=True)
    subprocess.run([*cmd, "-fuse-ld=lld", "-static", "-O2", "-Wall", "-Wextra", "-Werror",
                    *cflags, "-s", source, "-o", output], check=True)


if __name__ == "__main__":
    os.umask(0o022)
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--ndk", type=Path)
    group.add_argument("--prebuilts", type=Path)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        build(args.source, args.output, ndk=args.ndk, prebuilts=args.prebuilts)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"ARM64 build failed: {error}")
