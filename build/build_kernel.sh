#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
# Build unmodified Strict GKI Google ACK android18-7.3 core kernel (ThinLTO).
set -euo pipefail
umask 022

source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/common.sh"

# Strict GKI Gate: core ACK tree MUST remain unmodified.
if [[ -d "$KSRC/.git" || -f "$KSRC/.git" ]]; then
  if [[ -n "$(git -C "$KSRC" status --porcelain)" ]]; then
    echo "ERROR: Strict GKI violation: core kernel tree ($KSRC) has local modifications!" >&2
    git -C "$KSRC" status -s >&2
    exit 1
  fi
fi

mkdir -p "$KOUT" "$CCACHE_DIR"

echo "==> Configuring unmodified ACK android18-7.3 (gki_defconfig + ThinLTO)"
make -j"$JOBS" -C "$KSRC" O="$KOUT" \
  ARCH=arm64 LLVM=1 LLVM_IAS=1 \
  gki_defconfig

# Keep core CONFIG_WERROR=y untouched; use ThinLTO + disable BTF so ARM64 image_size < 39 MiB (ABL limit),
# and enable C Android Binder IPC/binderfs (gki_defconfig enables Rust Binder which needs extra Kconfig).
"$KSRC/scripts/config" --file "$KOUT/.config" \
  -e LTO_CLANG_THIN \
  -d LTO_CLANG_FULL \
  -d DEBUG_INFO_BTF \
  -d DEBUG_INFO_BTF_MODULES \
  -e ANDROID_BINDER_IPC \
  -e ANDROID_BINDERFS \
  --set-str ANDROID_BINDER_DEVICES "binder,hwbinder,vndbinder"

make -j"$JOBS" -C "$KSRC" O="$KOUT" \
  ARCH=arm64 LLVM=1 LLVM_IAS=1 \
  olddefconfig

echo "==> Building Image + in-tree GKI modules (Module.symvers)"
make -j"$JOBS" -C "$KSRC" O="$KOUT" \
  ARCH=arm64 LLVM=1 LLVM_IAS=1 \
  CC="$CC_CMD" \
  Image modules

echo "==> Checking ARM64 Image header size (< 39 MiB ABL ceiling)"
python3 - "$KOUT/arch/arm64/boot/Image" <<'PY'
import struct, sys
with open(sys.argv[1], "rb") as f:
    hdr = f.read(64)
text_offset, image_size, flags = struct.unpack_from("<QQQ", hdr, 8)
magic = hdr[56:60]
assert magic == b"ARMd", f"Unexpected ARM64 magic: {magic!r}"
mib = image_size / 1048576.0
print(f"Image header: magic={magic.decode()} image_size={image_size} bytes ({mib:.2f} MiB)")
if image_size >= 39 * 1048576:
    sys.exit(f"ERROR: image_size {mib:.2f} MiB exceeds 39 MiB Qualcomm ABL ceiling!")
PY
