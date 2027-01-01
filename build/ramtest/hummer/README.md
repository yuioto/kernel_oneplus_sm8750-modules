# One-shot PKR110 RAM kernel check

This diagnostic is for the connected Hummer with a verified bootloader
on its successful B slot, running the 6.6.118-4k daily kernel.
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
archive. The boot image contains no Android ramdisk, interactive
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

## Signed USB module tests

Use this mode when iterating on a supported module. Keep the original
release in DIST, with its matching kernel output and full OOT symbol
tables. The host needs Python cryptography, Mbed TLS 3.6 sources, the
same Android NDK as the initial build and access to Linux CDC ACM.
The device receives 74 bootstrap modules in the archive, an RSA public
key and a table of approved hardware, dependency and GKI constraints.

### First build

Create a dedicated local diagnostic key outside source control. Keep
the key directory private. Never use an Android, device or GKI signing
key here. Only the public key is needed for image construction, receipt
and verification.

```sh
umask 022
export MBEDTLS_ROOT="$PWD/../yaap/external/mbedtls"
keys="$PWD/out/ram-signing"
export HUMMER_VERIFY_KEY="$keys/hummer.pub"
probe="$PWD/out/ram-hummer-signed"
python3 -B "$tools/ram_sign.py" keygen "$keys"
"$tools/build.sh" --stream "$probe"
```

Use existing keys on subsequent builds. Key creation refuses an existing
directory. Rebuild the diagnostic if changing its key, baseline kernel,
release manifest, hardware scope, boot modules, receiver or ABI.

### Module iteration

Run the commands from the same ACK workspace with the variables above.
The checkout must still match the configured kernel release, header,
uncompressed Image and embedded configuration. After an ACK update,
build a matching kernel and modules with `build/build.sh --all` before
creating a new diagnostic.
The scratch directory is specific to a module and baseline. Kbuild can
reuse its objects between edits. The builder uses flock to prevent two
writers and only publishes a new .ko after a successful build and strip.
Use a new packet filename for each test. Stop on any command failure.

```sh
set -e
umask 022
scratch="$PWD/out/ram-work/btpower"
bash build/build_modules.sh --ram-ko btpower.ko "$scratch"
packet="$scratch/revision-1.ram"
python3 -B "$tools/ram_sign.py" sign --dist "$DIST" --image "$probe" \
    --key "$keys/hummer.pem" --only btpower --replace "$scratch/btpower.ko" \
    --output "$packet"
python3 -B "$tools/probe.py" --dist "$DIST" --packet "$packet" "$probe"
```

This last command verifies the image and packet offline. For a connected
check, keep `--packet "$packet"` and add `--preflight` or, when ready for a
single reboot, `--boot`. A source edit only requires the module iteration
steps. It does not call the Android build or modify the original dist.

To review the entire approved set, run the following offline command.
It requires only the public key in the diagnostic directory. Use the
`file` column for `--ram-ko` and the `name` column for `--only`.
Rows marked `pinned` must come from the unmodified release.

```sh
umask 022
python3 -B "$tools/ram_sign.py" list --dist "$DIST" --image "$probe"
```

Use `--only NAME [NAME ...]` for a custom selection. The tool automatically
includes dependencies in the release order. Alternatively, use `--group`
with `providers`, `wireless`, `software` or `all`. The latter selects the
entire approved USB set. Group choices can share dependencies. Multiple
`--replace` options are allowed. Omitting them tests the unchanged release.
Review each source change before signing it. A signature confirms the
signer approved the code. It cannot constrain a driver's actions once
running in the kernel.

The Hummer wireless group includes gpio-shared-proxy ahead of btpower
and cnss2. Both reference TLMM 16/18 and PM8550VE GPIO 3. The proxy
does not appear in their ELF dependencies. Omitting it left Bluetooth
power deferred on this phone even though every module reported live.

The host checks all symbol CRCs against the complete release and rejects
changes to module identity, hardware aliases, dependencies, exports or
protected GKI objects. Per-module detached RSA-PSS/SHA-256 signatures
cover the original .ko bytes, preserving any Linux module signature. A
separate signature binds the manifest, order, sizes and digests to this
image context. The signatures allow replay on that same diagnostic.

The USB receiver accepts numeric catalog indexes only. It checks the
manifest and device prerequisites, limits modules to 24 MiB each and the
batch to 48 MiB, verifies signatures and ARM64 ELF identity, vermagic and
module_layout CRC, and seals each memfd. All files must pass before the
explicit load request. Normal finit_module checks remain enabled. A fault
during loading can leave a partially completed batch until restart. There
is no shell, firmware handoff, filesystem-ready notification or storage
mount. The ordinary automatic restart remains active even on disconnect.

The USB port, serial, boot result and ACM device numbers must agree.
Keep modem managers and serial terminals off this port. The host checks
each module's result and live state separately from device binding. On
Peach the receiver checks for the cold boot calibration property and
rejects a WLAN node with nvmem-cells. Tests cover selected UART, Bluetooth
power, PCIe, CNSS, WLAN control, project and IPCLite entries. They do not
establish Bluetooth audio, firmware startup or radio connectivity.

USB streaming and restart logging are mutually exclusive. Keep hardware
storage, security processors, NFC, key services, firmware updates and any
second Android userspace outside this diagnostic.

### Replay two signed revisions in QEMU

This offline test uses the same host transport, receiver, catalog, public
key and startup modules as the signed diagnostic. Its temporary guest
runs a separate PID 1 on QEMU virt with dummy_hcd, CDC ACM and a private
socket pair. It boots the matching normal ACK Image and one test
initramfs for all five runs. It never opens a host USB port or starts
the phone. Keep the original diagnostic for physical testing.

Use two signed batches from the same build, each with the same set of
at least two providers. Change at least one module between builds.
For example, sign both revisions with
`--only buildvariant panel_event_notifier` and use `--replace` for the
rebuilt panel notifier each time. Project and IPC providers need real
hardware and are excluded here. Set `first` and `second` to the two
packet paths. Run from the configured ACK workspace with the NDK,
Mbed TLS and public key variables from the first build.

```sh
set -e
umask 022
source build/common.sh
python3 -B "$tools/check_stream.py" --ksrc "$KSRC" --kout "$KOUT" \
    --dist "$DIST" --image "$probe" --logs "$PWD/out/usb-logs-1" \
    "$first" "$second"
```

Use a fresh log directory. The test compiles the upstream USB simulator
and signs that temporary helper with the local ACK build key. It does
not need the USB signing key. Both valid revisions must load. An
unsigned manifest, an unsigned last module and a modified last module
must all leave the entire streamed batch unloaded. Each guest must
restart. These checks cover transfer and registration only.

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

The default expects the previously tested 16.0.10.500 bootloader. For the
PKR110 running the matching ColorOS 17.0.0.101 build with confirmed hardware
Fastboot access, add `--abl 17.0.0.101` to both connected commands. This
selects the expected SHA-256 of the entire installed B partition, including
padding. The tool reads it again after returning to ColorOS. It never
installs a bootloader. Confirm hardware Fastboot access on the particular
phone before using this diagnostic.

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
