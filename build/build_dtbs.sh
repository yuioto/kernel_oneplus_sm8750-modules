#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
# Compile SM8750 (sun / sun-v2) base DTBs and PKR110 (hummer-24811) overlays
# using Android DTC 1.6.0, compose SoC DTBs (dtb.img) and merged DTBOs (dtbo.img),
# and verify full fdtoverlay application.
set -euo pipefail
umask 022

source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/common.sh"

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

  "$DTC" -@ -q -O dtb -o "$dst" -i "$srcdir" -i "$DT" -i "$DT/qcom" "$tmp"
  rm -f "$tmp"
}

echo "==> [1/5] Compiling base SoC DTBs (sun, sun-v2)"
compile_dts "$DT/qcom/sun.dts"    "$DTBOUT/base/sun.dtb"
compile_dts "$DT/qcom/sun-v2.dts" "$DTBOUT/base/sun-v2.dtb"

echo "==> [2/5] Compiling SoC-level techpack overlays"
SOC_COMMON_OVERLAYS=(
  "$MODS/qcom/opensource/audio-devicetree/sun-audio.dts:sun-audio.dtbo"
  "$MODS/qcom/opensource/camera-devicetree/sun-camera.dts:sun-camera.dtbo"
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
BOARD_COMMON_OVERLAYS=(
  "$DT/oplus/hummer-24811-sun-overlay.dts:hummer-24811-sun-overlay.dtbo"
  "$MODS/qcom/opensource/display-devicetree/oplus/hummer-24811-display-sun-overlay.dts:hummer-24811-display-sun-overlay.dtbo"
  "$MODS/qcom/opensource/audio-devicetree/oplus/hummer-24811-audio-sun-overlay.dts:hummer-24811-audio-sun-overlay.dtbo"
  "$MODS/qcom/opensource/bt-devicetree/sun-peach-bt-v8.dts:sun-peach-bt-v8.dtbo"
  "$MODS/qcom/opensource/wlan/wlan-devicetree/oplus/hummer_sun-peach-cnss-v8-overlay.dts:hummer_sun-peach-cnss-v8-overlay.dtbo"
  "$MODS/qcom/opensource/mm-devicetree/sun-mm-mtp-v8-overlay.dts:sun-mm-mtp-v8-overlay.dtbo"
  "$MODS/qcom/opensource/eSE-devicetree/sun-ese-mtp.dts:sun-ese-mtp.dtbo"
  "$MODS/qcom/opensource/eSE-devicetree/sun-v2-ese-mtp.dts:sun-v2-ese-mtp.dtbo"
)
BOARD_CAM_T0="$MODS/qcom/opensource/camera-devicetree/oplus/hummer-camera-overlay-T0.dts:hummer-camera-overlay-T0.dtbo"
BOARD_CAM_EVB="$MODS/qcom/opensource/camera-devicetree/oplus/hummer-camera-overlay-evb.dts:hummer-camera-overlay-evb.dtbo"

for item in "${BOARD_COMMON_OVERLAYS[@]}" "$BOARD_CAM_T0" "$BOARD_CAM_EVB"; do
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
for item in "${BOARD_COMMON_OVERLAYS[@]:1}"; do
  BOARD_TAIL+=("$DTBOUT/board/${item##*:}")
done

if [[ -n "$FDTOVERLAYMERGE" && -x "$FDTOVERLAYMERGE" ]]; then
  "$FDTOVERLAYMERGE" \
    -i "$DTBOUT/board/hummer-24811-sun-overlay.dtbo" \
    -o "$DTBOUT/merged/hummer-24811-T0.dtbo" \
    "$DTBOUT/board/hummer-camera-overlay-T0.dtbo" "${BOARD_TAIL[@]}"

  "$FDTOVERLAYMERGE" \
    -i "$DTBOUT/board/hummer-24811-sun-overlay.dtbo" \
    -o "$DTBOUT/merged/hummer-24811-evb.dtbo" \
    "$DTBOUT/board/hummer-camera-overlay-evb.dtbo" "${BOARD_TAIL[@]}"

  # Verify merged single DTBO applies cleanly onto both sun and sun-v2 SoC DTBs
  "$FDTOVERLAY" -i "$DTBOUT/merged/sun-soc.dtb"    -o "$DTBOUT/merged/sun-hummer-24811.dtb"    "$DTBOUT/merged/hummer-24811-T0.dtbo"
  "$FDTOVERLAY" -i "$DTBOUT/merged/sun-v2-soc.dtb" -o "$DTBOUT/merged/sun-v2-hummer-24811.dtb" "$DTBOUT/merged/hummer-24811-T0.dtbo"
else
  "$FDTOVERLAY" -i "$DTBOUT/merged/sun-soc.dtb"    -o "$DTBOUT/merged/sun-hummer-24811.dtb"    "$DTBOUT/board/hummer-24811-sun-overlay.dtbo" "$DTBOUT/board/hummer-camera-overlay-T0.dtbo" "${BOARD_TAIL[@]}"
  "$FDTOVERLAY" -i "$DTBOUT/merged/sun-v2-soc.dtb" -o "$DTBOUT/merged/sun-v2-hummer-24811.dtb" "$DTBOUT/board/hummer-24811-sun-overlay.dtbo" "$DTBOUT/board/hummer-camera-overlay-T0.dtbo" "${BOARD_TAIL[@]}"
fi

echo "==> [5/5] Packing Android dtbo.img (page_size=4096)"
if [[ -n "$MKDTBOIMG" && -x "$MKDTBOIMG" && -f "$DTBOUT/merged/hummer-24811-T0.dtbo" ]]; then
  "$MKDTBOIMG" create "$DTBOUT/merged/dtbo.img" --page_size=4096 \
    "$DTBOUT/merged/hummer-24811-T0.dtbo" \
    "$DTBOUT/merged/hummer-24811-evb.dtbo"
fi

ls -lh "$DTBOUT/merged/"
