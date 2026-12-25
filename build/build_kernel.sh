#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
# Build unmodified Strict GKI Google ACK android18-7.3 core kernel (upstream gki_defconfig + Rust Binder).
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

echo "==> Configuring unmodified ACK android18-7.3 (upstream gki_defconfig + Rust Binder, no BTF)"
make -j"$JOBS" -C "$KSRC" O="$KOUT" \
  ARCH=arm64 LLVM=1 LLVM_IAS=1 \
  gki_defconfig

# Keep core CONFIG_WERROR=y and all upstream Rust defaults (LTO_NONE, GENDWARFKSYMS,
# CONFIG_RUST, CONFIG_ANDROID_BINDER_IPC_RUST, CONFIG_ASHMEM_RUST, CONFIG_ANDROID_WRAPFD)
# untouched; disable ONLY DEBUG_INFO_BTF (6.60 MiB) so ARM64 image_size < 39 MiB (ABL limit).
"$KSRC/scripts/config" --file "$KOUT/.config" \
  -d DEBUG_INFO_BTF \
  -d DEBUG_INFO_BTF_MODULES

make -j"$JOBS" -C "$KSRC" O="$KOUT" \
  ARCH=arm64 LLVM=1 LLVM_IAS=1 \
  olddefconfig

# Fail-fast gate: verify upstream Rust Binder / Ashmem / GENDWARFKSYMS stayed enabled.
for sym in CONFIG_RUST=y CONFIG_ANDROID_BINDER_IPC_RUST=y CONFIG_ASHMEM_RUST=y CONFIG_GENDWARFKSYMS=y; do
  if ! grep -qx "$sym" "$KOUT/.config"; then
    echo "ERROR: Expected upstream config $sym was dropped by olddefconfig!" >&2
    exit 1
  fi
done

echo "==> Building Image + in-tree GKI modules (Module.symvers)"
MAKE_ARGS=(
  -j"$JOBS" -C "$KSRC" O="$KOUT"
  ARCH=arm64 LLVM=1 LLVM_IAS=1
  CC="$CC_CMD"
)
if [[ -n "${KBUILD_PROCMACROLDFLAGS:-}" ]]; then
  MAKE_ARGS+=(KBUILD_PROCMACROLDFLAGS="$KBUILD_PROCMACROLDFLAGS")
fi
make "${MAKE_ARGS[@]}" Image modules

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
