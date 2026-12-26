# Android userspace checks on QEMU virt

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
virtual CPUs. It presents one read-only virtio disk and no network,
USB devices or host directory shares. Guest init checks 4 KiB pages,
three Binder IPC paths, the Android cgroup layout and a compressed zram
round trip. It verifies the read-only system mount, resolves init's
libraries and starts a non-interactive shell as UID 65534.

## Optional ART test

With a built YAAP checkout next to the kernel tree, use its JDK and D8.

```sh
umask 022
export PATH="$PWD/../yaap/prebuilts/jdk/jdk21/linux-x86/bin:$PWD/../yaap/out/host/linux-x86/bin:$PATH"
python3 -B build/ramtest/check_image.py --art /path/to/system.img
```

This mode builds a small DEX file, mounts seven APEX payloads read-only
inside the guest and runs the image's dalvikvm64 in interpreter mode
without a boot image. It checks ICU, time zones, direct buffers, a Java
thread, and temporary file I/O on guest tmpfs. Like Android init it sets
overcommit mode 1 in the throwaway guest for ART's virtual reservations.
The host VM settings and input files stay unchanged.

Each guest must emit the expected records and `PKR110_VM_PASS`. This tests
a subset of Android userspace. Android init, framework and vendor services
stay stopped. No phone, stock data, hardware key services or persistent
guest storage participate. Successful results cannot establish phone boot
compatibility, on-device performance or the safety of a hardware handoff.
