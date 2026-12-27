# One-shot PKR110 RAM kernel check

This diagnostic is for the connected Hummer with the verified COS16 500
bootloader on its successful B slot, running the 6.6.118-4k daily kernel.
It reboots the phone. Keep the cable connected and save open work first.
A kernel fault can require a manual restart. Successful transfer alone
says nothing about whether the test kernel started.

## Build and verify offline

Start in the ACK workspace. Use a new output directory and a complete,
matching module distribution. The build needs the ACK host tools, a
static Android NDK, QEMU for arm64 and the Android mkbootimg.py script.
Use the same NDK again when validating the result.

```sh
umask 022
export ANDROID_NDK_HOME=/opt/android-ndk
export OPLUS_HOST_REF="$PWD/../oneplusoss_sm8750"
export DIST="$PWD/out/dist"
tools=build/ramtest/hummer
probe=out/ram-hummer
"$tools/build.sh" "$probe"
python3 -B "$tools/probe.py" --dist "$DIST" "$probe"
```

The object tree is a private copy. The 4 KiB ACK and its exported symbol
versions must match the release. PID 1 and a closed module set go into the
kernel's forced initramfs. QEMU checks an external marker, both with the
ordinary kernel and with the test kernel, then repeats with no external
archive. The boot image contains no Android ramdisk, uploader, interactive
shell, firmware, UFS host driver or path to Android init.

The offline check validates the sources, modules, VM evidence, kernel
configuration, cpio contents and v4 envelope. Use only local trusted build
outputs. This detects stale files and mixed builds. It cannot authenticate
an arbitrary directory received from someone else.

Keep the Sun camera and display clock providers in the early list. The
USB parent has interconnect suppliers whose BCM voters depend on the
camera RSC and display CRM. The relevant dependencies include device
tree references and a CRM name lookup outside the module symbol graph.
The 74-module list includes both providers. Use the default device-link
policy and probe timeout. An unbound device can have a dormant supplier
even when waiting_for_supplier is zero. The probe logs those links and
looks for address 0x0e under a8c000.i2c regardless of adapter number.
It distinguishes missing WCD nodes from unbound and bound clients.
The module summary is repeated after the last device report so the
host can still identify the build in the final 90 diagnostic lines.

## Optional restart log

Add `--console` before the new output directory in the build command to
test the daily kernel's RAM console layout. This variant requires the
measured daily memory reservation at preflight. It replaces the dynamic
ramoops module in this private archive only. The first 256 KiB are used
for the console. It leaves the 2 MiB pmsg area alone.

The module claims all 64 normal pages through the page allocator before
passing them to ramoops. A failed allocation or an incompatible board
prevents registration. Do not set a fixed physical pointer on the kernel
command line. The address reserved by the running daily system can be
ordinary memory in another kernel. The console may be corrupted or lost
at reboot. The host requires the build ID in the module summary before
printing diagnostic and selected USB driver lines. The ID covers the
command line as well as the input module release, init source and list.

Keep the default restart mode. On this board a previous diagnostic with
a warm restart request did not return to Android automatically. Do not
retry a stalled boot unattended.

## Connected checks

```sh
python3 -B "$tools/probe.py" --dist "$DIST" --preflight "$probe"
```

Read-only checks require USB ADB and the owner's existing su permission.
The script checks the physical port, board, bootloader digest, slot state,
OTA state, battery and temperature. It rejects other models and layouts.

To perform **one temporary boot**, replace `--preflight` with `--boot`.
Only hardware Fastboot on the same port, with the same device identity,
verified unlocked state and a successful B slot, can receive the image.
No partitions are flashed. The phone uses its installed bootloader and
device tree. Normal shutdown and startup can update operating system logs.

A pass requires a matching Linux USB gadget product label, module counts,
a 4 KiB page and no detected storage during the probe. The test then checks
the original kernel, slot and bootloader again. A missing label fails the
check even if Android returns. The CE flag can remain false until the
owner unlocks Android. It is not a data integrity check.

These tests do not start an Android userspace against the device. Use
[the VM runner](../README.md) for Android images.
