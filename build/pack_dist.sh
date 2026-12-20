#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
# Assemble AOSP upstream-style three-partition GKI prebuilt dist directory (out/dist/):
#   - Unmodified Strict GKI Image + System.map + Module.symvers
#   - dtb.img, dtbo.img, and individual merged DTBs/DTBOs
#   - system_dlkm/lib/modules/  (in-tree ACK 7.3 GKI modules from common/bazel/modules_private.bzl)
#   - vendor_boot/lib/modules/  (Stage-1 OOT modules, qcom-gki-compat.ko pinned first)
#   - vendor_dlkm/lib/modules/  (Stage-2 OOT modules)
#   - BoardConfigKernel.mk      (standard AOSP device-kernel integration makefile)
set -euo pipefail
umask 022

source "$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)/common.sh"

VBOOT_LIST="$BUILD_DIR/modules.list.vendor_boot"
KREL="$(cat "$KOUT/include/config/kernel.release")"

echo "==> Packaging AOSP GKI dist for kernel release: $KREL"
rm -rf "$DIST"
mkdir -p \
  "$DIST/dtbs" \
  "$DIST/system_dlkm/lib/modules" \
  "$DIST/vendor_boot/lib/modules" \
  "$DIST/vendor_dlkm/lib/modules"

# 1. Core GKI kernel artifacts
cp -f "$KOUT/arch/arm64/boot/Image" "$DIST/Image"
cp -f "$KOUT/System.map" "$DIST/System.map"
cp -f "$KOUT/Module.symvers" "$DIST/Module.symvers"

# 2. DTB / DTBO artifacts (keep $DIST/dtbs/ strictly limited to SoC base DTBs so
#    standard AOSP $(wildcard $(BOARD_PREBUILT_DTBIMAGE_DIR)/*.dtb) never mixes in
#    pre-overlaid verification DTBs)
cp -f "$DTBOUT/merged/dtb.img" "$DIST/dtb.img"
if [[ -f "$DTBOUT/merged/dtbo.img" ]]; then
  cp -f "$DTBOUT/merged/dtbo.img" "$DIST/dtbo.img"
fi
cp -f "$DTBOUT/merged/sun-soc.dtb" "$DTBOUT/merged/sun-v2-soc.dtb" "$DIST/dtbs/"
if compgen -G "$DTBOUT/merged/*.dtbo" >/dev/null; then
  cp -f "$DTBOUT/merged/"*.dtbo "$DIST/dtbs/"
fi

# 3. Stage in-tree ACK 7.3 GKI modules (system_dlkm) and all built OOT modules,
#    strip debug symbols, and run depmod to build the full dependency DAG.
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
STAGE_MODS="$STAGE/lib/modules/$KREL"
mkdir -p "$STAGE_MODS/system_dlkm" "$STAGE_MODS/extra"

# Extract official AOSP arm64 GKI module list from unmodified common/bazel/modules_private.bzl
python3 - "$KSRC/bazel/modules_private.bzl" "$KOUT" "$STAGE_MODS/system_dlkm" <<'PY'
import pathlib, re, shutil, sys

bzl = pathlib.Path(sys.argv[1]).read_text()
kout = pathlib.Path(sys.argv[2])
dst = pathlib.Path(sys.argv[3])

def extract_list(var_name):
    m = re.search(rf"{var_name}\s*=\s*\[(.*?)\]", bzl, re.S)
    if not m:
        return []
    return re.findall(r'"([^"]+\.ko)"', m.group(1))

gki_rel = extract_list("_COMMON_GKI_MODULES_LIST") + extract_list("_ARM64_GKI_MODULES_LIST")
copied = 0
for rel in gki_rel:
    src = kout / rel
    if src.is_file():
        shutil.copy2(src, dst / src.name)
        copied += 1
print(f"Staged {copied} in-tree AOSP GKI modules for system_dlkm")
PY

for ko in "$STAGE_MODS/system_dlkm/"*.ko; do
  [[ -f "$ko" ]] && "$LLVM_STRIP" --strip-debug "$ko"
done

while IFS= read -r -d '' ko; do
  base="$(basename "$ko")"
  cp -f "$ko" "$STAGE_MODS/extra/$base"
  "$LLVM_STRIP" --strip-debug "$STAGE_MODS/extra/$base"
done < <(find "$MOUT" -name "*.ko" -print0 | sort -z)

cp -f "$KOUT/modules.builtin" "$STAGE_MODS/modules.builtin" 2>/dev/null || touch "$STAGE_MODS/modules.builtin"
cp -f "$KOUT/modules.builtin.modinfo" "$STAGE_MODS/modules.builtin.modinfo" 2>/dev/null || true
(cd "$STAGE_MODS" && ls system_dlkm/*.ko extra/*.ko > modules.order)

"$DEPMOD" -a -b "$STAGE" -F "$KOUT/System.map" "$KREL"

# 4. Partition into system_dlkm, vendor_boot (Stage-1), and vendor_dlkm (Stage-2)
#    with transitive closure promotion and deterministic topological ordering.
python3 - "$VBOOT_LIST" "$STAGE_MODS/modules.dep" "$STAGE_MODS/system_dlkm" "$STAGE_MODS/extra" "$DIST" <<'PY'
import pathlib, shutil, sys

vboot_list_path = pathlib.Path(sys.argv[1])
dep_path = pathlib.Path(sys.argv[2])
sys_dir = pathlib.Path(sys.argv[3])
extra_dir = pathlib.Path(sys.argv[4])
dist_dir = pathlib.Path(sys.argv[5])

sys_mods = sorted(p.name for p in sys_dir.glob("*.ko"))
oot_mods = sorted(p.name for p in extra_dir.glob("*.ko"))
sys_set = set(sys_mods)
oot_set = set(oot_mods)
all_set = sys_set | oot_set

deps = {m: [] for m in all_set}
for line in dep_path.read_text().splitlines():
    line = line.strip()
    if not line or ":" not in line:
        continue
    lhs, rhs = line.split(":", 1)
    mod = pathlib.Path(lhs.strip()).name
    if mod not in all_set:
        continue
    deps[mod] = [
        pathlib.Path(tok.strip()).name
        for tok in rhs.split()
        if pathlib.Path(tok.strip()).name in all_set and pathlib.Path(tok.strip()).name != mod
    ]

# Seed vendor_boot list
seed_vboot = []
for raw in vboot_list_path.read_text().splitlines():
    line = raw.split("#", 1)[0].strip()
    if line and line in oot_set and line not in seed_vboot:
        seed_vboot.append(line)

# Transitive dependency closure for vendor_boot (within OOT modules)
vboot_set = set(seed_vboot)
changed = True
while changed:
    changed = False
    for m in list(vboot_set):
        for d in deps.get(m, []):
            if d in oot_set and d not in vboot_set:
                vboot_set.add(d)
                changed = True

vdlkm_set = oot_set - vboot_set

def topo_sort(subset, preferred_order):
    pref_rank = {m: i for i, m in enumerate(preferred_order)}
    ordered = []
    visited = set()
    visiting = set()

    def visit(m):
        if m in visited:
            return
        if m in visiting:
            raise RuntimeError(f"Dependency cycle involving {m}")
        visiting.add(m)
        for d in sorted(deps.get(m, []), key=lambda x: (pref_rank.get(x, 10**9), x)):
            if d in subset:
                visit(d)
        visiting.remove(m)
        visited.add(m)
        ordered.append(m)

    if "qcom-gki-compat.ko" in subset:
        visit("qcom-gki-compat.ko")
    for m in sorted(subset, key=lambda x: (pref_rank.get(x, 10**9), x)):
        visit(m)
    return ordered

sys_load = topo_sort(sys_set, [])
vboot_load = topo_sort(vboot_set, seed_vboot)
vdlkm_load = topo_sort(vdlkm_set, [])

# Verify Stage-1 vendor_boot is strictly self-contained (zero deps on vendor_dlkm or system_dlkm,
# because first_stage_init loads vendor_boot before /system or /vendor_dlkm are mounted).
for m in vboot_load:
    bad_vdlkm = [d for d in deps[m] if d in vdlkm_set]
    assert not bad_vdlkm, f"vendor_boot module {m} depends on vendor_dlkm modules {bad_vdlkm}"
    bad_sys = [d for d in deps[m] if d in sys_set]
    assert not bad_sys, f"vendor_boot module {m} depends on system_dlkm modules {bad_sys}"

# SM8750 (sun) GKI system_dlkm blocklist (matches official sun blocklist plus unused/unsafe debug/non-HW GKI modules)
sys_blocklist_names = [
    "can-bcm", "can-gw", "can-raw", "kheaders", "ptp_kvm",
    "coresight", "coresight-etm4x", "coresight-funnel",
    "coresight-replicator", "coresight-trbe",
    "vcpu_stall_detector", "cctrng", "wonder",
]
sys_blocklist_set = {f"{n}.ko" for n in sys_blocklist_names}
sys_blocklist_text = "\n".join(f"blocklist {n}" for n in sys_blocklist_names) + "\n"

for part, src_dir, load_list in [
    ("system_dlkm", sys_dir, sys_load),
    ("vendor_boot", extra_dir, vboot_load),
    ("vendor_dlkm", extra_dir, vdlkm_load),
]:
    mod_dir = dist_dir / part / "lib" / "modules"
    for m in load_list:
        shutil.copy2(src_dir / m, mod_dir / m)
    eff_load = [m for m in load_list if not (part == "system_dlkm" and m in sys_blocklist_set)]
    load_content = "\n".join(eff_load) + "\n"
    order_content = "\n".join(load_list) + "\n"
    (mod_dir / "modules.load").write_text(load_content)
    (mod_dir / "modules.order").write_text(order_content)
    (mod_dir / "modules.blocklist").write_text(sys_blocklist_text if part == "system_dlkm" else "")
    (dist_dir / part / "modules.load").write_text(load_content)

print(f"AOSP GKI 3-partition module summary:")
print(f"  system_dlkm (GKI):     {len(sys_load)} modules")
print(f"  vendor_boot (Stage-1): {len(vboot_load)} modules (first={vboot_load[0]})")
print(f"  vendor_dlkm (Stage-2): {len(vdlkm_load)} modules")
PY

# 5. Generate per-partition depmod metadata matching AOSP partition mount paths:
#    system_dlkm -> /system/lib/modules/
#    vendor_boot -> /lib/modules/
#    vendor_dlkm -> /vendor/lib/modules/
for part in system_dlkm vendor_boot vendor_dlkm; do
  PSTAGE="$(mktemp -d)"
  PMOD="$PSTAGE/lib/modules/$KREL"
  mkdir -p "$PMOD"
  cp -f "$DIST/$part/lib/modules/"*.ko "$PMOD/"
  cp -f "$DIST/$part/lib/modules/modules.order" "$PMOD/modules.order"
  cp -f "$KOUT/modules.builtin" "$PMOD/modules.builtin" 2>/dev/null || touch "$PMOD/modules.builtin"
  cp -f "$KOUT/modules.builtin.modinfo" "$PMOD/modules.builtin.modinfo" 2>/dev/null || touch "$PMOD/modules.builtin.modinfo"
  if [[ "$part" == "vendor_dlkm" ]]; then
    mkdir -p "$PMOD/sys_ref" "$PMOD/vboot_ref"
    cp -f "$DIST/system_dlkm/lib/modules/"*.ko "$PMOD/sys_ref/"
    cp -f "$DIST/vendor_boot/lib/modules/"*.ko "$PMOD/vboot_ref/"
  fi
  "$DEPMOD" -a -b "$PSTAGE" -F "$KOUT/System.map" "$KREL"
  python3 - "$part" "$PMOD" "$DIST/$part/lib/modules" <<'PY'
import pathlib, sys
part, pmod, dst_dir = sys.argv[1], pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3])
prefix = {
    "system_dlkm": "/system/lib/modules/",
    "vendor_boot": "/lib/modules/",
    "vendor_dlkm": "/vendor/lib/modules/",
}[part]
own_mods = {p.stem.replace("-", "_") for p in dst_dir.glob("*.ko")}

out = []
for line in (pmod / "modules.dep").read_text().splitlines():
    if not line.strip() or line.startswith("sys_ref/") or line.startswith("vboot_ref/"):
        continue
    lhs, rhs = line.split(":", 1)
    lhs_out = prefix + pathlib.Path(lhs.strip()).name
    d_out = []
    for tok in rhs.split():
        name = pathlib.Path(tok.strip()).name
        if tok.startswith("sys_ref/"):
            assert part != "vendor_boot", f"vendor_boot depmod leaked system_dlkm dep: {line}"
            d_out.append("/system/lib/modules/" + name)
        elif tok.startswith("vboot_ref/"):
            d_out.append("/lib/modules/" + name)
        else:
            d_out.append(prefix + name)
    out.append(f"{lhs_out}: {' '.join(d_out)}".rstrip())
(dst_dir / "modules.dep").write_text("\n".join(out) + "\n")

# Filter modules.alias and modules.softdep to only modules belonging to this partition
for meta in ("modules.alias", "modules.softdep"):
    kept = []
    for line in (pmod / meta).read_text().splitlines():
        if not line.strip() or line.startswith("#"):
            kept.append(line)
            continue
        toks = line.split()
        # alias <pattern> <modname> | softdep <modname> ...
        mod = toks[-1] if meta == "modules.alias" else (toks[1] if len(toks) > 1 else "")
        if mod.replace("-", "_") in own_mods:
            kept.append(line)
    (dst_dir / meta).write_text("\n".join(kept) + "\n")
PY
  rm -rf "$PSTAGE"
done

# 6. Emit standard AOSP BoardConfigKernel.mk drop-in snippet
cat > "$DIST/BoardConfigKernel.mk" <<'EOF'
# SPDX-License-Identifier: Apache-2.0
# Standard AOSP kernel prebuilt integration snippet for OnePlus Ace 5 Pro (PKR110 / hummer / SM8750)
# Strict GKI android18-7.3 (Linux 7.3.1)

TARGET_KERNEL_DIR ?= $(patsubst %/,%,$(dir $(lastword $(MAKEFILE_LIST))))

BOARD_BOOT_HEADER_VERSION := 4
BOARD_INCLUDE_DTB_IN_BOOTIMG := true
BOARD_PREBUILT_DTBIMAGE_DIR := $(TARGET_KERNEL_DIR)/dtbs
BOARD_PREBUILT_DTBOIMAGE := $(TARGET_KERNEL_DIR)/dtbo.img
TARGET_PREBUILT_KERNEL := $(TARGET_KERNEL_DIR)/Image

# GKI system_dlkm modules (from unmodified ACK android18-7.3)
BOARD_SYSTEM_KERNEL_MODULES := $(wildcard $(TARGET_KERNEL_DIR)/system_dlkm/lib/modules/*.ko)
BOARD_SYSTEM_KERNEL_MODULES_LOAD := $(strip $(shell cat $(TARGET_KERNEL_DIR)/system_dlkm/lib/modules/modules.load))
BOARD_SYSTEM_KERNEL_MODULES_BLOCKLIST_FILE := $(TARGET_KERNEL_DIR)/system_dlkm/lib/modules/modules.blocklist

# Stage-1 vendor_boot ramdisk modules (qcom-gki-compat.ko pinned first)
BOARD_VENDOR_RAMDISK_KERNEL_MODULES := $(wildcard $(TARGET_KERNEL_DIR)/vendor_boot/lib/modules/*.ko)
BOARD_VENDOR_RAMDISK_KERNEL_MODULES_LOAD := $(strip $(shell cat $(TARGET_KERNEL_DIR)/vendor_boot/lib/modules/modules.load))
BOARD_VENDOR_RAMDISK_KERNEL_MODULES_BLOCKLIST_FILE := $(TARGET_KERNEL_DIR)/vendor_boot/lib/modules/modules.blocklist

# Stage-2 vendor_dlkm modules
BOARD_VENDOR_KERNEL_MODULES := $(wildcard $(TARGET_KERNEL_DIR)/vendor_dlkm/lib/modules/*.ko)
BOARD_VENDOR_KERNEL_MODULES_LOAD := $(strip $(shell cat $(TARGET_KERNEL_DIR)/vendor_dlkm/lib/modules/modules.load))
BOARD_VENDOR_KERNEL_MODULES_BLOCKLIST_FILE := $(TARGET_KERNEL_DIR)/vendor_dlkm/lib/modules/modules.blocklist
EOF

echo "==> Final AOSP out/dist summary:"
du -sh "$DIST" "$DIST/Image" "$DIST/dtb.img" "$DIST/dtbo.img" \
  "$DIST/system_dlkm" "$DIST/vendor_boot" "$DIST/vendor_dlkm" 2>/dev/null || true
