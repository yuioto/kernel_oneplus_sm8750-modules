#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Check the ACK build before reusing it for external modules or packaging."""
import subprocess
import sys
import zlib
from pathlib import Path

from verify_dist import check_embedded_config, image_size, require


def check(src, out):
    image = out / "arch/arm64/boot/Image"
    config = out / ".config"
    release_file = out / "include/config/kernel.release"
    uts = out / "include/generated/utsrelease.h"
    for path in (image, config, out / "Module.symvers", out / "include/config/auto.conf",
                 release_file, uts):
        require(path.is_file() and path.stat().st_size, f"Incomplete kernel build: missing {path}")
    release = release_file.read_text().strip()
    expected = subprocess.check_output(
        ["make", "-s", "--no-print-directory", "-C", src, f"O={out}", "ARCH=arm64",
         "LLVM=1", "LLVM_IAS=1", "kernelrelease"], text=True).strip()
    require(release and release == expected,
            f"Kernel release mismatch in {out}: built {release}, checkout {expected}")
    require(uts.read_text().strip() == f'#define UTS_RELEASE "{release}"',
            f"Generated headers disagree with {release} in {out}")
    image_size(image)
    data = image.read_bytes()
    require(f"Linux version {release} (".encode() in data, f"{image} disagrees with {release}")
    check_embedded_config(data, config.read_bytes())


if __name__ == "__main__":
    try:
        check(*map(Path, sys.argv[1:]))
    except (OSError, ValueError, EOFError, zlib.error, subprocess.CalledProcessError) as exc:
        sys.exit(f"Cannot reuse ACK: {exc}")
