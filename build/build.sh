#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
# Unified Strict GKI build & dist entry point for OnePlus Ace 5 Pro (PKR110 / hummer / SM8750)
# targeting unmodified Google ACK android18-7.3 (Linux 7.3.x).
#
# Usage:
#   ./build/build.sh             # Build modules + DTBs + pack out/dist (assumes core Image exists, or builds it if missing)
#   ./build/build.sh --all       # Rebuild core ACK Image + all 32 module stages + DTBs + out/dist
#   ./build/build.sh --kernel    # Rebuild core ACK Image only
#   ./build/build.sh --modules   # Rebuild all 32 OOT module stages only
#   ./build/build.sh --dtbs      # Rebuild sun/sun-v2 DTBs & hummer-24811 DTBOs only
#   ./build/build.sh --dist      # Repack out/dist only
#
# HUMMER_THERMAL_PROFILE=board keeps the board trips. Select qcom for the
# Sun AIDL thermal service when building DTBs. Repacking reuses existing DTBs.
set -euo pipefail
umask 022

BUILD_DIR="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
source "$BUILD_DIR/common.sh"

MODE="${1:---default}"

case "$MODE" in
  --all)
    "$BUILD_DIR/build_kernel.sh"
    "$BUILD_DIR/build_modules.sh"
    "$BUILD_DIR/build_dtbs.sh"
    "$BUILD_DIR/pack_dist.sh"
    ;;
  --default)
    if [[ ! -f "$KOUT/arch/arm64/boot/Image" || ! -f "$KOUT/Module.symvers" ]]; then
      "$BUILD_DIR/build_kernel.sh"
    fi
    "$BUILD_DIR/build_modules.sh"
    "$BUILD_DIR/build_dtbs.sh"
    "$BUILD_DIR/pack_dist.sh"
    ;;
  --kernel)
    "$BUILD_DIR/build_kernel.sh"
    ;;
  --modules)
    "$BUILD_DIR/build_modules.sh"
    ;;
  --dtbs)
    "$BUILD_DIR/build_dtbs.sh"
    ;;
  --dist)
    "$BUILD_DIR/pack_dist.sh"
    ;;
  -h|--help)
    sed -n '2,12p' "$0"
    ;;
  *)
    echo "Unknown option: $MODE (use --help)" >&2
    exit 1
    ;;
esac
