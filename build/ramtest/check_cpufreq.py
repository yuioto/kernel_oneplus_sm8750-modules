#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Test the distributed per-CPU vote provider on a diskless ARM64 QEMU guest."""
import argparse
import filecmp
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE.parent))
import verify_dist
from ramtest import android_cc, check_image

DRIVER = "vendor_dlkm/lib/modules/msm_performance.ko"
NOTICE = ("msm_performance: module verification failed: signature and/or required key missing "
          "- tainting kernel")
CHURN = re.compile(r"PASS replacing shared policies during live requests, commits=(\d+) retries=(\d+)")
STEPS = (
    "PASS eight captured CPU votes on two shared policies",
    "PASS missing cluster rejected both updates without changing sibling policy",
    "PASS existing votes retained across whole-cluster hotplug",
    "PASS 128 sibling handoffs without an intermediate QoS change",
    "PASS eight captured CPU votes on two shared policies",
    "PASS 34 invalid requests rejected with previous votes intact",
    "PASS independent normal and per-CPU min/max requests, cap dominates conflicts",
    "PASS eight concurrent writers, 1600 updates, all final votes retained",
    "PASS reloaded consumer and offline sibling on shared policy",
    *(["PASS eight captured CPU votes on two shared policies"] * 4),
    "PASS three policy teardown/reload cycles and full vote removal",
    "PKR110_CPUFREQ_PASS",
)


def check_result(console, release):
    if "KernelAddressSanitizer initialized (hw-tags, mode=sync," not in console:
        raise ValueError("expected synchronous hardware KASAN")
    if console.count(NOTICE) != 1:
        raise ValueError("expected the vendor module notice exactly once")
    lines = check_image.guest_lines(console.replace(NOTICE, "", 1))
    for failure in ("WARNING:", "KASAN:", "UBSAN:", "soft lockup", "hung task", "Call trace:",
                    "refcount_t:", "Unable to handle kernel", "enqueued on deprecated workqueue"):
        if failure in console:
            raise ValueError(f"kernel diagnostic: {failure}")
    events = [line for line in lines if line.startswith(("PKR110_", "PASS "))]
    if len(events) < 5:
        raise ValueError("incomplete CPUFreq test")
    churn = CHURN.fullmatch(events.pop(4))
    if not churn or int(churn[1]) < 9 or int(churn[2]) < 8:
        raise ValueError("no progress across all eight policy replacements")
    if events != [f"PKR110_VM cpufreq={release} aarch64 linux,dummy-virt 4096", *STEPS]:
        raise ValueError(f"unexpected CPUFreq results: {events}")


def verify_inputs(dist, kout):
    report = verify_dist.verify(dist)
    for name, path in (("Image", "arch/arm64/boot/Image"), ("Module.symvers", "Module.symvers"),
                       ("kernel.release", "include/config/kernel.release")):
        if not filecmp.cmp(dist / name, kout / path, shallow=False):
            raise ValueError(f"kernel build and dist differ: {name}")
    if list(dist.rglob("virt_policy.ko")):
        raise ValueError("disposable CPUFreq driver found in dist")
    driver = verify_dist.read_module(dist / DRIVER)
    required = {"freq_qos_add_request", "freq_qos_update_request", "freq_qos_remove_request",
                "cpufreq_register_notifier", "cpufreq_unregister_notifier"}
    if driver.exports or not required <= driver.imports.keys() or "cpufreq_register_driver" in driver.imports:
        raise ValueError("expected a QoS client without exports")
    return report["vermagic"]


def prepare_policy(work, kout, dist, vermagic):
    (work / "virt_policy.c").symlink_to(BASE / "virt_policy.c")
    (work / "Kbuild").write_text("obj-m := virt_policy.o\n")
    build = subprocess.run(["bash", "-euc", """
umask 022
source "$1"
make -j1 -C "$2" O="$2" M="$PWD" MO="$PWD" ARCH=arm64 LLVM=1 LLVM_IAS=1 CC="$CLANG" KCFLAGS=-Werror modules
""", "virt-policy", BASE.parent / "common.sh", kout], cwd=work, timeout=90,
                           stderr=subprocess.PIPE, text=True, errors="replace")
    sys.stderr.write(build.stderr)
    build.check_returncode()
    if "differs from the one used to build the kernel" in build.stderr:
        raise ValueError("use the kernel's Clang and pahole for virt_policy.ko")
    policy = verify_dist.read_module(work / "virt_policy.ko")
    symbols = verify_dist.kernel_exports(kout / "Module.symvers")
    if (policy.name != "virt_policy" or policy.vermagic != vermagic or policy.exports or
            any(symbols.get(name) != crc for name, crc in policy.imports.items())):
        raise ValueError("test policy module does not match the ACK build")
    (work / "msm_performance.ko").symlink_to(dist / DRIVER)


def make_ramdisk(work, kout, dist, ndk, vermagic):
    android_cc.build(BASE / "virt_cpufreq.c", work / "init", ndk=ndk)
    prepare_policy(work, kout, dist, vermagic)
    entries = ["file /init init 755 0 0", "dir /dev 755 0 0", "dir /sys 755 0 0", "dir /proc 755 0 0",
               "nod /dev/console 600 0 0 c 5 1", "file /virt_policy.ko virt_policy.ko 400 0 0",
               "file /msm_performance.ko msm_performance.ko 400 0 0"]
    (work / "initramfs.list").write_text("\n".join(entries) + "\n")
    subprocess.run([check_image.cpio_tool(kout), "-t", "0", "-o", "init.cpio", "initramfs.list"],
                   cwd=work, check=True)


def main():
    os.umask(0o022)
    root = android_cc.kernel_root()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kout", type=Path, default=root / "out/ack-7.3")
    parser.add_argument("--dist", type=Path, default=root / "out/dist")
    parser.add_argument("--ndk", type=Path, help="Android NDK, defaults to ANDROID_NDK_HOME")
    args = parser.parse_args()
    kout, dist = args.kout.resolve(), args.dist.resolve()
    vermagic = verify_inputs(dist, kout)
    with tempfile.TemporaryDirectory(prefix="hummer-cpufreq-") as tmp:
        work = Path(tmp)
        make_ramdisk(work, kout, dist, args.ndk, vermagic)
        result = subprocess.run([
            "qemu-system-aarch64", "-machine", "virt,gic-version=3,highmem=off,mte=on",
            "-nodefaults", "-no-user-config", "-cpu", "max", "-accel", "tcg", "-smp", "8",
            "-m", "1024", "-nic", "none", "-display", "none", "-monitor", "none", "-no-reboot",
            "-serial", "stdio", "-kernel", dist / "Image", "-initrd", "init.cpio",
            "-append", "console=ttyAMA0 panic=-1 loglevel=7 kasan=on kasan.mode=sync",
        ], cwd=work, timeout=180, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
        print(result.stdout)
        result.check_returncode()
        check_result(result.stdout, vermagic.split()[0])


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(f"CPUFreq test failed: {exc}")
