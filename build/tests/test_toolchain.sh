#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
# Verify tool discovery against a mock ACK and two Android layouts.
set -euo pipefail
umask 022

build=$(dirname "$(dirname "$(realpath "$0")")")
root=$(mktemp -d)
trap 'rm -rf -- "$root"' EXIT
unset CLANG CLANG_BIN RUST_BIN LIBCLANG_PATH KBUILD_PROCMACROLDFLAGS DTC VENDOR_DTC
ROOT=$root
KSRC=$root/common
PREBUILTS=$root/prebuilts
KBT_BIN=$PREBUILTS/kernel-build-tools/linux-x86/bin
OPLUS_HOST_REF=$root/oneplus
refbin=$OPLUS_HOST_REF/device/qcom/sun-kernel/host/bin
mkdir -p "$KSRC/bazel" "$KBT_BIN" "$refbin" "$PREBUILTS"/{musl-shim,clang-test/{bin,lib},rust-9.8.p1/{bin,lib64}}
cat > "$KSRC/bazel/constants.scl" <<'EOF'
CLANG_VERSION="test"
RUSTC_VERSION = "9.8.p1"
EOF
for tool in "$PREBUILTS/clang-test/bin/clang" "$PREBUILTS/rust-9.8.p1/bin/rustc" \
            "$KBT_BIN/dtc" "$refbin/dtc"; do
    touch "$tool"
    chmod 0755 "$tool"
done
(
    source "$build/common.sh"
    [[ "$CLANG" == "$PREBUILTS/clang-test/bin/clang" ]]
    [[ "$LIBCLANG_PATH" == "$PREBUILTS/clang-test/lib" ]]
    [[ "$(command -v rustc)" == "$PREBUILTS/rust-9.8.p1/bin/rustc" ]]
    [[ "$KBUILD_PROCMACROLDFLAGS" == *"$PREBUILTS/rust-9.8.p1/lib64"* ]]
    [[ "$VENDOR_DTC" == "$KBT_BIN/dtc" && ! -v DTC ]]
)
(
    KBT_BIN=$root/empty
    source "$build/common.sh"
    [[ "$VENDOR_DTC" == "$refbin/dtc" && ! -v DTC ]]
)
(
    CLANG_BIN=$root/custom/bin
    RUST_BIN=$root/rust/bin
    mkdir -p "$CLANG_BIN" "$RUST_BIN"
    ln -s "$PREBUILTS/clang-test/bin/clang" "$CLANG_BIN/clang"
    ln -s "$PREBUILTS/rust-9.8.p1/bin/rustc" "$RUST_BIN/rustc"
    export DTC="$refbin/dtc"
    source "$build/common.sh"
    [[ "$CLANG" == "$CLANG_BIN/clang" && "$LIBCLANG_PATH" == "$root/custom/lib" ]]
    [[ "$(command -v rustc)" == "$RUST_BIN/rustc" && ! -v KBUILD_PROCMACROLDFLAGS ]]
    [[ "$VENDOR_DTC" == "$refbin/dtc" && ! -v DTC ]]
)
echo "ACK, standalone and explicit tool discovery passed"
