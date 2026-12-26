#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
# Compile SM8750 (sun / sun-v2) base DTBs and PKR110 (hummer-24811) overlays
# using the Android tree's DTC, compose SoC DTBs (dtb.img) and merged DTBOs (dtbo.img),
# and verify full fdtoverlay application.
set -euo pipefail
umask 022

source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/common.sh"

for req_var in VENDOR_DTC FDTOVERLAY FDTOVERLAYMERGE MKDTBOIMG FDTGET FDTPUT; do
  if [[ -z "${!req_var:-}" || ! -x "${!req_var}" ]]; then
    echo "ERROR: required host tool $req_var not found. Install dtc/libfdt-tools and kernel-build-tools or set KBT_BIN/OPLUS_HOST_REF." >&2
    exit 1
  fi
done

if [[ "$VENDOR_DTC" -ef /usr/bin/dtc ]]; then
  echo "ERROR: select an Android vendor DTC with VENDOR_DTC or KBT_BIN" >&2
  exit 1
fi
echo "==> Vendor DTS compiler: $VENDOR_DTC"
"$VENDOR_DTC" -v

thermal_profile="${HUMMER_THERMAL_PROFILE:-board}"
case "$thermal_profile" in
  board) board_src=hummer-24811-sun-overlay.dts ;;
  qcom) board_src=hummer-24811-sun-qcom-thermal.dts ;;
  *) echo "ERROR: invalid HUMMER_THERMAL_PROFILE: $thermal_profile" >&2; exit 1 ;;
esac
echo "==> Hummer thermal profile: $thermal_profile"

mkdir -p "$DTBOUT/base" "$DTBOUT/soc" "$DTBOUT/board" "$DTBOUT/merged"

INC_FLAGS=(
  -I"$DT"
  -I"$DT/qcom"
  -I"$DT/oplus"
  -I"$DT/bindings"
  -I"$MODS/qcom-soc/include"
  -I"$MODS/qcom-soc/include/uapi"
  -I"$MODS/oplus/include"
  -I"$MODS/qcom/opensource/audio-kernel/include"
  -I"$MODS/qcom/opensource/audio-kernel/include/uapi"
  -I"$MODS/qcom/opensource/camera-kernel"
  -I"$MODS/qcom/opensource/camera-kernel/include/uapi"
  -I"$MODS/qcom/opensource/display-drivers/include"
  -I"$MODS/qcom/opensource/display-drivers/include/uapi"
  -I"$MODS/qcom/opensource/video-driver/include"
  -I"$MODS/qcom/opensource/mm-drivers/hw_fence/include"
  -I"$MODS/qcom/opensource/mmrm-driver/include"
  -I"$MODS/qcom/opensource/synx-kernel"
  -I"$MODS/qcom/opensource/synx-kernel/include"
  -I"$MODS/qcom/opensource/dsp-kernel/include"
  -I"$MODS/qcom/opensource/eva-kernel/include"
  -I"$MODS/qcom/opensource/graphics-kernel/include"
  -I"$KSRC/include"
  -I"$KSRC/scripts/dtc/include-prefixes"
)

compile_dts() {
  local src="$1"
  local dst="$2"
  local extra_inc=("${@:3}")
  local tmp="${dst}.dts.tmp"
  local srcdir
  srcdir="$(dirname "$src")"

  "$CLANG" -E -nostdinc -undef -D__DTS__ -x assembler-with-cpp \
    -I"$srcdir" "${extra_inc[@]}" "${INC_FLAGS[@]}" \
    -o "$tmp" "$src"

  "$VENDOR_DTC" -@ -q -O dtb -o "$dst" -i "$srcdir" -i "$DT" -i "$DT/qcom" "$tmp"
  rm -f "$tmp"
}

echo "==> [1/5] Compiling base SoC DTBs (sun, sun-v2)"
compile_dts "$DT/qcom/sun.dts"    "$DTBOUT/base/sun.dtb"
compile_dts "$DT/qcom/sun-v2.dts" "$DTBOUT/base/sun-v2.dtb"

echo "==> [2/5] Compiling SoC-level techpack overlays"
SOC_COMMON_OVERLAYS=(
  "$MODS/qcom/opensource/audio-devicetree/sun-audio.dts:sun-audio.dtbo"
  "$MODS/qcom/opensource/data-devicetree/sun-ipa.dts:sun-ipa.dtbo"
  "$MODS/qcom/opensource/display-devicetree/display/sun-sde.dts:sun-sde.dtbo"
  "$MODS/qcom/opensource/dsp-devicetree/sun/sun-dsp.dts:sun-dsp.dtbo"
  "$MODS/qcom/opensource/fingerprint-devicetree/sun-fingerprint.dts:sun-fingerprint.dtbo"
  "$MODS/qcom/opensource/mm-devicetree/hw_fence/sun-hw-fence.dts:sun-hw-fence.dtbo"
  "$MODS/qcom/opensource/mmrm-devicetree/sun/sun-mmrm.dts:sun-mmrm.dtbo"
  "$MODS/qcom/opensource/synx-devicetree/synx/sun-synx.dts:sun-synx.dtbo"
)
SOC_V1_OVERLAYS=(
  "$MODS/qcom/opensource/eva-devicetree/sun-eva.dts:sun-eva.dtbo"
  "$MODS/qcom/opensource/graphics-devicetree/gpu/sun-gpu.dts:sun-gpu.dtbo"
  "$MODS/qcom/opensource/video-devicetree/sun-vidc.dts:sun-vidc.dtbo"
)
SOC_V2_OVERLAYS=(
  "$MODS/qcom/opensource/eva-devicetree/sun-eva-v2.dts:sun-eva-v2.dtbo"
  "$MODS/qcom/opensource/graphics-devicetree/gpu/sun-v2-gpu.dts:sun-v2-gpu.dtbo"
  "$MODS/qcom/opensource/video-devicetree/sun-vidc-v2.dts:sun-vidc-v2.dtbo"
)

for item in "${SOC_COMMON_OVERLAYS[@]}" "${SOC_V1_OVERLAYS[@]}" "${SOC_V2_OVERLAYS[@]}"; do
  src="${item%%:*}"
  outname="${item##*:}"
  parent="$(dirname "$(dirname "$src")")"
  compile_dts "$src" "$DTBOUT/soc/$outname" -I"$parent"
done

echo "==> [3/5] Compiling hummer-24811 board overlays (T0/retail & EVB)"
# Generic QCOM board overlays precede Oplus hummer-24811 overlays so device-specific
# properties always take precedence; hummer-24811-sun-overlay.dtbo is passed as the
# fdtoverlaymerge base (-i) so root metadata (model, compatible, board-id, project-id)
# stays authoritative for Qualcomm ABL DTBO selection.
BOARD_BASE_OVERLAY="$DT/oplus/$board_src:hummer-24811-sun-overlay.dtbo"
BOARD_QCOM_OVERLAYS=(
  "$MODS/qcom/opensource/bt-devicetree/sun-peach-bt-v8.dts:sun-peach-bt-v8.dtbo"
  "$MODS/qcom/opensource/mm-devicetree/sun-mm-mtp-v8-overlay.dts:sun-mm-mtp-v8-overlay.dtbo"
  "$MODS/qcom/opensource/eSE-devicetree/sun-ese-mtp.dts:sun-ese-mtp.dtbo"
)
BOARD_OPLUS_OVERLAYS=(
  "$MODS/qcom/opensource/display-devicetree/oplus/hummer-24811-display-sun-overlay.dts:hummer-24811-display-sun-overlay.dtbo"
  "$MODS/qcom/opensource/audio-devicetree/oplus/hummer-24811-audio-sun-overlay.dts:hummer-24811-audio-sun-overlay.dtbo"
  "$MODS/qcom/opensource/wlan/wlan-devicetree/oplus/hummer_sun-peach-cnss-v8-overlay.dts:hummer_sun-peach-cnss-v8-overlay.dtbo"
)
BOARD_CAM_T0="$MODS/qcom/opensource/camera-devicetree/oplus/hummer-camera-overlay-T0.dts:hummer-camera-overlay-T0.dtbo"
BOARD_CAM_EVB="$MODS/qcom/opensource/camera-devicetree/oplus/hummer-camera-overlay-evb.dts:hummer-camera-overlay-evb.dtbo"

for item in "$BOARD_BASE_OVERLAY" "${BOARD_QCOM_OVERLAYS[@]}" "${BOARD_OPLUS_OVERLAYS[@]}" "$BOARD_CAM_T0" "$BOARD_CAM_EVB"; do
  src="${item%%:*}"
  outname="${item##*:}"
  parent="$(dirname "$(dirname "$src")")"
  compile_dts "$src" "$DTBOUT/board/$outname" -I"$parent"
done

echo "==> [4/5] Merging SoC DTBs and hummer-24811 DTBOs"
SOC_V1_LIST=()
for item in "${SOC_COMMON_OVERLAYS[@]}" "${SOC_V1_OVERLAYS[@]}"; do
  SOC_V1_LIST+=("$DTBOUT/soc/${item##*:}")
done
SOC_V2_LIST=()
for item in "${SOC_COMMON_OVERLAYS[@]}" "${SOC_V2_OVERLAYS[@]}"; do
  SOC_V2_LIST+=("$DTBOUT/soc/${item##*:}")
done

"$FDTOVERLAY" -i "$DTBOUT/base/sun.dtb"    -o "$DTBOUT/merged/sun-soc.dtb"    "${SOC_V1_LIST[@]}"
"$FDTOVERLAY" -i "$DTBOUT/base/sun-v2.dtb" -o "$DTBOUT/merged/sun-v2-soc.dtb" "${SOC_V2_LIST[@]}"

# Concatenate SoC DTBs into standard Qualcomm dtb.img
cat "$DTBOUT/merged/sun-soc.dtb" "$DTBOUT/merged/sun-v2-soc.dtb" > "$DTBOUT/merged/dtb.img"

BOARD_TAIL=()
for item in "${BOARD_QCOM_OVERLAYS[@]}" "${BOARD_OPLUS_OVERLAYS[@]}"; do
  BOARD_TAIL+=("$DTBOUT/board/${item##*:}")
done

"$FDTOVERLAYMERGE" \
  -i "$DTBOUT/board/hummer-24811-sun-overlay.dtbo" \
  -o "$DTBOUT/merged/hummer-24811-T0.dtbo" \
  "${BOARD_TAIL[@]}" "$DTBOUT/board/hummer-camera-overlay-T0.dtbo"

"$FDTOVERLAYMERGE" \
  -i "$DTBOUT/board/hummer-24811-sun-overlay.dtbo" \
  -o "$DTBOUT/merged/hummer-24811-evb.dtbo" \
  "${BOARD_TAIL[@]}" "$DTBOUT/board/hummer-camera-overlay-evb.dtbo"

# Verify merged DTBO root metadata required for Qualcomm ABL board matching
for variant in T0 evb; do
  dtbo="$DTBOUT/merged/hummer-24811-$variant.dtbo"
  ids="$("$FDTGET" -t x "$DTBOUT/board/hummer-camera-overlay-$variant.dtbo" / oplus,hw-id)"
  if [[ "$variant" == T0 ]]; then
    expected=(10 11 18 19 20 21 28)
  else
    expected=(8 9 a)
  fi
  read -r -a actual <<< "$ids"
  [[ "${#actual[@]}" == "${#expected[@]}" ]] || { echo "ERROR: $variant unexpected hw-id list: $ids" >&2; exit 1; }
  for id in "${expected[@]}"; do
    [[ " $ids " == *" $id "* ]] || { echo "ERROR: $variant missing hw-id $id" >&2; exit 1; }
  done
  "$FDTPUT" -t x "$dtbo" / oplus,hw-id "${expected[@]}"
  [[ "$("$FDTGET" -t x "$dtbo" / oplus,hw-id)" == "${expected[*]}" ]] || exit 1
  m="$("$FDTGET" "$dtbo" / model)"
  c="$("$FDTGET" "$dtbo" / compatible)"
  b="$("$FDTGET" -t x "$dtbo" / qcom,board-id)"
  p="$("$FDTGET" -t x "$dtbo" / oplus,project-id)"
  [[ "$m" == *"hummer"* ]]       || { echo "ERROR: $dtbo bad model: $m" >&2; exit 1; }
  [[ "$c" == *"qcom,sun-mtp"* ]] || { echo "ERROR: $dtbo bad compatible: $c" >&2; exit 1; }
  [[ "$c" != *"qcom, "* ]]       || { echo "ERROR: $dtbo whitespace typo in compatible: $c" >&2; exit 1; }
  [[ "$b" == "40008 0" ]]        || { echo "ERROR: $dtbo bad qcom,board-id: $b" >&2; exit 1; }
  [[ "$p" == "60eb" ]]           || { echo "ERROR: $dtbo bad oplus,project-id: $p" >&2; exit 1; }
done

# Check all board/SoC combinations and reap every verifier, including failed ones.
pids=()
failed=0
wait_for_overlays() {
  local pid
  for pid in "${pids[@]}"; do
    wait "$pid" || failed=1
  done
  pids=()
}
for soc in sun sun-v2; do
  for variant in T0 evb; do
    suffix=""
    if [[ "$variant" == evb ]]; then suffix="-evb"; fi
    "$FDTOVERLAY" -i "$DTBOUT/merged/$soc-soc.dtb" \
      -o "$DTBOUT/merged/$soc-hummer-24811$suffix.dtb" \
      "$DTBOUT/merged/hummer-24811-$variant.dtbo" &
    pids+=("$!")
    if (( ${#pids[@]} >= JOBS )); then wait_for_overlays; fi
  done
done
wait_for_overlays
(( failed == 0 )) || { echo "ERROR: failed to apply a hummer DTBO" >&2; exit 1; }

python3 "$BUILD_DIR/verify_hummer_dtb.py" --fdtget "$FDTGET" --thermal-profile "$thermal_profile" \
  "$DTBOUT"/merged/{sun,sun-v2}-hummer-24811{,-evb}.dtb

echo "==> [5/5] Packing Android dtbo.img (page_size=4096)"
"$MKDTBOIMG" create "$DTBOUT/merged/dtbo.img" --page_size=4096 \
  "$DTBOUT/merged/hummer-24811-T0.dtbo" \
  "$DTBOUT/merged/hummer-24811-evb.dtbo"

ls -lh "$DTBOUT/merged/"
