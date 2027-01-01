# Android userspace checks on QEMU virt

## Optional GSI frontend

Install the ARM64 inspector and command-line wrapper from the kernel
workspace root. This requires the Android NDK and `qemu-aarch64`. The
installer runs offline tests and refuses to replace an existing directory.
Pass a fresh directory name to install a second copy under `out/`.

```sh
umask 022
export ANDROID_NDK_HOME=/opt/android-ndk
bash build/ramtest/gsi/install.sh
python3 -B out/gsi-tools/boot_gsi_ram.py --prep-only /path/to/system.img
python3 -B out/gsi-tools/boot_gsi_ram.py --vm --art /path/to/system.img
```

For a raw Android 17 GSI with matching Hummer vendor and ODM images, use
[the init check](#gsi-init) with the unpacked Hummer target-files directory.

```sh
umask 022
python3 -B out/gsi-tools/boot_gsi_ram.py --vm-init /path/to/target-files \
    --log gsi-init.log /path/to/gsi.img
```

All three image modes run locally. For a [signed RAM diagnostic](hummer/README.md),
set `DIST` to the matching distribution, `probe` to the diagnostic directory
and `packet` to the signed USB batch. This command verifies the pair offline.

```sh
umask 022
python3 -B out/gsi-tools/boot_gsi_ram.py --kernel-only --verify-only \
    --dist "$DIST" --probe-dir "$probe" --packet "$packet"
```

New installations verify the kernel on the host by default. Use
`--verify-only` explicitly with older installations, which may otherwise
reboot the phone. With `--kernel-only`, `--preflight` queries a connected
phone and only `--boot` requests a temporary boot. This mode rejects Android
system images.
For a PKR110 with the verified ColorOS 17.0.0.101 bootloader and confirmed
hardware Fastboot access, include `--abl 17.0.0.101` in both connected
commands. The default still verifies 16.0.10.500. See the
[connected checks](hummer/README.md#connected-checks) before rebooting.

## Direct VM checks

Run from the kernel workspace with a local raw arm64 system image and
`qemu-system-aarch64` on PATH. The default ACK path checks `out/dist` first
and uses the matching kernel build in `out/ack-7.3`. Use `--dist` and
`--kout` together to select an alternative ACK build. Use
`--upstream-out DIR` for an independent upstream build with built-in
virtio, Binder, zram and cgroup support.

```sh
umask 022
export ANDROID_NDK_HOME=/opt/android-ndk
python3 -B build/ramtest/check_image.py /path/to/system.img
```

The runner boots a fresh 1 GiB QEMU guest per image using TCG and two
virtual CPUs. By default it presents one read-only virtio disk and no network,
USB devices or host directory shares. Guest init checks 4 KiB pages,
three Binder IPC paths, the Android cgroup layout and a compressed zram
round trip. It verifies the read-only system mount, resolves init's
libraries and starts a non-interactive shell as UID 65534.

## Optional Hummer eUSB2 test

Use a matching ACK output, module distribution and merged DT directory.
Install the Python libfdt bindings and use the same Clang and pahole as
the kernel. Run from the kernel workspace.

```sh
umask 022
export ANDROID_NDK_HOME=/opt/android-ndk
python3 -B build/ramtest/check_eusb2.py --kout out/ack-7.3 --dist out/dist --dtbs out/dtbs/merged
```

The runner checks the image, kernel release, symbol versions, SoC DTBs,
board overlays and both DT containers. It reads the host and device tuning
pairs and all three voltage levels from each of the four applied Hummer
trees. Check the reference clock against the Sun RPMh provider. Output 27
uses the 76.8 MHz board oscillator divided by two. Review the expected
PMIC writes and rates if the board or clock driver changes.

Two QEMU boots cover the 38.4 MHz board rate and the alternate 19.2 MHz
setting. Each checks the FSEL bits in both USB roles against the requested
rate. Check prepare and enable failures during initialization and
resume. During bus suspend the gate stays enabled while the source
is released. Both roles also retry after
three unsupported rates on cold and repeated initialization. These tests
exercise the Linux clock framework with simulated hardware. The provider uses
a reserved 8 KiB RAM window, five virtual regulators, a reset controller
and a PMIC register map. No disks, networking or physical devices are
attached. The guest has no SCM device node.

Each boot runs three cycles. Each cycle loads the drivers, tests host and device
mode, repeated init, suspend, disconnect, failed writes, status reads,
debug field selection, reset and regulator recovery with shared consumers,
then unloads in reverse order. Success requires both console traces, the
expected release, synchronous hardware KASAN and a complete shutdown.
The current unsigned vendor build prints one expected module notice.
A kernel diagnostic, mismatched tools or missing step fails the run.

The provider is disposable. Keep it out of dist, Android images and
physical USB test payloads. These checks exercise driver callbacks and
kernel accounting. Electrical timing, signal integrity and phone suspend
still require separate hardware tests.

## Optional shared-policy CPUFreq test

From the kernel workspace, use a matching ACK build directory and distribution.
The check verifies both inputs and loads the distributed `msm_performance.ko`
on an eight-CPU QEMU virt machine with synchronous hardware KASAN.

```sh
umask 022
export ANDROID_NDK_HOME=/opt/android-ndk
python3 -B build/ramtest/check_cpufreq.py --kout out/ack-7.3 --dist out/dist
```

The guest exercises two independent shared policies, concurrent per-CPU
minimum and maximum requests, user limits, hotplug and policy replacement.
It requires `PKR110_CPUFREQ_PASS` and every intermediate result. The
disposable `virt_policy.ko` uses two frequency tables in memory and accepts
only the eight-CPU virtual machine. It stays out of the distribution and
USB diagnostics. The check does not measure SCMI latency, thermal response,
power draw or application performance.


## Optional Binder lifecycle test

~~~sh
umask 022
python3 -B build/ramtest/check_image.py --binder-lifecycle /path/to/system.img
~~~

The guest creates a private binderfs endpoint. Its first context manager
answers a synchronous request, receives another request and exits with
status 73 before replying. The client must receive BR_DEAD_REPLY within
eight seconds and verify the child's exit status. A second manager then
registers on the same node. A new client connection must complete a
different request before the node is removed. This test uses synthetic
peers only and can run independently of Composer and ART. It tests Binder
transport behavior without reproducing a vendor process failure.

## Optional ART test

Set ANDROID_BUILD_TOP to a built Android checkout to use its JDK and D8.

```sh
umask 022
export PATH="$ANDROID_BUILD_TOP/prebuilts/jdk/jdk21/linux-x86/bin:$ANDROID_BUILD_TOP/out/host/linux-x86/bin:$PATH"
python3 -B build/ramtest/check_image.py --art /path/to/system.img
```

This mode builds a small DEX file, mounts seven APEX payloads read-only
inside the guest and runs the image's dalvikvm64 in interpreter mode
without a boot image. It checks ICU, time zones, direct buffers, a Java
thread, and temporary file I/O on guest tmpfs. Like Android init it sets
overcommit mode 1 in the throwaway guest for ART's virtual reservations.
The host VM settings and input files stay unchanged.

## Optional Hummer Composer3 check

Use a trusted local Hummer target_files directory containing raw system,
vendor and odm images plus the matching VENDOR files.

~~~sh
umask 022
target=/path/to/target_files
python3 -B build/ramtest/check_image.py --composer-target "$target" "$target/IMAGES/system.img"
~~~

This option uses the guest's read-only APEX mounts without requiring Java,
D8 or the audio probe. The host checks the fixed Composer service path,
AIDL v3 declaration and ARM64 executable. The guest compares those three
files byte for byte with the mounted vendor image. Its unprivileged
linker64 runs with --list in the existing vendor test namespace. The host
checks the providers of six libraries, including Composer3, SDM and EGL.
The probe never launches the Composer service. This covers load-time
dependencies only. It cannot verify runtime plug-ins, Binder registration,
callback delivery or physical display initialization.

## Optional Hummer audio check

Use a local extracted target_files tree containing `IMAGES/vendor.img`,
`IMAGES/odm.img` and `VENDOR/etc/audio/vendor_audio_interfaces.xml`.
The block images must be raw EROFS or ext4. Use only trusted builds.

```sh
umask 022
target=/path/to/target_files
python3 -B build/ramtest/check_image.py --art --audio-target "$target" \
    "$target/IMAGES/system.img"
```

QEMU exposes two extra read-only virtio disks. Init matches each by
serial, checks the block read-only flag and mounts it read-only. A
separate linker configuration uses the AOSP vendor search order and the
system image's LLNDK list. The guest checks the audio service dependencies,
matches the XML bytes against the mounted vendor image, then loads every
listed library with immediate relocation. It checks the provider of each
registration function and loads the ODM recording plug-in. Five vendor
plug-ins also have to resolve the four MelProcessor methods used by
SoundDose from the matching vendor audio utility library. Library
constructors run as UID 65534 inside the guest. The test never calls the
registration functions. The service manager and physical audio devices
are absent. This is a targeted linker check, separate from a complete
Android linkerconfig, SELinux and hardware functionality test.

## Optional Hummer battery check

Build the non-installed `hummer_health_vm_test` target in the same Android
tree as the target files. Use its stripped executable from the Soong
intermediates directory, with the vendor ARM64 variant.

```sh
umask 022
python3 -B build/ramtest/check_image.py --art --audio-target "$target" \
    --health-probe "$probe" "$target/IMAGES/system.img"
```

After checking audio, init resolves the vendor Health service libraries and
exposes a fresh guest Binder endpoint to the test. The probe runs as UID
65534 and supplies simulated power supply readings from temporary files on
guest tmpfs. It checks the real BatteryMonitor through a local AIDL v5 proxy.
This covers current, average, full capacity, estimated charging time and
capacity status. It does not check remote callback delivery or hardware.

## Android 17 init and Binder startup

Run the Hummer check with a target-files directory containing raw EROFS
images in `IMAGES/`. Use a new path for each console log. The default
kernel paths and optional `--kout` and `--dist` pair work as above.

```sh
umask 022
export ANDROID_NDK_HOME=/opt/android-ndk
python3 -B build/ramtest/check_init.py /path/to/target-files --log init.log
```

A QEMU-only first stage mounts system, system_ext, product, vendor and
odm from read-only virtio disks. It selects a small test rc in RAM and
runs the image's Android init through SELinux setup and second stage.
The test requires enforcing mode, the product project ID, both property
sockets, ueventd coldboot, APEX bootstrap and a Binder service manager
readiness event. Only ueventd, apexd-bootstrap and servicemanager are
started. The host stops this guest after the readiness action and coldboot.
An unexpected service, init parsing error or property denial fails the run.

Use the optional `--power` check with the matching extracted `VENDOR/`
tree to start one additional process. The QEMU vendor mount follows the
read-only EROFS entry in `fstab.qcom` so init can enter the Power HAL's
SELinux domain. The service definition must match the built-in test
definition. No vendor post-fs actions run. The guest must report the
expected PID, UID and domain during the service manager's VINTF lookup.
The host monitors three more seconds for startup failures. A restart or
an ignored AIDL transport fails the check. Use a separate Binder client
to test sessions and version reporting.

This skips the phone's first stage, normal boot scripts, userdata,
other hardware services and Android framework. It does not test storage setup,
device firmware, phone bootability or the full APEX set.

### Performance services

Use `--performance` on a complete Hummer target with the matching
`VENDOR/` tree. Keep the kernel build and its distribution together.

```sh
umask 022
export ANDROID_NDK_HOME=/opt/android-ndk
python3 -B build/ramtest/check_init.py /path/to/target-files \
    --performance --kout out/ack-7.3 --dist out/dist --log performance.log
```

Both this test and the standalone CPUFreq test compile the same
disposable policy driver. Select the Clang and pahole used for the
kernel. For an Android build, set `CLANG_BIN` to its compiler directory
and prepend that directory and `prebuilts/kernel-build-tools/linux-x86/bin`
from the Android checkout to `PATH`. Kbuild tool mismatches fail the test.

The eight-CPU VM loads the distributed `msm_performance.ko` and creates
two virtual policies. The log must contain exactly one expected vendor
module signature notice. Keep these tests separate from signed phone
diagnostics. Neither the probe nor its policy driver belongs in a phone
image or a USB module set.

The guest uses five read-only disks and an 8 MiB tmpfs for /data.
It starts Snapdragon Services, Power and perf2 after Binder is ready.
A fixed one-shot check runs as the Android shell user and queries all
three instances twice, three seconds apart. The host validates service
identities, lookup order, exit status and two more seconds of logs.
There is no interactive shell or network. Use separate runs for GSI,
memory setup and the single Power service. This tests registration and
availability. Hardware clocks, frame timing and energy need device data.


### GSI init

`--vm-init` runs the GSI's Android init with three read-only disks in
QEMU virt. The Android 17 system must use raw ext4 (mounted with `noload`)
or EROFS. It must link `/product` and `/system_ext` to directories of the
same names under `/system`. The other images are `IMAGES/vendor.img` and
`IMAGES/odm.img` from the Hummer target. The guest uses a RAM fstab for
these three disks. There are no dynamic partitions or user data.

The test reports the actual model, build type, tags and debuggable flag.
Some GSIs select the last three values before loading build.prop. A single
read-only conflict per such property is printed for the GSI. Other property
assignment failures fail the test. The check requires the Hummer board,
hardware and first API level. A missing product project ID is accepted for
the GSI only. If init recompiles the policy, the test prints the two known
forms of the early secilc linker warning about missing `ld.config.txt` and
still requires a successful policy load. The guest may parse the three
virtualization APEX service declarations but must not start them.

To include the same Power HAL check as above, use the direct VM command
and supply the matching extracted `VENDOR/` tree too.

```sh
umask 022
export ANDROID_NDK_HOME=/opt/android-ndk
python3 -B build/ramtest/check_init.py /path/to/target-files \
    --gsi /path/to/gsi.img --power --log gsi-power.log
```

The GSI check cannot be combined with `--memory`, `--art` or any phone
option. It ends before framework startup. A GSI can pass early init and
still lack a compatibility matrix for the Hummer HAL instances or the
7.3 kernel. Check the full VINTF combination separately with Android's
`checkvintf` before drawing any conclusions about system compatibility.

### Android memory boot

```sh
umask 022
export ANDROID_NDK_HOME=/opt/android-ndk
python3 -B build/ramtest/check_init.py /path/to/target-files \
    --log memory.log --memory "$ANDROID_HOST_OUT/bin"
```

Use this mode separately from `--power`. It needs the Android host build's
`fsck.erofs` and `mkfs.erofs` and temporary space for one unpacked partition.
It reads the two MGLRU actions from vendor.img and builds an extra read-only
EROFS disk from the uncompressed runtime, i18n, tzdata, virt and statsd
APEXes in system.img. The VM starts apexd in VM mode. Its /data is a
4 MiB tmpfs, with no external backing device.

After statsd starts, the guest sends a synthetic boot-completed event to
the selected actions and the system image's mmd.rc. The check requires
mmd_setup to exit successfully, a single 4 GiB zram swap at priority
32758, a final MGLRU mask of 0x0003 and a running mmd process. The host
checks three more seconds for startup errors. The configured lz4 choice,
disabled writeback and 1000 ms TTL are input checks. The live observations
cover swap activation, size, priority and the enabled mask. Android service
lifetime, device memory pressure and power draw require separate tests.


## Interpreting results

Each `check_image.py` guest must emit the expected records and `PKR110_VM_PASS`. This tests
a subset of Android userspace. Android init, framework and vendor services
stay stopped. No phone, stock data, hardware key services or persistent
guest storage participate. Successful results cannot establish phone boot
compatibility, on-device performance or the safety of a hardware handoff.
