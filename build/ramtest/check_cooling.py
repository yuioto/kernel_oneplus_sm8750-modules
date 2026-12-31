#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Run the board cooling modules against a diskless ARM64 virt test tree."""
import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE.parent))
import gki_signing
from ramtest import android_cc, check_image

DRIVERS = ("qti_userspace_cdev", "cpu_hotplug", "thermal_pause", "qcom_ipc_logging", "qrtr",
           "qmi_helpers", "qti_qmi_cdev", "qti_qmi_sensor_v2")
OOT_NOTICE = ("qti_userspace_cdev: module verification failed: signature and/or required key missing "
              "- tainting kernel")
MACHINE = "virt,gic-version=3,highmem=off,mte=on"
QEMU = ["qemu-system-aarch64", "-nodefaults", "-no-user-config", "-cpu", "max", "-accel", "tcg",
        "-nic", "none", "-display", "none", "-monitor", "none", "-smp", "4", "-m", "1024"]


def overlay(handles):
    if len(set(handles)) != 4 or len(handles) != 4 or any(n <= 0 or n >= 0xffffffff for n in handles):
        raise ValueError("expected four distinct CPU phandles")
    hotplug = "\n".join(f"""
        cpu{i}-hotplug {{
            qcom,cpu = <{handles[i]}>;
            qcom,cdev-alias = "cpu-hotplug{i}";
            #cooling-cells = <2>;
        }};""" for i in (1, 2))
    return f"""/dts-v1/;
/plugin/;
&{{/}} {{
    pkr110-thermal-test;
    qcom,qmi-cooling-devices {{
        compatible = "qcom,qmi-cooling-devices";
        dsp {{
            qcom,instance-id = <0>;
            cdsp-sw {{
                qcom,qmi-dev-name = "cdsp_sw";
                #cooling-cells = <2>;
            }};
        }};
    }};
    qmi_ts: qmi-ts-sensors {{
        compatible = "qcom,qmi-sensors";
        #thermal-sensor-cells = <1>;
        modem {{
            qcom,instance-id = <0>;
            qcom,qmi-sensor-names = "sdr0_pa";
        }};
    }};
    thermal-zones {{
        sdr0_pa {{
            polling-delay = <0>;
            polling-delay-passive = <0>;
            thermal-sensors = <&qmi_ts 72>;
            trips {{
                passive {{
                    temperature = <70000>;
                    hysteresis = <1000>;
                    type = "passive";
                }};
            }};
        }};
    }};
    qcom,userspace-cdev {{
        compatible = "qcom,userspace-cooling-devices";
        display-fps {{
            qcom,max-level = <16>;
            #cooling-cells = <2>;
        }};
    }};
    qcom,cpu-hotplug {{
        compatible = "qcom,cpu-hotplug";
        {hotplug}
    }};
    qcom,cpu-pause {{
        compatible = "qcom,thermal-pause";
        cpu1-pause {{
            qcom,cpus = <{handles[1]}>;
            #cooling-cells = <2>;
        }};
        pair-pause {{
            qcom,cpus = <{handles[1]} {handles[2]}>;
            qcom,cdev-alias = "thermal-pause-6";
            #cooling-cells = <2>;
        }};
    }};
}};
"""


def make_dtb(work, kout):
    tools = kout / "scripts/dtc"
    subprocess.run([*QEMU, "-machine", MACHINE + ",dumpdtb=virt.dtb"], cwd=work,
                   timeout=20, check=True)
    handles = [int(subprocess.check_output(["fdtget", "-tu", "virt.dtb", f"/cpus/cpu@{i}",
                                            "phandle"], cwd=work)) for i in range(4)]
    subprocess.run([tools / "dtc", "-I", "dts", "-O", "dtb", "-o", "cooling.dtbo", "-"],
                   cwd=work, text=True, input=overlay(handles), check=True)
    subprocess.run([tools / "fdtoverlay", "-i", "virt.dtb", "-o", "test.dtb", "cooling.dtbo"],
                   cwd=work, check=True)


def build_peer(work, kout, modules):
    # Build only inside this disposable VM staging directory, outside the shipping module tree.
    src = BASE.parents[1] / "qcom-soc/drivers/thermal/qcom"
    objects = ["virt_thermal_peer"]
    (work / "virt_thermal_peer.c").symlink_to(BASE / "virt_thermal_peer.c")
    for stem in ("thermal_mitigation_device_service_v01", "thermal_sensor_service_v02"):
        objects.append(stem)
        for ext in (".h", ".c"):
            (work / (stem + ext)).symlink_to(src / (stem + ext))
    (work / "Kbuild").write_text("obj-m := virt_peer.o\nvirt_peer-y := " +
                                 " ".join(stem + ".o" for stem in objects) + "\n")
    subprocess.run(["bash", "-euc", """
umask 022
source "$1"
make -j2 -C "$2" O="$2" M="$PWD" MO="$PWD" ARCH=arm64 LLVM=1 LLVM_IAS=1 CC="$CLANG" \
    KBUILD_EXTRA_SYMBOLS="$3" modules
""", "thermal-peer", BASE.parent / "common.sh", kout, modules.resolve() / "Module.symvers"],
                   cwd=work, timeout=90, check=True)
    if (work / "virt_peer.ko").read_bytes().endswith(gki_signing.MARKER):
        raise ValueError("expected unsigned disposable thermal peer")


def make_ramdisk(work, kout, modules, ndk):
    android_cc.build(BASE / "virt_cooling.c", work / "init", ndk=ndk)
    entries = ["file /init init 755 0 0", "dir /dev 755 0 0", "dir /sys 755 0 0", "dir /proc 755 0 0",
               "nod /dev/console 600 0 0 c 5 1"]
    build_peer(work, kout, modules)
    entries.append("file /virt_peer.ko virt_peer.ko 600 0 0")
    for name in DRIVERS:
        filename = name + ".ko"
        module = (modules / filename).resolve(strict=True)
        if module.read_bytes().endswith(gki_signing.MARKER):
            raise ValueError(f"expected unsigned out-of-tree input: {module}")
        (work / filename).symlink_to(module)
        entries.append(f"file /{filename} {filename} 600 0 0")
    (work / "initramfs.list").write_text("\n".join(entries) + "\n")
    subprocess.run([check_image.cpio_tool(kout), "-t", "0", "-o", "init.cpio", "initramfs.list"],
                   cwd=work, check=True)


def check_result(console, release):
    # Only these unsigned vendor modules are present. GKI tests reject any signature notice.
    if "KernelAddressSanitizer initialized (hw-tags, mode=sync," not in console:
        raise ValueError("expected synchronous hardware KASAN")
    if console.count(OOT_NOTICE) != 1:
        raise ValueError("expected the first unsigned vendor module notice")
    lines = check_image.guest_lines(console.replace(OOT_NOTICE, "", 1))
    expected = {"PKR110_COOLING_PASS": 1, f"PKR110_VM cooling={release}": 1,
                "PKR110_VM display=17": 2, "PKR110_VM hotplug=owned": 2,
                "PKR110_VM pause=overlap": 2, "PKR110_VM qmi=restored": 2}
    for line, count in expected.items():
        if lines.count(line) != count:
            raise ValueError(f"expected {count} occurrences of {line!r}")
    for failure in ("WARNING:", "KASAN:", "UBSAN:", "soft lockup", "hung task",
                    "refcount_t:", "enqueued on deprecated workqueue", "unbalanced enable",
                    "Unable to handle kernel"):
        if failure in console:
            raise ValueError(f"kernel diagnostic: {failure}")


def main():
    os.umask(0o022)
    root = android_cc.kernel_root()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kout", type=Path, default=root / "out/ack-7.3")
    parser.add_argument("--modules", type=Path, default=root / "out/modules/qcom-soc")
    parser.add_argument("--ndk", type=Path, help="Android NDK, defaults to ANDROID_NDK_HOME")
    args = parser.parse_args()
    kout = args.kout.resolve()
    release = (kout / "include/config/kernel.release").read_text().strip()
    with tempfile.TemporaryDirectory(prefix="hummer-cooling-") as tmp:
        work = Path(tmp)
        make_dtb(work, kout)
        make_ramdisk(work, kout, args.modules, args.ndk)
        result = subprocess.run([*QEMU, "-machine", MACHINE, "-no-reboot", "-serial", "stdio",
                                 "-kernel", kout / "arch/arm64/boot/Image", "-initrd", "init.cpio",
                                 "-dtb", "test.dtb", "-append",
                                 "console=ttyAMA0 panic=-1 loglevel=7 kasan=on kasan.mode=sync"],
                                check=False, cwd=work, timeout=120, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
        print(result.stdout)
        result.check_returncode()
        check_result(result.stdout, release)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f"cooling test failed: {error}")
