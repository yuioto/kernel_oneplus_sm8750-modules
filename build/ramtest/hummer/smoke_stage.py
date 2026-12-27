#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Assemble the fixed, built-in smoke test files from one verified module release."""
import hashlib
import os
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
import verify_dist
from ramtest import android_cc, make_stage0
from ramtest.hummer import ram_sign, smoke_check, transfer


def module_source(dist, out, name):
    if name == "hummer_console.ko":
        return out / "console" / name
    return dist / "vendor_boot/lib/modules" / name


def recipe(dist, out, console=False, stream=False):
    verify_dist.verify(dist)
    modules = verify_dist.read_modules(sorted(dist.glob("*/lib/modules/*.ko")))
    graph = verify_dist.dependencies(modules)
    load = verify_dist.lines(dist / "vendor_boot/lib/modules/modules.load")
    allow = verify_dist.lines(HERE / "smoke.list")
    ordered = make_stage0.stage0(load, graph, allow)
    required = {"camcc-sun.ko", "dispcc-sun.ko", "qnoc-sun.ko",
                "wcd_usbss_i2c.ko", "qcom_cpucp.ko", "dwc3-msm.ko"}
    if ordered != allow or not required <= set(ordered):
        raise ValueError("unexpected module order or missing early providers")
    release = (dist / "kernel.release").read_text().strip()
    if not re.fullmatch(r"7\.3(?:\.\d+)?-4k-g[0-9a-f]{12,40}", release):
        raise ValueError("wrong ACK release")
    digest = hashlib.sha256((dist / "SHA256SUMS").read_bytes())
    digest.update(smoke_check.EXPECTED.encode("ascii") + b"\0")
    digest.update((HERE / "smoke.list").read_bytes())
    digest.update((HERE / "smoke_init.c").read_bytes())
    cat = None
    if stream:
        verify_dist.require(not console, "USB stream and console are separate diagnostics")
        pub = out / "verify.pem"
        cat = ram_sign.catalog(dist, ordered, modules, release, ram_sign.public_key(pub.read_bytes()))
        digest.update((HERE / "transfer.h").read_bytes())
        digest.update((HERE / "ram_crypto.h").read_bytes())
        table = ram_sign.header(cat)
        digest.update(table.encode("ascii"))
        cat.context = digest.digest()
    if console:
        for file in ("Kbuild", "hummer_console.c"):
            original = (HERE / "console" / file).read_bytes()
            verify_dist.require(original == (out / "console" / file).read_bytes(),
                                "outdated RAM console source")
            digest.update(original)
        name = "hummer_console.ko"
        path = module_source(dist, out, name)
        verify_dist.check_abi(dist, verify_dist.read_modules([path]), release)
        digest.update(path.read_bytes())
        ordered.remove("qcom_dynamic_ramoops.ko")
        ordered.insert(0, name)
    key = digest.hexdigest()[:12]
    paths = []
    for f in ordered:
        if not re.fullmatch(r"[-.a-zA-Z0-9_]+\.ko", f):
            raise ValueError(f)
        paths.append(f'    "/modules/{f}",')
    header = (f'#define SMOKE_RELEASE "{release}"\n#define SMOKE_ID "{key}"\n'
              'static const char *const modules[] = {\n' + "\n".join(paths) + "\n};\n")
    if stream:
        header += "#define SMOKE_STREAM 1\n" + table
        header += "static const unsigned char context[] = " + ram_sign.c_bytes(cat.context) + ";\n"
    return key, release, ordered, header, cat


def prepare(dist, out, console=False, stream=False):
    if stream:
        from cryptography.hazmat.primitives import serialization as ser
        verify_dist.require(os.environ.get("HUMMER_VERIFY_KEY"), "set HUMMER_VERIFY_KEY")
        pub = ram_sign.public_key(Path(os.environ["HUMMER_VERIFY_KEY"]).read_bytes())
        (out / "verify.pem").write_bytes(pub.public_bytes(ser.Encoding.PEM,
                                                         ser.PublicFormat.SubjectPublicKeyInfo))
    key, release, ordered, header, cat = recipe(dist, out, console, stream)
    root = out / "root"
    root.mkdir()
    for subdir in ("dev", "sys", "proc", "modules"):
        (root / subdir).mkdir()
    for f in ordered:
        shutil.copyfile(module_source(dist, out, f), root / "modules" / f)
    (out / "smoke_modules.h").write_text(header)
    flags = transfer.flags(out) if stream else ("-I", str(out))
    android_cc.build(HERE / "smoke_init.c", root / "init", cflags=flags)
    print(f"ID {key} ACK {release} modules {len(ordered)}")
    if cat:
        print(f"USB signed batch after boot only: {len(cat.order)} permitted names")


if __name__ == "__main__":
    os.umask(0o022)
    if sys.argv[3:] not in ([], ["--console"], ["--stream"]):
        sys.exit("usage: smoke_stage.py DIST OUTPUT [--console|--stream]")
    prepare(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(),
            sys.argv[3:] == ["--console"], sys.argv[3:] == ["--stream"])
