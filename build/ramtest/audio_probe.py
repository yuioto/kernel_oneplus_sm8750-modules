# SPDX-License-Identifier: GPL-2.0-only
"""Prepare the Hummer audio plug-in check for an isolated QEMU guest."""
import re
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

from ramtest import android_cc

XML = "etc/audio/vendor_audio_interfaces.xml"
PARTS = ("vendor", "odm")
LIBRARY = re.compile(r"(?:(?:/odm|/vendor)/lib64/(?:hw/)?)?[A-Za-z0-9_][-A-Za-z0-9_+.@]*\.so")
METHOD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def interfaces(data):
    if not 0 < len(data) <= 65536 or b"\x00" in data or b"<!DOCTYPE" in data:
        raise ValueError("invalid size or DTD in audio XML")
    try:
        entries = ET.fromstring(data)
    except (ET.ParseError, LookupError, ValueError) as error:
        raise ValueError(f"invalid audio XML: {error}") from error
    if entries.tag != "libraries" or not 0 < len(entries) <= 64:
        raise ValueError("expected between 1 and 64 vendor audio libraries")
    libraries = {}
    for item in entries:
        lib, method = item.get("libraryName", ""), item.get("method", "")
        if (item.tag != "library" or len(item) or not LIBRARY.fullmatch(lib)
                or not METHOD.fullmatch(method) or lib in libraries):
            raise ValueError(f"invalid or repeated audio plug-in: {lib!r} {method!r}")
        libraries[lib] = method
    return libraries


def build(args, work, target):
    xml = target / "VENDOR" / XML
    if not xml.is_file():
        raise ValueError(f"expected target_files XML: {xml}")
    with xml.open("rb") as stream:
        data = stream.read(65537)
    libs = interfaces(data)
    source = Path(__file__).with_name("audio_probe.c")
    with (work / "interfaces.h").open("w", encoding="ascii") as header:
        print("static const unsigned char manifest[] = {", file=header)
        for pos in range(0, len(data), 32):
            print(",".join(map(str, data[pos:pos + 32])) + ",", file=header)
        print("};\nstatic const struct plugin plugins[] = {", file=header)
        for lib, method in libs.items():
            print(f'{{"{lib}", "{method}"}},', file=header)
        print("};", file=header)
    cmd = android_cc.compiler(args.ndk, args.prebuilts)
    subprocess.run([*cmd, "-fuse-ld=lld", "-fPIE", "-pie", "-O2", "-Wall", "-Wextra", "-Werror",
                    "-I", work, "-s", source, "-ldl", "-o", work / "audio"], check=True, timeout=60)
    return libs


def expected(libs):
    return {f"PKR110_VM audio={lib} entry={method}" for lib, method in libs.items()} | {
        f"PKR110_VM audio uid=65534 plugins={len(libs)} oprec=ok",
        "PKR110_VM audio service libraries resolved",
    }
