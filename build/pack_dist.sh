#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
# Assemble and verify the three Android module partitions before replacing DIST.
set -euo pipefail
umask 022
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/common.sh"
hummer_require_kernel

exec python3 -B "$BUILD_DIR/pack_dist.py" \
  --ksrc "$KSRC" --kout "$KOUT" --mout "$MOUT" --dtbout "$DTBOUT" \
  --dist "$DIST" --strip "$LLVM_STRIP" --depmod "$DEPMOD"
