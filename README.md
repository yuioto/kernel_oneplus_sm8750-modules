# kernel_oneplus_sm8750-modules

On `yukire-aosp-7.3`, start with the [ACK 7.3 workspace](https://github.com/yuioto/kernel_oneplus_sm8750-manifest/tree/yukire-aosp-7.3).
Use the [RAM diagnostic](build/ramtest/hummer/README.md) for signed USB
module batches and the [offline image checks](build/ramtest/README.md)
for GSI or Android images. Keep the 7.3 kernel and modules together.
Stock 6.6 recovery requires its original kernel and module set.

Clean-room Qualcomm CLO out-of-tree kernel modules and techpack devicetrees for **OnePlus SM8750 (PKR110 / `hummer` / Qualcomm `sun` / `pakala`)**.

## Upstream Baseline
All subtrees are imported directly from official CodeLinaro (`https://git.codelinaro.org/clo/la`) with full upstream Git commit history preserved:

- Vendor manifest: `LA.VENDOR.15.4.0.r1-22500-pakala.QSSI16.0`
- Kernel Platform: `KERNEL.PLATFORM.4.0.r1-18900-kernel.0` (`AU_LINUX_KERNEL.PLATFORM.4.0.R1.00.00.00.061.189`)
- Audio: `AU_TECHPACK_AUDIO_HANDSET.LA.10.0.R1.00.00.00.000.086`
- BT/FM: `AU_TECHPACK_BTFM.LA.1.0.R1.00.00.00.000.091`
- Camera: `AU_TECHPACK_CAMERA.LA.5.0.R1.00.00.00.000.101`
- CV (EVA): `AU_TECHPACK_CV.LA.2.1.R1.00.00.00.000.049`
- Display & MM: `AU_TECHPACK_DISPLAY.LA.5.0.R1.00.00.00.000.089`
- Graphics (KGSL): `AU_TECHPACK_GRAPHICS.LA.15.0.R1.00.00.00.000.086`
- Video & MMRM: `AU_TECHPACK_VIDEO.LA.5.0.R1.00.00.00.000.077`
- WLAN: `AU_TECHPACK_WLAN.LA.1.0.R1.00.00.00.000.103`

## Branches
- `android15-6.6-clo`: Pure Qualcomm CLO upstream baseline (no OEM/distribution modifications).
- `yukire-aosp`: Distribution branch for PKR110 (`hummer`) AOSP / custom ROM bringup.
- `yukire-aosp-7.3`: ACK 7.3 kernel modules, device support and host tools for PKR110.

## Companion Repositories
- ACK 7.3 core kernel: `https://android.googlesource.com/kernel/common/+/refs/heads/android18-7.3`
- SoC devicetrees: `https://github.com/yuioto/kernel_oneplus_sm8750-devicetrees`
