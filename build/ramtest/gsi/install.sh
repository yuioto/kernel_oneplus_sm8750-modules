#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
# Run from the kernel workspace. Keep the inspector outside the source tree.
set -euo pipefail
umask 022
here=$(dirname "$(realpath "${BASH_SOURCE[0]}")")
name=${1:-gsi-tools}
[[ $# -le 1 && $name =~ ^[A-Za-z0-9_][-A-Za-z0-9_.]*$ ]] ||
    { echo "Usage: $0 [NEW_DIRECTORY_NAME_UNDER_OUT]" >&2; exit 2; }
[[ $(realpath build/ramtest/gsi) == "$here" && -f build/ramtest/android_image.h ]] ||
    { echo "Run from the kernel workspace root" >&2; exit 2; }
target="$PWD/out/$name"
if [[ -e $target || -L $target ]]; then
    echo "Choose a new directory under out/" >&2
    exit 2
fi
mkdir -p out
stage=$(mktemp -d "$PWD/out/.gsi-tools.XXXXXXXX")
cleanup() {
    if [[ -d $stage && ! -L $stage ]]; then
        local file
        for file in gsi_boot gsi_boot.c android_image.h boot_gsi_ram.py test_gsi_tools.py; do
            if [[ -f $stage/$file ]]; then
                unlink "$stage/$file"
            fi
        done
        rmdir "$stage"
    fi
}
trap cleanup EXIT
install -m 0644 "$here/gsi_boot.c" "$here/../android_image.h" "$stage/"
install -m 0755 "$here/boot_gsi_ram.py" "$here/test_gsi_tools.py" "$stage/"
python3 -B build/ramtest/android_cc.py "$stage/gsi_boot.c" "$stage/gsi_boot"
qemu-aarch64 "$stage/gsi_boot" --selftest
python3 -BO "$stage/test_gsi_tools.py"
mv -T --no-clobber "$stage" "$target"
[[ ! -d $stage ]] || { echo "Destination appeared during installation" >&2; exit 1; }
trap - EXIT
echo "Installed $target/boot_gsi_ram.py"
