#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Exercise Android 17 init, ueventd, APEX bootstrap and Binder in a disposable Hummer QEMU guest."""
import argparse
import filecmp
import os
import re
import selectors
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE.parent))
import verify_dist
from ramtest import android_cc, init_memory
from ramtest import check_image as vm

PARTS = ("system", "vendor", "odm", "system_ext", "product")
READY = "init: processing action (servicemanager.ready=true) from (/init.environ.rc:"
REPORT = "PKR110_INIT property event "
END = REPORT + "state=running ready=true"
COLD = "ueventd: Coldboot took "
POWER_READY = "Found android.hardware.power.IPower/default in device VINTF manifest."
POWER_SERVICE = """service vendor.power /vendor/bin/hw/android.hardware.power-service-qti
    class hal
    user system
    group system
"""
BAD = re.compile(
    r"Multiple same specifications|avc:\s+denied|Do not have permissions to set|[Uu]nknown flag:|ignoring duplicate subsystem"
    r"|Failed to initialize property area|Could not read line from|(?:init|ueventd): .*\.rc:\s*\d+: "
    r"|SELinux:.*[Pp]ermissive mode|(?:init|ueventd|apexd-bootstrap|servicemanager): .*\b(?i:failed|fatal|error)\b"
    r"|Kernel panic|BUG:|Oops:|Call trace:|WARNING: CPU:|PKR110_VM_FAIL"
)


def init_script(target, power):
    text = (BASE / "virt_second_stage.rc").read_text()
    if not power:
        return text
    etc = target / "VENDOR/etc"
    service = (etc / "init/android.hardware.power-service-qti.rc").read_text()
    if service.partition("\non post-fs")[0].split() != POWER_SERVICE.split():
        raise ValueError("unexpected Hummer Power HAL service")
    entries = [line.partition("#")[0].split() for line in (etc / "fstab.qcom").read_text().splitlines()]
    if [row[:4] for row in entries if row[1:3] == ["/vendor", "erofs"]] != [
            ["vendor", "/vendor", "erofs", "ro"]]:
        raise ValueError("expected read-only vendor EROFS entry")
    return (text + "\non property:servicemanager.ready=true && property:init.svc.servicemanager=running\n"
            "    start vendor.power\n\n" + POWER_SERVICE)


def build(args, work):
    script = init_script(args.target, args.power)
    if args.memory:
        script = script.replace("/system/bin/apexd --bootstrap", "/system/bin/apexd --vm")
        script += "\n" + (BASE / "virt_memory.rc").read_text()
    (work / "test.rc").write_text(script)
    flags = ["-DPKR110_VM_SECOND_STAGE"]
    if args.power:
        flags.append("-DPKR110_VM_POWER")
    if args.memory:
        flags.append("-DPKR110_VM_MEMORY")
    android_cc.build(BASE / "virt_init.c", work / "init", ndk=args.ndk, prebuilts=args.prebuilts,
                     cflags=flags)
    entries = ["file /init init 755 0 0", "file /test.rc test.rc 444 0 0",
               *(f"dir /{name} 755 0 0" for name in ("dev", "sys", "proc", "image")),
               "nod /dev/console 600 0 0 c 5 1"]
    modules = ["virtio_pci_legacy_dev", "virtio_pci_modern_dev", "virtio_pci", "virtio_blk"]
    if args.memory:
        modules.extend(["zsmalloc", "zram"])
        entries.extend(["file /board.rc board.rc 444 0 0", "file /hummer.rc hummer.rc 444 0 0"])
    for module in modules:
        name = module + ".ko"
        (work / name).symlink_to(args.dist / "system_dlkm/lib/modules" / name)
        entries.append(f"file /{name} {name} 400 0 0")
    (work / "init.list").write_text("\n".join(entries) + "\n")
    subprocess.run([vm.cpio_tool(args.kout), "-t", "0", "-o", "init.cpio", "init.list"],
                   cwd=work, check=True, timeout=30)
    return work / "init.cpio"


def command(image, ramdisk, parts):
    cmd = ["qemu-system-aarch64", "-machine", "virt,gic-version=3,highmem=off",
           "-nodefaults", "-no-user-config", "-cpu", "max", "-accel", "tcg", "-m", "1024",
           "-smp", "2", "-kernel", image, "-initrd", ramdisk, "-append",
           ("console=ttyAMA0 loglevel=7 printk.devkmsg=on panic=-1 enforcing=1 "
            "androidboot.selinux=enforcing androidboot.hardware=qcom "
            "androidboot.slot_suffix=_a androidboot.init_rc=/init.environ.rc"),
           "-display", "none", "-nic", "none", "-no-reboot", "-serial", "stdio", "-monitor", "none"]
    disks = PARTS + ("selected",) if "selected" in parts else PARTS
    for part in disks:
        cmd.extend(vm.disk_options(parts[part], part))
    return cmd


def observe(cmd, log, timeout=120, *, power=False, memory=False):
    # Allow a short interval for a vendor process exit or registration error.
    data = bytearray()
    deadline = time.monotonic() + timeout
    settle = None
    limit = 4 * 1024 * 1024
    with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT) as proc, selectors.DefaultSelector() as sel:
        try:
            sel.register(proc.stdout, selectors.EVENT_READ)
            while True:
                left = min(settle or deadline, deadline) - time.monotonic()
                if left <= 0 or not sel.select(left):
                    if settle is not None and settle <= deadline:
                        return data.decode(errors="replace")
                    raise ValueError("timed out waiting for Android guest readiness")
                chunk = os.read(proc.stdout.fileno(), 65536)
                if not chunk:
                    raise ValueError("guest exited before completing coldboot")
                data.extend(chunk)
                log.write(chunk)
                log.flush()
                if len(data) > limit:
                    raise ValueError("unexpectedly large guest log")
                if memory:
                    if settle is None and any(event in data for event in (
                            init_memory.DONE.encode(), b"PKR110_MEM disabled", b"exited with status 1 ",
                            b"init: Service 'mmd' (pid ", b"init: Service 'statsd' (pid ")):
                        settle = time.monotonic() + 3
                    continue
                if power:
                    if settle is None and (POWER_READY.encode() in data or
                                           b"init: Service 'vendor.power' (pid " in data):
                        settle = time.monotonic() + 3
                    continue
                if REPORT.encode() in data and COLD.encode() in data:
                    end = max(data.find(REPORT.encode()), data.find(COLD.encode()))
                    if b"\n" in data[end:]:
                        return data.decode(errors="replace")
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


def check(console, release, sizes, *, power=False, memory=False):
    userspace = set(vm.guest_lines(console))
    expected = {f"PKR110_VM kernel={release} enforcing=1", "PKR110_VM drivers=modules"}
    expected.update(f"PKR110_VM {p}=erofs bytes={sizes[p]} read_only=1" for p in PARTS)
    if memory:
        expected.add(f"PKR110_VM selected=erofs bytes={sizes['selected']} read_only=1")
    if expected - userspace:
        raise ValueError(f"missing guest reports: {sorted(expected - userspace)}")
    problems = [line for line in console.splitlines() if BAD.search(line)]
    if problems:
        raise ValueError(f"{len(problems)} init or kernel diagnostics, first: {problems[0]}")
    if not re.search(r"init: Service 'apexd-bootstrap' \(pid \d+\) exited with status 0\b", console):
        raise ValueError("APEX bootstrap did not exit successfully")
    if not memory and not re.search(r"apexd-bootstrap: Activated [1-9]\d* packages\.", console):
        raise ValueError("no bootstrap APEX activated")
    for key in ("init: Loading SELinux policy", "init: init second stage started!",
                "init: Created socket '/dev/socket/property_service_for_system'",
                "init: Created socket '/dev/socket/property_service'",
                "init: Parsing file /init.environ.rc...",
                "PKR110_INIT Android=17 sdk=37 first=35 abi=arm64-v8a",
                "PKR110_INIT model=PKR110 board=sun project=24811 hw=qcom",
                "PKR110_INIT late-init coldboot=true ueventd=running rc=/init.environ.rc",
                "servicemanager: Starting sm instance on /dev/binder",
                COLD, READY, REPORT, END, *(f"ueventd: Parsing file /{part}/etc/ueventd.rc..."
                             for part in ("system", "vendor", "odm"))):
        if console.count(key) != 1:
            raise ValueError(f"missing or repeated Android event: {key}")
    if not console.index("servicemanager: Starting sm instance") < console.index(READY) < console.index(END):
        raise ValueError("unexpected Binder readiness sequence")
    scripts = re.findall(r"\binit: Parsing file ([^\r\n]+)", console)
    if memory:
        init_memory.check(console, [s.removesuffix("...") for s in scripts])
    elif scripts != ["/init.environ.rc..."]:
        raise ValueError("unexpected boot script")
    services = re.findall(r"\binit: starting service '([^']+)'", console)
    expected_services = ["ueventd", "apexd-bootstrap", "servicemanager"]
    if power:
        expected_services.append("vendor.power")
    if memory:
        expected_services.extend(init_memory.SERVICES)
    if services != expected_services:
        raise ValueError("unexpected Android service list")
    if power:
        started = re.findall(r"init: \.\.\. started service 'vendor\.power' has pid (\d+)", console)
        if len(started) != 1 or console.index("init: starting service 'vendor.power'") < console.index(END):
            raise ValueError("missing or misplaced Power HAL start")
        event = (f"servicemanager: Caller(pid={started[0]},uid=1000,sid=u:r:hal_power_default:s0) "
                 + POWER_READY)
        if console.count(event) != 1 or console.index(event) < console.index("init: starting service 'vendor.power'"):
            raise ValueError("Power HAL did not reach the device VINTF lookup")
        if re.search(r"init: Service 'vendor\.power' \(pid |CANNOT LINK|Fatal signal|Could not register"
                     r"|NULL VINTF|Ignoring <transport>|Could not linkToDeath", console):
            raise ValueError("Power HAL or manifest diagnostic")


def main():
    os.umask(0o022)
    root = android_cc.kernel_root()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path, help="unpacked target-files directory with IMAGES/")
    parser.add_argument("--dist", type=Path, default=root / "out/dist")
    parser.add_argument("--kout", type=Path, default=root / "out/ack-7.3")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--ndk", type=Path)
    group.add_argument("--prebuilts", type=Path)
    parser.add_argument("--log", type=Path, required=True, help="new guest console log")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--memory", type=Path, metavar="HOST_BIN",
                      help="test Android zram setup with the Android EROFS tools in HOST_BIN")
    mode.add_argument("--power", action="store_true", help="also exercise the packaged QTI Power HAL")
    args = parser.parse_args()
    args.dist, args.kout = args.dist.resolve(), args.kout.resolve()
    parts = {p: args.target.resolve() / "IMAGES" / (p + ".img") for p in PARTS}
    image = args.dist / "Image"
    if not filecmp.cmp(str(image), str(args.kout / "arch/arm64/boot/Image"), shallow=False):
        raise ValueError("--kout does not match --dist")
    verify_dist.verify(args.dist)
    release = (args.dist / "kernel.release").read_text().strip()
    sizes = {p: parts[p].stat().st_size for p in PARTS}
    with tempfile.TemporaryDirectory(prefix="hummer-init-") as tmp:
        if args.memory:
            parts["selected"] = init_memory.prepare(parts, Path(tmp), args.memory.resolve())
            sizes["selected"] = parts["selected"].stat().st_size
        cmd = command(image, build(args, Path(tmp)), parts)
        with args.log.open("xb") as log:
            console = observe(cmd, log, power=args.power, memory=bool(args.memory))
    check(console, release, sizes, power=args.power, memory=bool(args.memory))
    if args.memory:
        print("Android mmd_setup: 4 GiB zram, priority 32758, MGLRU 0x0003 and service startup passed")
    print(f"{release} PKR110 init: SELinux, properties, project 24811, coldboot, APEX and Binder passed")
    if args.power:
        print("Power HAL process and device VINTF lookup passed")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"Android init check failed: {error}")
