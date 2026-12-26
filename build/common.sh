#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
# Shared path discovery and Strict GKI toolchain setup for SM8750 (android18-7.3).

BUILD_DIR="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
MODS_DEFAULT="$(cd -P "$BUILD_DIR/.." && pwd -P)"

# Detect workspace root supporting AOSP upstream layout (common/ + private/devices/oneplus/sm8750-*),
# kernel/oneplus/sm8750* layout, and flat layout (kernel_oneplus_sm8750*).
if [[ -z "${ROOT:-}" ]]; then
  if [[ -d "$MODS_DEFAULT/../../../../common" ]]; then
    ROOT="$(cd -P "$MODS_DEFAULT/../../../.." && pwd -P)"
  elif [[ -d "$MODS_DEFAULT/../../../kernel/oneplus/sm8750" ]]; then
    ROOT="$(cd -P "$MODS_DEFAULT/../../.." && pwd -P)"
  else
    ROOT="$(cd -P "$MODS_DEFAULT/.." && pwd -P)"
  fi
fi

if [[ -z "${KSRC:-}" ]]; then
  if [[ -d "$ROOT/common" ]]; then
    KSRC="$ROOT/common"
  elif [[ -d "$ROOT/kernel/oneplus/sm8750" ]]; then
    KSRC="$ROOT/kernel/oneplus/sm8750"
  else
    KSRC="$ROOT/kernel_oneplus_sm8750"
  fi
fi

if [[ -z "${MODS:-}" ]]; then
  MODS="$MODS_DEFAULT"
fi

if [[ -z "${DT:-}" ]]; then
  if [[ -d "$ROOT/private/devices/oneplus/sm8750-devicetrees" ]]; then
    DT="$ROOT/private/devices/oneplus/sm8750-devicetrees"
  elif [[ -d "$ROOT/kernel/oneplus/sm8750-devicetrees" ]]; then
    DT="$ROOT/kernel/oneplus/sm8750-devicetrees"
  else
    DT="$ROOT/kernel_oneplus_sm8750-devicetrees"
  fi
fi

PREBUILTS="${PREBUILTS:-$ROOT/prebuilts}"
KOUT="${KOUT:-$ROOT/out/ack-7.3}"
MOUT="${MOUT:-$ROOT/out/modules}"
DTBOUT="${DTBOUT:-$ROOT/out/dtbs}"
DIST="${DIST:-$ROOT/out/dist}"
CCACHE_DIR="${CCACHE_DIR:-$ROOT/out/ccache}"
JOBS="${JOBS:-8}"

CLANG_BIN="${CLANG_BIN:-$PREBUILTS/clang-r596125/bin}"
if [[ -d "$CLANG_BIN" ]]; then
  export PATH="$CLANG_BIN:$PREBUILTS/rust-1.98.1.p1/bin:$PREBUILTS/clang-tools/bin:$PATH"
  export LIBCLANG_PATH="${LIBCLANG_PATH:-$PREBUILTS/clang-r596125/lib}"
fi
if [[ -z "${KBUILD_PROCMACROLDFLAGS:-}" && -d "$PREBUILTS/musl-shim" && -d "$PREBUILTS/rust-1.98.1.p1/lib64" ]]; then
  export KBUILD_PROCMACROLDFLAGS="-fuse-ld=lld -nostdlib -L$PREBUILTS/musl-shim -L$PREBUILTS/rust-1.98.1.p1/lib64 -Wl,-rpath,$PREBUILTS/rust-1.98.1.p1/lib64 -lc_musl -lunwind"
fi

CLANG="${CLANG:-$(command -v clang || true)}"
LLVM_STRIP="${LLVM_STRIP:-$(command -v llvm-strip || true)}"
DEPMOD="${DEPMOD:-$(command -v depmod || true)}"
if [[ -z "$CLANG" || ! -x "$CLANG" ]]; then
  echo "ERROR: clang not found. Place ACK prebuilt clang-r596125 under \$PREBUILTS/clang-r596125 or set CLANG_BIN/CLANG." >&2
  exit 1
fi
CCACHE_BIN="$(command -v ccache || true)"
if [[ -n "$CCACHE_BIN" && "${USE_CCACHE:-1}" == "1" ]]; then
  export CCACHE_DIR
  CC_CMD="$CCACHE_BIN $CLANG"
else
  CC_CMD="$CLANG"
fi

# Strict GKI graded OOT warning flags: core tree stays CONFIG_WERROR=y;
# Reject diagnostics tied to bad calls, invalid results, and oversized ARM64 stack frames.
# Always force-include qcom_soc_config.h so qcom-soc/include/*.h IS_ENABLED(CONFIG_QCOM_*)
# prototypes resolve to real exported symbols instead of silently degrading to inline stubs.
if [[ -z "${KCFLAGS_OOT:-}" ]]; then
  KCFLAGS_OOT="-include $MODS/qcom-soc/qcom_soc_config.h -Wno-error"
  KCFLAGS_OOT+=" -Werror=incompatible-pointer-types -Werror=implicit-function-declaration -Werror=array-bounds"
  KCFLAGS_OOT+=" -Werror=format -Werror=format-security -Werror=return-type"
  KCFLAGS_OOT+=" -Werror=uninitialized -Werror=sometimes-uninitialized -Werror=frame-larger-than"
  KCFLAGS_OOT+=" -Werror=macro-redefined -Werror=enum-compare -Werror=ignored-qualifiers"
fi

# Prefer Android DTC 1.6.0 / fdtoverlay / fdtoverlaymerge / mkdtboimg from AOSP
# kernel-build-tools (or an optional OPLUS_HOST_REF tree) before falling back to PATH.
KBT_BIN="${KBT_BIN:-$PREBUILTS/kernel-build-tools/linux-x86/bin}"
OPLUS_HOST_REF="${OPLUS_HOST_REF:-}"

_find_tool() {
  local cur="$1"; shift
  if [[ -n "$cur" && -x "$cur" ]]; then
    echo "$cur"; return 0
  fi
  local cand
  for cand in "$@"; do
    [[ -n "$cand" && -x "$cand" ]] && { echo "$cand"; return 0; }
  done
  return 1
}

# Keep the vendor compiler out of ACK's in-tree KUnit and module builds.
VENDOR_DTC="${VENDOR_DTC:-${DTC:-}}"
if [[ -z "$VENDOR_DTC" ]]; then
  VENDOR_DTC="$(_find_tool "" \
    "${OPLUS_HOST_REF:+$OPLUS_HOST_REF/device/qcom/sun-kernel/host/bin/dtc}" \
    "$KBT_BIN/dtc" || true)"
fi
export VENDOR_DTC
unset DTC

FDTOVERLAY="$(_find_tool "${FDTOVERLAY:-}" \
  "$KBT_BIN/fdtoverlay" \
  "${OPLUS_HOST_REF:+$OPLUS_HOST_REF/kernel_platform/out/msm-kernel-sun-perf/host/bin/fdtoverlay}" \
  "$(command -v fdtoverlay || true)" || true)"

FDTOVERLAYMERGE="$(_find_tool "${FDTOVERLAYMERGE:-}" \
  "$KBT_BIN/fdtoverlaymerge" \
  "${OPLUS_HOST_REF:+$OPLUS_HOST_REF/kernel_platform/out/msm-kernel-sun-perf/host/bin/fdtoverlaymerge}" \
  "$(command -v fdtoverlaymerge || true)" || true)"

MKDTBOIMG="$(_find_tool "${MKDTBOIMG:-}" \
  "$KBT_BIN/mkdtboimg" \
  "${OPLUS_HOST_REF:+$OPLUS_HOST_REF/kernel_platform/prebuilts/kernel-build-tools/linux-x86/bin/mkdtboimg}" \
  "$(command -v mkdtboimg || true)" || true)"

FDTGET="${FDTGET:-$(command -v fdtget || true)}"
FDTPUT="${FDTPUT:-$(command -v fdtput || true)}"
