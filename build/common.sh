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
KOUT="${KOUT:-$ROOT/out/ack-7.3-thinlto}"
MOUT="${MOUT:-$ROOT/out/modules-thinlto}"
DTBOUT="${DTBOUT:-$ROOT/out/dtbs}"
DIST="${DIST:-$ROOT/out/dist}"
CCACHE_DIR="${CCACHE_DIR:-$ROOT/out/ccache}"
JOBS="${JOBS:-8}"

CLANG_BIN="${CLANG_BIN:-$PREBUILTS/clang-r596125/bin}"
if [[ -d "$CLANG_BIN" ]]; then
  export PATH="$CLANG_BIN:$PREBUILTS/rust-1.98.1.p1/bin:$PREBUILTS/clang-tools/bin:$PATH"
  export LIBCLANG_PATH="${LIBCLANG_PATH:-$PREBUILTS/clang-r596125/lib}"
fi

CLANG="${CLANG:-$(command -v clang)}"
LLVM_STRIP="${LLVM_STRIP:-$(command -v llvm-strip)}"
DEPMOD="${DEPMOD:-$(command -v depmod)}"
CCACHE_BIN="$(command -v ccache || true)"
if [[ -n "$CCACHE_BIN" && "${USE_CCACHE:-1}" == "1" ]]; then
  export CCACHE_DIR
  CC_CMD="$CCACHE_BIN $CLANG"
else
  CC_CMD="$CLANG"
fi

# Strict GKI graded OOT warning flags: core tree stays CONFIG_WERROR=y;
# OOT modules allow harmless legacy warnings while blocking pointer, implicit-decl, and bounds bugs.
KCFLAGS_OOT="${KCFLAGS_OOT:--Wno-error -Werror=incompatible-pointer-types -Werror=implicit-function-declaration -Werror=array-bounds}"

# Prefer Android DTC 1.6.0 / fdtoverlaymerge / mkdtboimg from kernel build tools if present.
OPLUS_HOST_REF="/home/yuioto/Documents/agy/pkr110-lineages/oneplusoss_sm8750"
DTC="${DTC:-$OPLUS_HOST_REF/device/qcom/sun-kernel/host/bin/dtc}"
[[ -x "$DTC" ]] || DTC="$(command -v dtc)"

FDTOVERLAY="${FDTOVERLAY:-$OPLUS_HOST_REF/kernel_platform/out/msm-kernel-sun-perf/host/bin/fdtoverlay}"
[[ -x "$FDTOVERLAY" ]] || FDTOVERLAY="$(command -v fdtoverlay)"

FDTOVERLAYMERGE="${FDTOVERLAYMERGE:-$OPLUS_HOST_REF/kernel_platform/out/msm-kernel-sun-perf/host/bin/fdtoverlaymerge}"
[[ -x "$FDTOVERLAYMERGE" ]] || FDTOVERLAYMERGE="$(command -v fdtoverlaymerge || true)"

MKDTBOIMG="${MKDTBOIMG:-$OPLUS_HOST_REF/kernel_platform/prebuilts/kernel-build-tools/linux-x86/bin/mkdtboimg}"
[[ -x "$MKDTBOIMG" ]] || MKDTBOIMG="$(command -v mkdtboimg || true)"
