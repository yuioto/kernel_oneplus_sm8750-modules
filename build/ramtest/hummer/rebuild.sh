# SPDX-License-Identifier: GPL-2.0-only
# Sourced by build_modules.sh to reuse the exact OOT stage configuration.
[[ $# == 3 && $1 == --ram-ko && $2 =~ ^[a-zA-Z0-9_][-a-zA-Z0-9_]*\.ko$ && -n $3 ]] ||
    { echo "usage: build_modules.sh [--ram-ko NAME.ko SCRATCH_DIR]" >&2; exit 2; }

ram_out="$(realpath -m -- "$3")"
for tree in "$KOUT" "$MOUT" "$DIST" "$KSRC" "$MODS"; do
    canonical="$(realpath -e -- "$tree")"
    case "$ram_out/" in
        "$canonical/"*|*[[:space:]]*)
            echo "use a separate scratch directory without spaces" >&2; exit 2 ;;
    esac
done
cmp "$KOUT/arch/arm64/boot/Image" "$DIST/Image"
cmp "$KOUT/include/config/kernel.release" "$DIST/kernel.release"
cmp "$KOUT/Module.symvers" "$DIST/Module.symvers"
ram_id="$(sha256sum "$DIST/SHA256SUMS" | cut -d' ' -f1)"
ram_pick="$(PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$BUILD_DIR" python3 - "$MOUT" "$2" "$DIST" <<'PY'
from pathlib import Path
import re
import sys
from ramtest.hummer.ram_sign import ALLOWED
from verify_dist import module_name, require
import verify_dist

root, name, dist = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
require(module_name(name[:-3]) in ALLOWED, "module not in diagnostic catalog")
require((dist / "vendor_boot/lib/modules" / name).is_file() or
        (dist / "vendor_dlkm/lib/modules" / name).is_file(), "expected a vendor module")
require(name != "gpio-shared-proxy.ko", "signed GKI module")
matches = []
for stage in (Path(verify_dist.__file__).parent / "modules.stages").read_text().splitlines():
    listing = root / stage / "modules.order"
    if not listing.is_file():
        continue
    for obj in listing.read_text().splitlines():
        if Path(obj).name == name[:-3] + ".o":
            require(re.fullmatch(r"[-a-zA-Z0-9_/]+\.o", obj) and not obj.startswith("/"),
                    "invalid Kbuild path")
            matches.append((stage, obj[:-2] + ".ko"))
require(len(matches) == 1, "need one matching stage from the full build")
print(*matches[0])
PY
)"
read -r ram_stage ram_target <<<"$ram_pick"
ram_tag="$ram_id $ram_stage $ram_target"
if [[ ! -e $ram_out ]]; then
    mkdir -p "$(dirname "$ram_out")"
    mkdir "$ram_out"
    printf '%s\n' "$ram_tag" >"$ram_out/.ram-target"
fi
[[ -f $ram_out/.ram-target && ! -L $ram_out/.ram-target &&
   $(cat "$ram_out/.ram-target") == "$ram_tag" ]] ||
    { echo "scratch directory belongs to a different build or module" >&2; exit 2; }
exec {ram_fd}<"$ram_out/.ram-target"
flock -n "$ram_fd" || { echo "scratch directory is busy" >&2; exit 2; }
[[ ! -L $ram_out/objects && ! -L $ram_out/siblings.symvers ]] || exit 2
mkdir -p "$ram_out/objects"
# Only publish a complete output after make and strip both succeed.
if [[ -e "$ram_out/$2" || -L "$ram_out/$2" ]]; then
    mv -T "$ram_out/$2" "$ram_out/objects/.previous"
fi
# A single-target build must still resolve its sibling module exports.
awk -v own="${ram_target%.ko}" '$3 != own' "$MOUT/$ram_stage/Module.symvers" >"$ram_out/siblings.symvers"
