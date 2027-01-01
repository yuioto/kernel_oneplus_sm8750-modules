#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Run the fixed PKR110 RAM diagnostic. Device access requires --preflight or --boot."""
import argparse
import gzip
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import termios
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from ramtest.hummer import check_archive, ram_sign, smoke_check, smoke_stage, transfer
from verify_dist import check_embedded_config, require

DEFAULT_ABL = "16.0.10.500"
ABL_B = {
    DEFAULT_ABL: "7309be791157270f68fd203211e8e3dc5bf6cb63c62e8a25d91518763c919d86",
    "17.0.0.101": "6f8ad551ab9075da35ea22eceb232d38cf12b280f164b9129e0a922144b242d6",
}
ANDROID = ("22d9", "2769")
BOOTLOADER = ("18d1", "d00d")
PROBE = ("1d6b", "0104")
USB = Path("/sys/bus/usb/devices")
VARS = {"product": "sun", "is-userspace": "no", "unlocked": "yes", "current-slot": "b",
        "slot-successful:b": "yes", "slot-unbootable:b": "no", "snapshot-update-status": "none"}
BOOT = "android.hardware.boot.IBootControl/default"
FILES = ("boot-ram.img", "Image", "config", "root/init", "initramfs.cpio.gz",
         "smoke_modules.h", "smoke_init.c", "smoke.list")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def check_files(out, dist, work, packet=None):
    console = (out / "console").exists()
    files = FILES + (("console/Kbuild", "console/hummer_console.c", "console/hummer_console.ko")
                     if console else ())
    if packet:
        files += ("transfer.h", "ram_crypto.h", "verify.pem")
        require(os.environ.get("HUMMER_VERIFY_KEY") and
                ram_sign.public_key(Path(os.environ["HUMMER_VERIFY_KEY"]).read_bytes()).public_numbers()
                == ram_sign.public_key((out / "verify.pem").read_bytes()).public_numbers(),
                "unrecognized diagnostic public key")
    key, release, modules, header, cat = smoke_stage.recipe(dist, out, console, bool(packet))
    for item in files:
        require((out / item).is_file() and not (out / item).is_symlink(), f"bad file {item}")
    sums = "".join(f"{sha((out / n).read_bytes())}  {n}\n" for n in files)
    require(sums == (out / "SHA256SUMS").read_text(), "rebuild this incomplete or modified image")
    for item in ("smoke_init.c", "smoke.list") + (("transfer.h", "ram_crypto.h") if packet else ()):
        require((out / item).read_bytes() == (HERE / item).read_bytes(), f"outdated {item}")
    require((out / "smoke_modules.h").read_text() == header, "different module release")
    config = set((out / "config").read_text().splitlines())
    for item in ("CONFIG_INITRAMFS_FORCE=y", "CONFIG_INITRAMFS_COMPRESSION_GZIP=y",
                 "CONFIG_ARM64_4K_PAGES=y", 'CONFIG_STATIC_USERMODEHELPER_PATH=""',
                 "CONFIG_STATIC_USERMODEHELPER=y", "# CONFIG_SCSI_UFS_QCOM is not set",
                 "# CONFIG_MMC_SDHCI_MSM is not set", "# CONFIG_PSTORE_BLK is not set",
                 "CONFIG_WERROR=y"):
        require(item in config, f"missing {item}")
    root = out / "root"
    if packet:
        for item in ("CONFIG_MODVERSIONS=y", "CONFIG_BASIC_MODVERSIONS=y",
                     "# CONFIG_MODULE_FORCE_LOAD is not set", 'CONFIG_EXTRA_FIRMWARE=""',
                     "# CONFIG_FW_LOADER_USER_HELPER_FALLBACK is not set"):
            require(item in config, f"missing {item}")
    expected = {"dev", "sys", "proc", "modules", "init"} | {"modules/" + name for name in modules}
    require(expected == {str(p.relative_to(root)) for p in root.rglob("*")}, "unexpected RAM files")
    require(not root.is_symlink() and not any(p.is_symlink() for p in root.rglob("*")), "symlink")
    for name in modules:
        require((root / "modules" / name).read_bytes() ==
                smoke_stage.module_source(dist, out, name).read_bytes(), f"module mismatch {name}")
    # Reject stale or substituted userspace even if the staged checksums were refreshed.
    flags = transfer.flags(out) if packet else ("-I", str(out))
    smoke_stage.android_cc.build(HERE / "smoke_init.c", work / "init", cflags=flags)
    require((work / "init").read_bytes() == (root / "init").read_bytes(), "different init or NDK")
    with gzip.open(out / "initramfs.cpio.gz") as stream:
        check_archive.audit(stream, root)
    image_data = smoke_check.validate(out)
    check_embedded_config(image_data, (out / "config").read_bytes())
    del image_data
    data = (out / "boot-ram.img").read_bytes()
    require(sha(data) == sums.split()[0], "boot image changed during validation")
    for variant, status in (("bare", "child=0"), ("extra", "child=0"), ("control", "child=512")):
        text = (out / f"vm-{variant}.log").read_text(errors="replace")
        require(f"HUMMER-SMOKE pid1 {key}" in text and f"HUMMER-SMOKE {status}" in text and
                "HUMMER-SMOKE restart" in text, f"missing VM evidence {variant}")
    image = work / "boot-ram.img"
    image.write_bytes(data)
    image.chmod(0o400)
    print(f"Validated {release} ID {key} modules={len(modules)} SHA256={sha(data)}", flush=True)
    selected = None
    if packet:
        require(packet.is_file() and packet.stat().st_size <= ram_sign.TOTAL + 128 * 1024,
                "invalid signed batch")
        selected = ram_sign.decode(cat, packet.read_bytes())
        print(f"Signed USB batch verified: {len(selected.entries)} modules", flush=True)
    return image, key, release, len(modules), console, selected


def command(*args, timeout=8, errors="strict"):
    # Avoid including a USB serial in exceptions or transcripts.
    try:
        result = subprocess.run(args, check=False, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, timeout=timeout, text=True, errors=errors)
    except subprocess.TimeoutExpired:
        raise ValueError(f"{args[0]} timed out") from None
    require(result.returncode == 0, f"{args[0]} failed (exit {result.returncode})")
    return result.stdout.strip()


def field(port, attr):
    try:
        return (port / attr).read_text().strip()
    except (OSError, UnicodeError):
        return ""


def identity(port):
    return field(port, "idVendor"), field(port, "idProduct")


def locate():
    require(not command("fastboot", "devices"), "disconnect other Fastboot devices")
    serial = command("adb", "-d", "get-serialno")
    require(re.fullmatch("[a-zA-Z0-9._-]{4,64}", serial), "connect one authorized USB phone")
    found = [port for port in USB.iterdir() if identity(port) == ANDROID and field(port, "serial") == serial]
    require(len(found) == 1, "unexpected physical device or port")
    return found[0], serial


def shell(cmd, serial):
    try:
        return command("adb", "-s", serial, "shell", cmd)
    except ValueError as exc:
        raise ValueError(f"{exc} ({cmd})") from None


def service(serial, tx):
    text = shell(f"su -c 'service call {BOOT} {tx}'", serial)
    match = re.fullmatch(r"Result:\s+Parcel\(\s*00000000\s+([0-9a-fA-F]{8})\s+'[^']{8}'\)", text)
    require(match, "unrecognized BootControl response")
    return int(match[1], 16)


def android(port, serial, before=True, console=False, *, abl=DEFAULT_ABL):
    require(identity(port) == ANDROID and field(port, "serial") == serial and
            command("adb", "-d", "get-serialno") == serial, "phone or port changed")
    def read(cmd):
        return shell(cmd, serial)

    props = read("getprop ro.product.model; getprop ro.boot.slot_suffix; getprop sys.boot_completed; uname -r").splitlines()
    require(props[:3] == ["PKR110", "_b", "1"], "unexpected phone, slot or boot state")
    props.append(read("su -c 'cat /sys/firmware/devicetree/base/model'").rstrip("\0"))
    require(len(props) == 5 and props[:3] == ["PKR110", "_b", "1"] and
            props[4] == "Qualcomm Technologies, Inc. Sun MTP,hummer", "unexpected board or boot state")
    require(re.fullmatch(r"6\.6\.118-android15-8[-.\w]+-4k", props[3]), "unrecognized daily kernel")
    require(abl in ABL_B, "unsupported B bootloader")
    if abl == "17.0.0.101":
        require(read("getprop ro.build.version.ota") == "PKR110_11.F.11_2110_202610310143",
                "unexpected ColorOS release for stock ABL")
    require(read("su -c 'sha256sum /dev/block/by-name/abl_b'").split() ==
            [ABL_B[abl], "/dev/block/by-name/abl_b"],
            "unrecognized B bootloader")
    require(service(serial, "16777215") == 1, "unexpected BootControl version")
    require([service(serial, x) for x in ("1", "2", "4", "6 i32 1", "7 i32 1")] == [1, 1, 0, 1, 1],
            "B is not active, successful and bootable, or an OTA is merging")
    if before and console:
        region = read("su -c 'cd /sys/module/ramoops/parameters && "
                      "cat mem_address mem_size console_size pmsg_size record_size ftrace_size'")
        require([int(n, 0) for n in region.split()] == [0x880000000, 0x240000, 0x40000, 0x200000, 0, 0],
                "daily kernel log layout mismatch")
        reserved = read("su -c 'grep -i ^880000000-88023ffff /proc/iomem'")
        require(reserved.strip().lower() == "880000000-88023ffff : reserved",
                "daily console memory reservation not found")
    if before:
        status = read("su -c 'timeout 2 /system/bin/update_engine_client --follow 2>&1"
                       " | grep onStatusUpdate'")
        require(re.findall(r"onStatusUpdate\((\w+)", status) == ["UPDATE_STATUS_IDLE"],
                "update engine not idle")
        level, temp = map(int, read("cmd battery get level; cmd battery get temp").splitlines())
        require(40 < level <= 100 and 50 <= temp < 400, "charge or temperature out of range")
        print(f"Battery {level}% {temp / 10:.1f} C, update engine idle, console check={console}", flush=True)
    print("Daily kernel", props[3], "slot B successful, no merge, ABL matched", abl, flush=True)
    return props[3]


def wait_for(check, seconds, message):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(.2)
    raise ValueError(message)


def identify_fastboot(port, serial):
    rows = command("fastboot", "devices", "-l").splitlines()
    require(len(rows) == 1 and rows[0].split()[:2] == [serial, "fastboot"] and
            identity(port) == BOOTLOADER and field(port, "serial") == serial,
            "not the same single Fastboot device")


def fastboot_check(port, serial, size):
    identify_fastboot(port, serial)
    for key, value in VARS.items():
        rows = command("fastboot", "-s", serial, "getvar", key).splitlines()
        require([row for row in rows if row.startswith(key + ":")] == [f"{key}: {value}"],
                f"unexpected Fastboot {key}")
    out = command("fastboot", "-s", serial, "getvar", "max-download-size")
    sizes = re.findall(r"^max-download-size: (0x[0-9a-fA-F]+|[0-9]+)$", out, re.MULTILINE)
    require(len(sizes) == 1 and size <= int(sizes[0], 0), "bad Fastboot download size")
    identify_fastboot(port, serial)


def result(product, key, release, count):
    match = re.fullmatch(rf"H73-{key} {re.escape(release)} cpu(\d+) 4K ko(\d+)/{count} e(\d+)\.(\d+) "
                         r"T(-?\d+) disk([01])", product)
    require(match, "diagnostic descriptor missing or belongs to a different build")
    cpus, ok, first, error, temp, disk = map(int, match.groups())
    require(0 < cpus <= 8 and ok == count and not (first or error or disk) and -1 <= temp < 90000,
            f"diagnostic reported an error: {product}")


def observe(port, key, release, count, entries):
    start = time.monotonic()
    previous = None
    product = ""
    attempted = False
    failure = "no USB transfer" if entries else None
    while time.monotonic() - start < 95:
        ids = identity(port)
        if ids != previous:
            print(f"{time.monotonic() - start:.2f}s", *ids, flush=True)
            previous = ids
        if ids == PROBE and field(port, "serial") == "H73-" + key:
            label = field(port, "product")
            if label and label != product:
                product = label
                print(product[:126], field(port, "configuration")[:126], flush=True)
            if entries and product and not attempted:
                attempted = True
                try:
                    result(product, key, release, count)
                    fd = transfer.serial(port, key)
                    try:
                        transfer.exchange(transfer.Channel(fd, 38), key, entries)
                    finally:
                        os.close(fd)
                    failure = None
                except (OSError, ValueError, EOFError, RuntimeError, termios.error) as exc:
                    failure = f"{type(exc).__name__}: {exc}"
                    print("Transfer stopped. Waiting for normal restart.", failure, flush=True)
        if ids == ANDROID:
            return product, failure
        time.sleep(.12)
    raise ValueError("no return to ColorOS observed; check the phone before taking further action")


CONSOLE_MARKERS = ("HUMMER-SMOKE ", "msm-dwc3 a600000.ssusb:", "dwc3 a600000.dwc3:",
                   "msm_m31_eusb2_phy 88e3000.hsphy:", "msm-eud 88e0000.qcom,msm-eud:")


def read_console(serial, key):
    # Only return diagnostic lines from the boot containing this run's marker.
    require(re.fullmatch("[a-f0-9]{12}", key), "invalid build ID")
    patterns = "|".join(CONSOLE_MARKERS).replace(".", "[.]")
    cmd = ("su -c 'for f in /sys/fs/pstore/console-ramoops-*; do "
           'test -r "$f" || continue; '
           'grep -aqF "HUMMER-SMOKE ' + key + ' modules=" "$f" || continue; '
           f'grep -aE "{patterns}" "$f" '
           '| grep -vF "HUMMER-SMOKE /modules/" | cut -c1-215 | tail -90; done; exit 0' + "'")
    try:
        text = command("adb", "-s", serial, "shell", cmd, errors="replace")
        lines = ["".join(c if " " <= c <= "~" else "?" for c in s) for s in text.split("\n")]
    except ValueError:
        return False
    if not any(f"HUMMER-SMOKE {key} modules=" in line for line in lines):
        return False
    for line in lines:
        if any(marker in line for marker in CONSOLE_MARKERS):
            print(line[:215], flush=True)
    return True


def run(image, key, release, count, console=False, entries=(), *, abl=DEFAULT_ABL):
    port, serial = locate()
    original = android(port, serial, console=console, abl=abl)
    require(locate() == (port, serial), "device changed before reboot")
    print("Restarting PKR110 in hardware Fastboot", flush=True)
    command("adb", "-s", serial, "reboot", "bootloader", timeout=15)
    wait_for(lambda: identity(port) == BOOTLOADER, 45, "no hardware Fastboot on the same port")
    time.sleep(1)
    identify_fastboot(port, serial)
    try:
        fastboot_check(port, serial, image.stat().st_size)
    except ValueError:
        identify_fastboot(port, serial)
        command("fastboot", "-s", serial, "reboot")
        raise
    print("Fastboot hardware, product sun, same port and unit, unlocked, B successful, no snapshot", flush=True)
    print("Temporary RAM diagnostic only", flush=True)
    try:
        command("fastboot", "-s", serial, "boot", image, timeout=35)
        print("Fastboot accepted the RAM image", flush=True)
    except ValueError:
        if identity(port) == BOOTLOADER:
            identify_fastboot(port, serial)
            command("fastboot", "-s", serial, "reboot")
        raise
    product, failure = observe(port, key, release, count, entries)
    captured = False
    tried = False

    def ready():
        nonlocal captured, tried
        try:
            boot = shell("getprop sys.boot_completed", serial)
            if console and not tried and identity(port) == ANDROID and field(port, "serial") == serial:
                tried = True
                captured = read_console(serial, key)
            return boot == "1"
        except ValueError:
            return False

    wait_for(ready, 110, "Android did not finish booting or ADB was not authorized")
    require(android(port, serial, before=False, abl=abl) == original, "daily kernel changed")
    if console and not captured and not read_console(serial, key):
        print("No matching kernel console survived this restart.")
    print("User 0 CE available:", shell("getprop sys.user.0.ce_available", serial) == "true")
    result(product, key, release, count)
    require(failure is None, failure)
    print("PKR110 RAM kernel and USB enumeration confirmed")


def main():
    os.umask(0o022)
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--dist", type=Path, required=True, help="the same verified release used by build.sh")
    parser.add_argument("--packet", type=Path, help="signed post-USB module batch")
    parser.add_argument("--abl", choices=tuple(ABL_B), default=DEFAULT_ABL,
                        help="installed B-slot bootloader to verify before and after the test")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--preflight", action="store_true", help="check the connected phone without rebooting")
    action.add_argument("--boot", action="store_true", help="reboot the connected PKR110 once for the kernel check")
    parser.add_argument("directory", type=Path, help="output of the isolated RAM build")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        arguments = check_files(args.directory.resolve(strict=True), args.dist.resolve(strict=True),
                                Path(tmp), args.packet)
        if args.preflight:
            android(*locate(), console=arguments[4], abl=args.abl)
        elif args.boot:
            run(*arguments, abl=args.abl)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, EOFError, subprocess.SubprocessError) as exc:
        sys.exit(f"RAM test stopped: {exc}")
