#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the distributed M31 and PMIC eUSB2 drivers in a diskless ARM64 guest."""
import argparse
import filecmp
import hashlib
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE.parent))
import verify_dist
from ramtest import android_cc, check_image

DRIVERS = ("qcom-scm", "repeater", "repeater-qti-pmic-eusb2", "phy-msm-m31-eusb2")
NOTICE = ("qcom_scm: module verification failed: signature and/or required key missing "
          "- tainting kernel")
SUPPLIES = ("refgen", "core", "analog", "low", "high")
CASES = ("basic", "writes", "reads", "tuned", "default", "default", "reset", "enable",
         "load", "disable", "shared")
MACHINE = "virt,gic-version=3,highmem=off,mte=on"


BOARD_HZ = 38400000
REF_FSEL = {BOARD_HZ: 0x60, 19200000: 0x40}


def kernel_events(rate=BOARD_HZ):
    yield "providers bound"
    yield f"PASS M31 FSEL={REF_FSEL[rate]:x} in both roles"
    yield "PASS device and host, repeated init, bus suspend and detach"
    yield "PASS 34 PMIC write failures and retries"
    yield "PASS 14 status read outcomes and retries"
    for changed in (1, 0, 0):
        yield f"PASS four debug tunings changed={changed}, SE0 retained"
    for hot in (0, 1):
        for step in (1, 2):
            yield f"reset hot={hot} step={step} status=-121 deassert={step-1} se0=35"
    yield "PASS reset errors, retry without stale votes"
    for mode in range(3):
        active = int(mode != 0)
        for _ in range(2):
            for name, ua in zip(SUPPLIES, (7757, 7757, 5905, 32000, 3500)):
                yield (f"power {name} mode={mode} status=-121 enabled={active} "
                       f"load={ua if mode == 1 else 0} refs={active}")
        yield f"PASS power path {mode} on all five supplies"
    yield "PASS five independent regulator consumers retained"


def check_result(console, release, rate=BOARD_HZ):
    if console.count("KernelAddressSanitizer initialized (hw-tags, mode=sync,") != 1:
        raise ValueError("expected synchronous hardware KASAN")
    if console.count(NOTICE) != 1:
        raise ValueError("expected exactly one vendor module notice")
    lines = check_image.guest_lines(console.replace(NOTICE, "", 1))
    for failure in ("WARNING:", "KASAN:", "UBSAN:", "soft lockup", "hung task", "Call trace:",
                    "refcount_t:", "Unable to handle kernel", "enqueued on deprecated workqueue",
                    "VIRT_EUSB FAIL", "VIRT_EUSB unexpected", "PKR110_EUSB_FAIL"):
        if failure in console:
            raise ValueError(f"kernel or test diagnostic: {failure}")
    expected = [f"PKR110_VM eusb={release} aarch64 linux,dummy-virt 4096"]
    for cycle in range(1, 4):
        expected.extend(f"PKR110_EUSB_OK {case}" for case in CASES)
        expected.append(f"PKR110_EUSB_CYCLE {cycle}")
    expected.append("PKR110_EUSB_PASS")
    if [line for line in lines if line.startswith("PKR110_")] != expected:
        raise ValueError("missing, extra or reordered guest results")
    # printk can be delivered between two characters of a userspace result.
    kernel = [m.group().split("] ", 1)[1].rstrip() for m in check_image.PRINTK.finditer(console)]
    want = [f"VIRT_EUSB {msg}" for msg in kernel_events(rate)] * 3
    if [row for row in kernel if row.startswith("VIRT_EUSB ")] != want:
        raise ValueError("unexpected regulator, reset or PMIC test sequence")
    if not kernel or kernel[-1] != "reboot: Power down":
        raise ValueError("incomplete guest shutdown")


def cells(*values):
    return struct.pack(f">{len(values)}I", *values)


def parameters(fdt, blob):
    tree = fdt.Fdt(blob)
    data = tree.as_bytearray()
    compat = "qcom,usb-m31-eusb2-phy"
    phy = fdt.fdt_node_offset_by_compatible(data, -1, compat)
    if phy <= 0 or fdt.fdt_node_offset_by_compatible(data, phy, compat) != -fdt.NOTFOUND:
        raise ValueError("expected one M31 USB PHY")
    override = tree.getprop(phy, "qcom,param-override-seq", quiet=(fdt.NOTFOUND,))
    if override != -fdt.NOTFOUND:
        raise ValueError("unmodelled M31 override")
    if (bytes(tree.getprop(phy, "clock-names")) != b"ref_clk_src\0ref_clk\0" or
            len(tree.getprop(phy, "clocks")) != 16):
        raise ValueError("unexpected M31 clock names or count")
    source, slot, gate, index = struct.unpack(">4I", tree.getprop(phy, "clocks"))
    rpmh, tcsr = (tree.node_offset_by_phandle(n) for n in (source, gate))
    xo = tree.path_offset("/soc/clocks/xo_board")
    # Sun RPMH_CXO_PAD_CLK uses xo_board divided by two.
    if (b"qcom,sun-rpmh-clk" not in tree.getprop(rpmh, "compatible").split(b"\0") or slot != 27 or
            b"qcom,sun-tcsrcc" not in tree.getprop(tcsr, "compatible").split(b"\0") or index != 2 or
            bytes(tree.getprop(xo, "clock-output-names")) != b"xo_board\0" or
            bytes(tree.getprop(xo, "clock-frequency")) != cells(BOARD_HZ * 2)):
        raise ValueError("unexpected Hummer M31 clock source or gate")
    ref = tree.getprop(phy, "usb-repeater")
    if len(ref) != 4:
        raise ValueError("expected one PMIC repeater reference")
    rep = tree.node_offset_by_phandle(struct.unpack(">I", ref)[0])
    if b"qcom,pmic-eusb2-repeater" not in tree.getprop(rep, "compatible").split(b"\0"):
        raise ValueError("unexpected USB repeater")
    device = bytes(tree.getprop(rep, "qcom,param-override-seq"))
    host = bytes(tree.getprop(rep, "qcom,host-param-override-seq"))
    vdd = bytes(tree.getprop(phy, "qcom,vdd-voltage-level"))
    if (device != cells(14, 0x51, 7, 0x52, 7, 0x53, 4, 0x54, 2, 0x55, 3, 0x57) or
            host != cells(7, 0x51, 2, 0x52, 7, 0x53, 1, 0x54, 0, 0x55, 1, 0x57) or
            vdd != cells(0, 880000, 880000)):
        raise ValueError("the virtual checks require Hummer 24811 host, device and VDD levels")
    return device, host, vdd


def board_settings(fdt, dist, merged):
    for name in ("dtb.img", "dtbo.img", "sun-soc.dtb", "sun-v2-soc.dtb",
                 "hummer-24811-T0.dtbo", "hummer-24811-evb.dtbo"):
        src = dist if name.endswith(".img") else dist / "dtbs"
        if not filecmp.cmp(merged / name, src / name, shallow=False):
            raise ValueError(f"merged DT inputs and dist differ: {name}")
    settings = set()
    for soc in ("sun", "sun-v2"):
        for suffix in ("", "-evb"):
            name = f"{soc}-hummer-24811{suffix}.dtb"
            blob = (merged / name).read_bytes()
            settings.add(parameters(fdt, blob))
            print(f"{name} {hashlib.sha256(blob).hexdigest()}")
    if len(settings) != 1:
        raise ValueError("inconsistent Hummer eUSB2 properties")
    return settings.pop()


def make_guest_tree(fdt, blob, settings, rate=BOARD_HZ):
    if rate not in REF_FSEL:
        raise ValueError("unsupported virtual M31 reference rate")
    tree = fdt.Fdt(blob)
    if bytes(tree.getprop(0, "compatible")) != b"linux,dummy-virt\0":
        raise ValueError("expected an unmodified QEMU virt tree")
    memory = tree.path_offset("/memory@40000000")
    if bytes(tree.getprop(memory, "reg")) != cells(0, 0x40000000, 0, 0x40000000):
        raise ValueError("unexpected guest memory")
    data = tree.as_bytearray()
    if any(fdt.fdt_node_offset_by_phandle(data, n) != -fdt.NOTFOUND for n in range(0xa00, 0xa0a)):
        raise ValueError("guest phandles overlap the test devices")
    tree.resize(tree.totalsize() + 16384)

    def add(parent, node, props):
        index = tree.add_subnode(tree.path_offset(parent), node)
        for name, value in props.items():
            if isinstance(value, str):
                value = value.encode() + b"\0"
            tree.setprop(index, name, value)

    device, host, vdd = settings
    add("/", "reserved-memory", {"#address-cells": cells(2), "#size-cells": cells(2), "ranges": b""})
    add("/reserved-memory", "ram@68000000", {
        "reg": cells(0, 0x68000000, 0, 0x2000), "no-map": b"", "phandle": cells(0xa08),
    })
    add("/", "virt-pmic", {
        "compatible": "test,hummer-eusb2-virt", "phandle": cells(0xa00), "test,ram-only": b"",
        "#address-cells": cells(1), "#size-cells": cells(0), "#reset-cells": cells(1),
        "memory-region": cells(0xa08),
    })
    for index, name in enumerate(SUPPLIES):
        add("/virt-pmic", name, {"phandle": cells(0xa01 + index)})
    add("/virt-pmic", "repeater@0", {
        "compatible": "qcom,pmic-eusb2-repeater", "reg": cells(0), "phandle": cells(0xa06),
        "vdd18-supply": cells(0xa04), "vdd3-supply": cells(0xa05),
        "qcom,param-override-seq": device, "qcom,host-param-override-seq": host,
    })
    for name, handle in (("virt-ref-clock", 0xa07), ("virt-ref-gate", 0xa09)):
        add("/", name, {
            "compatible": "fixed-clock", "phandle": cells(handle), "#clock-cells": cells(0),
            "clock-frequency": cells(rate),
        })
    add("/", "hsphy@68000000", {
        "compatible": "qcom,usb-m31-eusb2-phy", "reg": cells(0, 0x68000000, 0, 0x29c,
                                                           0, 0x68001000, 0, 4),
        "reg-names": "eusb2_phy_base\0eud_detect_reg", "test,ram-only": b"",
        "clocks": cells(0xa07, 0xa09), "clock-names": "ref_clk_src\0ref_clk",
        "resets": cells(0xa00, 0), "reset-names": "phy_reset", "vdd_refgen-supply": cells(0xa01),
        "vdd-supply": cells(0xa02), "vdda12-supply": cells(0xa03),
        "qcom,vdd-voltage-level": vdd, "usb-repeater": cells(0xa06),
    })
    tree.pack()
    return tree.as_bytearray()


def verify_inputs(dist, kout):
    report = verify_dist.verify(dist)
    for name, path in (("Image", "arch/arm64/boot/Image"), ("Module.symvers", "Module.symvers"),
                       ("kernel.release", "include/config/kernel.release")):
        if not filecmp.cmp(dist / name, kout / path, shallow=False):
            raise ValueError(f"kernel build and dist differ: {name}")
    if list(dist.rglob("virt_eusb.ko")):
        raise ValueError("test provider found in dist")
    return report["vermagic"]


def build_provider(work, kout, vermagic):
    (work / "virt_eusb.c").symlink_to(BASE / "virt_eusb.c")
    (work / "Kbuild").write_text("obj-m := virt_eusb.o\n")
    build = subprocess.run(["bash", "-euc", """
umask 022
source "$1"
make -j1 -C "$2" M="$PWD" ARCH=arm64 LLVM=1 LLVM_IAS=1 CC="$CLANG" KCFLAGS=-Werror modules
""", "virt-eusb", BASE.parent / "common.sh", kout], cwd=work, timeout=120, check=False,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    print(build.stdout)
    build.check_returncode()
    if "warning:" in build.stdout.lower() or "differs from the one used" in build.stdout:
        raise ValueError("use the kernel's Clang and pahole and check provider diagnostics")
    provider = verify_dist.read_module(work / "virt_eusb.ko")
    symbols = verify_dist.kernel_exports(kout / "Module.symvers")
    if (provider.name != "virt_eusb" or provider.vermagic != vermagic or provider.exports or
            any(symbols.get(s) != crc for s, crc in provider.imports.items())):
        raise ValueError("test provider does not match this ACK build")


def make_ramdisk(work, kout, dist, ndk):
    android_cc.build(BASE / "virt_eusb_init.c", work / "init", ndk=ndk)
    entries = ["file /init init 755 0 0", "dir /dev 755 0 0", "dir /sys 755 0 0", "dir /proc 755 0 0",
               "nod /dev/console 600 0 0 c 5 1", "file /virt_eusb.ko virt_eusb.ko 400 0 0"]
    for name in DRIVERS:
        src = dist / "vendor_boot/lib/modules" / (name + ".ko")
        module = verify_dist.read_module(src)
        if module.name != name.replace("-", "_"):
            raise ValueError(f"unexpected module identity: {name}")
        filename = f"{module.name}.ko"
        (work / filename).symlink_to(src)
        entries.append(f"file /{filename} {filename} 400 0 0")
        print(f"{name} {hashlib.sha256(src.read_bytes()).hexdigest()}")
    (work / "ramdisk.list").write_text("\n".join(entries) + "\n")
    subprocess.run([check_image.cpio_tool(kout), "-t", "0", "-o", "init.cpio", "ramdisk.list"],
                   cwd=work, check=True, timeout=60)


def qemu(machine):
    return ["qemu-system-aarch64", "-machine", machine, "-nodefaults", "-no-user-config",
            "-cpu", "max", "-accel", "tcg", "-smp", "2", "-m", "1024", "-nic", "none",
            "-display", "none", "-monitor", "none", "-no-reboot"]


def main():
    os.umask(0o022)
    root = android_cc.kernel_root()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kout", type=Path, default=root / "out/ack-7.3")
    parser.add_argument("--dist", type=Path, default=root / "out/dist")
    parser.add_argument("--dtbs", type=Path, default=root / "out/dtbs/merged")
    parser.add_argument("--ndk", type=Path, help="Android NDK, defaults to ANDROID_NDK_HOME")
    args = parser.parse_args()
    try:
        import libfdt
    except ImportError as exc:
        raise ValueError("install the Python libfdt bindings") from exc
    kout, dist = args.kout.resolve(), args.dist.resolve()
    vermagic = verify_inputs(dist, kout)
    with tempfile.TemporaryDirectory(prefix="hummer-eusb-") as tmp:
        work = Path(tmp)
        subprocess.run([*qemu(MACHINE + ",dumpdtb=base.dtb"), "-serial", "null"],
                       cwd=work, stdin=subprocess.DEVNULL, check=True, timeout=30)
        try:
            settings = board_settings(libfdt, dist, args.dtbs.resolve())
            base = (work / "base.dtb").read_bytes()
            trees = {hz: make_guest_tree(libfdt, base, settings, hz) for hz in REF_FSEL}
        except libfdt.FdtException as exc:
            raise ValueError(f"invalid board or guest tree: {exc}") from exc
        build_provider(work, kout, vermagic)
        make_ramdisk(work, kout, dist, args.ndk)
        for hz, tree in trees.items():
            (work / "test.dtb").write_bytes(tree)
            result = subprocess.run([
                *qemu(MACHINE), "-serial", "stdio", "-kernel", dist / "Image", "-initrd", "init.cpio",
                "-dtb", "test.dtb", "-append", "console=ttyAMA0 panic=-1 loglevel=7 kasan=on kasan.mode=sync",
            ], cwd=work, timeout=120, check=False, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
            print(result.stdout)
            result.check_returncode()
            check_result(result.stdout, vermagic.split()[0], hz)
            print(f"PASS three complete eUSB2 cycles on dummy-virt at {hz} Hz")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(f"eUSB2 test failed: {exc}")
