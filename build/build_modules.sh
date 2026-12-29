#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
# Build all 32 out-of-tree Kbuild stages for SM8750 (sun / hummer-24811)
# against unmodified Strict GKI android18-7.3.
set -euo pipefail
umask 022

source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/common.sh"
hummer_require_kernel

mapfile -t OOT_STAGES < "$BUILD_DIR/modules.stages"
ram_stage=
if (( $# )); then
  source "$BUILD_DIR/ramtest/hummer/rebuild.sh"
else
  mkdir -p "$CCACHE_DIR" "$MOUT/oplus-charger/generated"
fi

run_kbuild() {
  local idx="$1"
  local label="$2"
  local src="$3"
  local out="$4"
  local extra_syms="$5"
  local target=modules
  shift 5
  if [[ "$out" != "$MOUT/${OOT_STAGES[idx-1]}" ]]; then
    echo "ERROR: stage $idx does not match modules.stages: $out" >&2
    return 1
  fi
  if [[ -n "$ram_stage" ]]; then
    [[ "$out" == "$MOUT/$ram_stage" ]] || return 0
    out="$ram_out/objects"
    target="$ram_target"
    extra_syms="${extra_syms:+$extra_syms }$ram_out/siblings.symvers"
  fi
  mkdir -p "$out"
  echo "==> [$idx/${#OOT_STAGES[@]}] Building $label"
  local args=(
    -j"$JOBS" -C "$KSRC" O="$KOUT"
    M="$src" MO="$out"
    ARCH=arm64 LLVM=1 LLVM_IAS=1
    BINDGEN="${BINDGEN:-$(command -v bindgen)}"
    CC="$CC_CMD"
  )
  if [[ -n "$extra_syms" ]]; then
    args+=(KBUILD_EXTRA_SYMBOLS="$extra_syms")
  fi
  make "${args[@]}" "$@" "$target"
  if [[ -n "$ram_stage" ]]; then
    local stripped
    stripped="$(mktemp "$out/.stripped.XXXXXXXX")"
    "$LLVM_STRIP" --strip-debug "$out/$target" -o "$stripped"
    test -s "$stripped"
    chmod 0644 "$stripped"
    mv -T "$stripped" "$ram_out/${target##*/}"
    sha256sum "$ram_out/${target##*/}"
    exit 0
  fi
}

run_kbuild 1 "qcom-gki-compat" \
  "$MODS/qcom-gki-compat" "$MOUT/qcom-gki-compat" "" \
  KCFLAGS="$KCFLAGS_OOT"

run_kbuild 2 "qcom-soc" \
  "$MODS/qcom-soc" "$MOUT/qcom-soc" \
  "$MOUT/qcom-gki-compat/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT"

run_kbuild 3 "oplus base, touchpanel, alert slider, IR, shell_temp, haptic_fb, sensor" \
  "$MODS/oplus" "$MOUT/oplus" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT"

run_kbuild 4 "drm_display_helper (from unmodified ack-7.3)" \
  "$KSRC/drivers/gpu/drm/display" "$MOUT/drm-display-helper" "" \
  CONFIG_DRM_DISPLAY_HELPER=m

run_kbuild 5 "securemsm-kernel" \
  "$MODS/qcom/opensource/securemsm-kernel" "$MOUT/securemsm-kernel" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT" \
  CONFIG_ARCH_SUN=y CONFIG_QCOM_SI_CORE=y CONFIG_DISABLE_TEST_MODULES=y

run_kbuild 6 "dsp-kernel" \
  "$MODS/qcom/opensource/dsp-kernel" "$MOUT/dsp-kernel" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers $MOUT/securemsm-kernel/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT" CONFIG_ARCH_SUN=y

run_kbuild 7 "spu-kernel" \
  "$MODS/qcom/opensource/spu-kernel" "$MOUT/spu-kernel" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers $MOUT/securemsm-kernel/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT" CONFIG_ARCH_SUN=y CONFIG_QCOM_SPSS=m

run_kbuild 8 "mm-drivers/hw_fence" \
  "$MODS/qcom/opensource/mm-drivers/hw_fence" "$MOUT/mm-hw-fence" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT" CONFIG_ARCH_SUN=y

run_kbuild 9 "mm-drivers/sync_fence" \
  "$MODS/qcom/opensource/mm-drivers/sync_fence" "$MOUT/mm-sync-fence" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT"

run_kbuild 10 "mm-drivers/msm_ext_display" \
  "$MODS/qcom/opensource/mm-drivers/msm_ext_display" "$MOUT/mm-ext-display" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT"

run_kbuild 11 "mmrm-driver" \
  "$MODS/qcom/opensource/mmrm-driver" "$MOUT/mmrm-driver" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT"

run_kbuild 12 "synx-kernel" \
  "$MODS/qcom/opensource/synx-kernel" "$MOUT/synx-kernel" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers $MOUT/mm-hw-fence/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT" CONFIG_ARCH_SUN=y

run_kbuild 13 "graphics-kernel (msm_kgsl)" \
  "$MODS/qcom/opensource/graphics-kernel" "$MOUT/graphics-kernel" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers $MOUT/mm-hw-fence/Module.symvers $MOUT/synx-kernel/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT" CONFIG_ARCH_SUN=y CONFIG_QCOM_KGSL=m

run_kbuild 14 "display-drivers (msm_drm)" \
  "$MODS/qcom/opensource/display-drivers" "$MOUT/display-drivers" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers $MOUT/oplus/Module.symvers $MOUT/drm-display-helper/Module.symvers $MOUT/securemsm-kernel/Module.symvers $MOUT/mm-hw-fence/Module.symvers $MOUT/mm-sync-fence/Module.symvers $MOUT/mm-ext-display/Module.symvers $MOUT/mmrm-driver/Module.symvers $MOUT/synx-kernel/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT" CONFIG_ARCH_SUN=y

CHG="$MODS/oplus/kernel/charger/v2"
if [[ -z "$ram_stage" ]]; then
  python3 "$CHG/scripts/ic_cfg_parse.py" -hd "$MOUT/oplus-charger/generated/oplus_chg_ic_cfg.h" "$CHG/config/oplus_chg_ic.json"
  python3 "$CHG/scripts/ic_cfg_parse.py" -s  "$MOUT/oplus-charger/generated/oplus_chg_ic_cfg_str.h" "$CHG/config/oplus_chg_ic.json"
  python3 "$CHG/scripts/ic_cfg_parse.py" -df "$MOUT/oplus-charger/generated/oplus_chg_ic_auto_debug.h" "$CHG/config/oplus_chg_ic.json"
fi
run_kbuild 15 "oplus-charger (hummer-24811)" \
  "$CHG" "$MOUT/oplus-charger" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers $MOUT/oplus/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT"

run_kbuild 16 "datarmnet-ext/mem" \
  "$MODS/qcom/opensource/datarmnet-ext/mem" "$MOUT/datarmnet-ext-mem" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT" CONFIG_ARCH_SUN=y

run_kbuild 17 "qcom-usb-gsi (usb_f_gsi)" \
  "$MODS/qcom-usb-gsi" "$MOUT/qcom-usb-gsi" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT"

run_kbuild 18 "dataipa" \
  "$MODS/qcom/opensource/dataipa" "$MOUT/dataipa" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers $MOUT/datarmnet-ext-mem/Module.symvers $MOUT/qcom-usb-gsi/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT" CONFIG_ARCH_SUN=y

run_kbuild 19 "datarmnet" \
  "$MODS/qcom/opensource/datarmnet/core" "$MOUT/datarmnet" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers $MOUT/datarmnet-ext-mem/Module.symvers $MOUT/dataipa/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT" CONFIG_ARCH_SUN=y

run_kbuild 20 "datarmnet-ext" \
  "$MODS/qcom/opensource/datarmnet-ext" "$MOUT/datarmnet-ext" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers $MOUT/datarmnet-ext-mem/Module.symvers $MOUT/dataipa/Module.symvers $MOUT/datarmnet/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT" CONFIG_ARCH_SUN=y

run_kbuild 21 "smem-mailbox" \
  "$MODS/qcom/opensource/data-kernel/drivers/smem-mailbox" "$MOUT/smem-mailbox" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT"

run_kbuild 22 "wlan-platform (CNSS2)" \
  "$MODS/qcom/opensource/wlan/platform" "$MOUT/wlan-platform" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers $MOUT/securemsm-kernel/Module.symvers $MOUT/smem-mailbox/Module.symvers $MOUT/oplus/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT" \
  WLAN_PLATFORM_ROOT="$MODS/qcom/opensource/wlan/platform" \
  CONFIG_CNSS2=m CONFIG_CNSS_OUT_OF_TREE=y CONFIG_CNSS2_QMI=y CONFIG_CNSS_QMI_SVC=m \
  CONFIG_BUS_AUTO_SUSPEND=y CONFIG_CNSS2_SSR_DRIVER_DUMP=y \
  CONFIG_CNSS_HW_SECURE_DISABLE=y CONFIG_CNSS_HW_SECURE_SMEM=y \
  CONFIG_CNSS2_SMMU_DB_SUPPORT=y CONFIG_CNSS_PLAT_IPC_QMI_SVC=m \
  CONFIG_WCNSS_MEM_PRE_ALLOC=m CONFIG_CNSS2_FMD_FEATURE_ENABLE=y \
  CONFIG_CNSS_GENL=m CONFIG_CNSS_UTILS=m CONFIG_FEATURE_SMEM_MAILBOX=y \
  CONFIG_CNSS2_HUMMER_RFID_BDF=y CONFIG_PCI_MSM=m

run_kbuild 23 "qcacld-3.0 (qca_cld3_peach_v2)" \
  "$MODS/qcom/opensource/wlan/qcacld-3.0" "$MOUT/qcacld-3.0-peach-v2" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers $MOUT/dataipa/Module.symvers $MOUT/wlan-platform/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT" \
  WLAN_ROOT="$MODS/qcom/opensource/wlan/qcacld-3.0" \
  MODNAME=qca_cld3_peach_v2 \
  CHIP_NAME=peach_v2 \
  WLAN_PROFILE=sun_gki_peach-v2 \
  WLAN_CTRL_NAME=wlan \
  WLAN_CFG_OVERRIDE="CONFIG_QCA_CLD_WLAN=m"

run_kbuild 24 "audio-kernel + Oplus sia91xx (sipa) + hdmi_dlkm" \
  "$MODS/qcom/opensource/audio-kernel" "$MOUT/audio-kernel" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers $MOUT/oplus/Module.symvers $MOUT/mm-ext-display/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT" CONFIG_ARCH_SUN=y

run_kbuild 25 "bt-kernel (btpower, btfmcodec, btfm_i2s, bt_fm_swr)" \
  "$MODS/qcom/opensource/bt-kernel" "$MOUT/bt-kernel" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers $MOUT/wlan-platform/Module.symvers $MOUT/audio-kernel/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT" \
  BT_ROOT="$MODS/qcom/opensource/bt-kernel" \
  CONFIG_MSM_BT_POWER=m CONFIG_BTFM_CODEC=m CONFIG_BTFM_I2S=m CONFIG_BTFM_SWR=m CONFIG_FMD_ENABLE=y

run_kbuild 26 "nxp-nfc (nxp-nci / qcom,sn-nci)" \
  "$MODS/nxp/opensource/driver" "$MOUT/nxp-nfc" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers $MOUT/securemsm-kernel/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT" CONFIG_ARCH_SUN=y

run_kbuild 27 "qcom-fingerprint (qbt_handler)" \
  "$MODS/qcom/opensource/fingerprint" "$MOUT/qcom-fingerprint" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT"

run_kbuild 28 "oplus-uff-fp (oplus_bsp_uff_fp_driver)" \
  "$MODS/oplus/secure/biometrics/fingerprints/bsp/uff/driver" "$MOUT/oplus-uff-fp" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers $MOUT/oplus/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT"

run_kbuild 29 "video-driver (msm_video)" \
  "$MODS/qcom/opensource/video-driver" "$MOUT/video-driver" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers $MOUT/mm-hw-fence/Module.symvers $MOUT/mmrm-driver/Module.symvers $MOUT/synx-kernel/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT" CONFIG_ARCH_SUN=y

run_kbuild 30 "eva-kernel (msm-eva)" \
  "$MODS/qcom/opensource/eva-kernel" "$MOUT/eva-kernel" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers $MOUT/dsp-kernel/Module.symvers $MOUT/mmrm-driver/Module.symvers $MOUT/synx-kernel/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT" CONFIG_ARCH_SUN=y

run_kbuild 31 "camera-kernel (camera)" \
  "$MODS/qcom/opensource/camera-kernel" "$MOUT/camera-kernel" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers $MOUT/oplus/Module.symvers $MOUT/securemsm-kernel/Module.symvers $MOUT/mmrm-driver/Module.symvers $MOUT/synx-kernel/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT" CONFIG_ARCH_SUN=y

run_kbuild 32 "oplus-camera (camera_extension)" \
  "$MODS/oplus/kernel/camera" "$MOUT/oplus-camera" \
  "$MOUT/qcom-gki-compat/Module.symvers $MOUT/qcom-soc/Module.symvers $MOUT/oplus/Module.symvers $MOUT/camera-kernel/Module.symvers" \
  KCFLAGS="$KCFLAGS_OOT"

[[ -z "$ram_stage" ]] || { echo "unknown module stage: $ram_stage" >&2; exit 2; }
count=0
for stage in "${OOT_STAGES[@]}"; do
  [[ -s "$MOUT/$stage/modules.order" ]] || { echo "Missing $stage/modules.order" >&2; exit 1; }
  count=$((count + $(wc -l < "$MOUT/$stage/modules.order")))
done
echo "==> Built OOT modules: $count"
