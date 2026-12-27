# SPDX-License-Identifier: GPL-2.0-only
"""Validate Hummer Composer3 inputs and the guest's isolated linker listing."""
import re
from xml.etree import ElementTree as ET

SERVICE = "vendor.qti.hardware.display.composer"
BINARY = f"bin/hw/{SERVICE}-service"
RC = f"etc/init/{SERVICE}-service.rc"
XML = f"etc/vintf/manifest/{SERVICE}-service3_v3.xml"
BEGIN = "PKR110_VM composer verified=rc,xml,elf aidl=3"
END = "PKR110_VM composer dependencies resolved"
PROVIDERS = {
    "android.hardware.graphics.composer3-V3-ndk.so": "/vendor/lib64",
    "libsdmcore.so": "/vendor/lib64",
    "libgralloc.qti.so": "/vendor/lib64",
    "libdisplayconfig.qti.so": "/vendor/lib64",
    "libbinder_ndk.so": "/system/lib64",
    "libEGL.so": "/system/lib64",
}


def read_input(target, name, limit):
    path = target / "VENDOR" / name
    if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(target.resolve()):
        raise ValueError(f"expected Composer file under target_files: {path}")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if not 0 < len(data) <= limit:
        raise ValueError(f"unexpected Composer file size: {name}")
    return data


def prepare(target, work):
    rc = read_input(target, RC, 65536)
    xml = read_input(target, XML, 65536)
    elf = read_input(target, BINARY, 4 << 20)
    services = [line.split() for line in rc.decode().splitlines() if line.split()[:1] == ["service"]]
    if services != [["service", SERVICE, "/vendor/" + BINARY]]:
        raise ValueError("unexpected Hummer Composer init service")
    if b"\0" in xml or b"<!DOCTYPE" in xml:
        raise ValueError("invalid Composer XML encoding or DTD")
    try:
        root = ET.fromstring(xml)
    except (ET.ParseError, LookupError, ValueError) as error:
        raise ValueError(f"invalid Composer XML: {error}") from error
    hals = [hal for hal in root.findall("hal")
            if (hal.findtext("name") or "").strip() == "android.hardware.graphics.composer3"]
    if (root.tag != "manifest" or root.get("type") != "device" or len(hals) != 1
            or hals[0].get("format") != "aidl" or hals[0].get("override") == "true"
            or [v.text and v.text.strip() for v in hals[0].findall("version")] != ["3"]
            or [v.text and v.text.strip() for v in hals[0].findall("fqname")] != ["IComposer/default"]):
        raise ValueError("expected Hummer Composer3 v3 IComposer/default declaration")
    if (len(elf) < 64 or elf[:6] != b"\x7fELF\x02\x01" or elf[16:20] != b"\x03\0\xb7\0"
            or not any(elf[24:32])):
        raise ValueError("expected a little-endian ARM64 Composer PIE")
    entries = []
    for name, data in (("composer.rc", rc), ("composer.xml", xml), ("composer.elf", elf)):
        (work / name).write_bytes(data)
        entries.append(f"file /{name} {name} 444 0 0")
    return entries


def verify_listing(lines):
    if lines.count(BEGIN) != 1 or lines.count(END) != 1 or lines.index(BEGIN) >= lines.index(END):
        raise ValueError("missing, repeated or out-of-order Composer records")
    observed = {}
    for row in lines[lines.index(BEGIN) + 1:lines.index(END)]:
        entry = re.fullmatch(r"\s*(\S+)\s+=>\s+(\S+)\s+\([^)]+\)\s*", row)
        if not entry:
            continue
        name, path = entry.groups()
        if name in PROVIDERS:
            if name in observed or path != f"{PROVIDERS[name]}/{name}":
                raise ValueError(f"unexpected Composer provider: {name} => {path}")
            observed[name] = path
    if missing := PROVIDERS.keys() - observed.keys():
        raise ValueError(f"missing Composer dependencies: {sorted(missing)}")
    return observed
