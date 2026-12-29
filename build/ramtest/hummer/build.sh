#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
set -euo pipefail
umask 022
here="$(dirname "$(readlink -f "$0")")"
console=()
stream=()
if [[ ${1:-} == --console ]]; then
    console=(--console)
    shift
elif [[ ${1:-} == --stream ]]; then
    stream=(--stream)
    shift
fi
[[ $# == 1 ]] || { echo "usage: $0 [--console|--stream] NEW_OUTPUT_DIRECTORY" >&2; exit 2; }
export USE_CCACHE=0 LC_ALL=C PYTHONDONTWRITEBYTECODE=1
export KBUILD_BUILD_USER="${KBUILD_BUILD_USER:-yuioto}" KBUILD_BUILD_HOST="${KBUILD_BUILD_HOST:-yukire}"
JOBS="${JOBS:-4}"
# shellcheck source=../../common.sh
source "$here/../../common.sh"
hummer_require_kernel
export PYTHONPATH="$BUILD_DIR"
mkboot="${MKBOOTIMG:-$ROOT/system/tools/mkbootimg/mkbootimg.py}"
if [[ ! -f "$mkboot" && -n "$OPLUS_HOST_REF" ]]; then
    mkboot="$OPLUS_HOST_REF/kernel_platform/tools/mkbootimg/mkbootimg.py"
fi
[[ -f "$mkboot" ]] || { echo 'Set MKBOOTIMG to the Android mkbootimg.py' >&2; exit 2; }
out="$(realpath -m "$1")"
case "$out/" in
    "$KOUT/"*|"$DIST/"*|"$KSRC/"*|"$MODS/"*|*[[:space:]]*) echo 'Use a separate output directory without spaces' >&2; exit 2;;
esac
root="$out/root"
tree="$out/obj"
cmp "$DIST/Image" "$KOUT/arch/arm64/boot/Image"
test -z "$(git --no-optional-locks -C "$KSRC" status --porcelain)"
mkdir "$out"
sha256sum "$DIST/SHA256SUMS" "$KOUT"/{.config,Module.symvers,arch/arm64/boot/Image} >"$out/before"
cp -a --reflink=auto -- "$KOUT" "$tree"
[[ ! "$tree/.config" -ef "$KOUT/.config" ]]
"$KSRC/scripts/config" --file "$tree/.config" --set-str INITRAMFS_SOURCE "$root" \
    -e INITRAMFS_COMPRESSION_GZIP -e INITRAMFS_FORCE \
    --set-val INITRAMFS_ROOT_UID "$(id -u)" --set-val INITRAMFS_ROOT_GID "$(id -g)"
BINDGEN="${BINDGEN:-$PREBUILTS/clang-tools/bin/bindgen}"
args=(-j"${JOBS:-4}" -C "$KSRC" O="$tree" ARCH=arm64 LLVM=1 LLVM_IAS=1 BINDGEN="$BINDGEN")
make "${args[@]}" olddefconfig
"$KSRC/scripts/diffconfig" "$KOUT/.config" "$tree/.config" | tee "$out/config-diff"
if grep -Ev '^ *[-+]?(INITRAMFS_|RD_GZIP)' "$out/config-diff"; then echo 'configuration drift'; exit 1; fi
for sym in CONFIG_INITRAMFS_FORCE=y CONFIG_INITRAMFS_COMPRESSION_GZIP=y CONFIG_WERROR=y CONFIG_ARM64_4K_PAGES=y CONFIG_STATIC_USERMODEHELPER_PATH=\"\" '# CONFIG_SCSI_UFS_QCOM is not set' '# CONFIG_MMC_SDHCI_MSM is not set' '# CONFIG_PSTORE_BLK is not set'; do
    grep -Fxq "$sym" "$tree/.config" || { echo "missing $sym";exit 1; }
done
args+=(CC="$CLANG")
if [[ -n "${KBUILD_PROCMACROLDFLAGS:-}" ]]; then
    args+=(KBUILD_PROCMACROLDFLAGS="$KBUILD_PROCMACROLDFLAGS")
fi
if (( ${#console[@]} )); then
    cp -r "$here/console" "$out/console"
    make "${args[@]}" modules_prepare
    make "${args[@]}" M="$out/console" modules
    llvm-strip --strip-debug "$out/console/hummer_console.ko"
fi
python3 "$here/smoke_stage.py" "$DIST" "$out" "${console[@]}" "${stream[@]}"
test -x "$root/init"
make "${args[@]}" Image
cmp "$DIST/kernel.release" "$tree/include/config/kernel.release"
python3 "$here/check_archive.py" "$tree/usr/initramfs_inc_data" "$root"
cp --reflink=auto "$tree/arch/arm64/boot/Image" "$out/Image"
cp --reflink=auto "$tree/usr/initramfs_inc_data" "$out/initramfs.cpio.gz"
cp "$tree/.config" "$out/config"
cmdline="$(python3 "$here/smoke_check.py" --cmdline)"
python3 "$mkboot" --header_version 4 --kernel "$out/Image" --cmdline "$cmdline" --output "$out/boot-ram.img"
python3 "$here/smoke_check.py" "$out" "$KOUT"
sha256sum -c "$out/before"
cd "$out"
cp "$here"/{smoke_init.c,smoke.list} .
sha256sum boot-ram.img Image config root/init initramfs.cpio.gz smoke_modules.h smoke_init.c smoke.list > SHA256SUMS
if (( ${#stream[@]} )); then
    cp "$here"/{transfer.h,ram_crypto.h} .
    sha256sum transfer.h ram_crypto.h verify.pem >> SHA256SUMS
fi
if (( ${#console[@]} )); then
    sha256sum console/{Kbuild,hummer_console.c,hummer_console.ko} >> SHA256SUMS
fi
head -2 SHA256SUMS
