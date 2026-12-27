#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Assemble a complete, checked Android three-partition kernel distribution."""
import argparse
import ast
import ctypes
import fcntl
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import gki_signing
from verify_dist import (
    CHECKSUMS,
    MOUNTS,
    PARTS,
    checksums,
    dependencies,
    image_size,
    lines,
    local_softdeps,
    module_name,
    read_modules,
    require,
    verify,
)

BASE = Path(__file__).resolve().parent
SYSTEM_BLOCKLIST = (
    "can-bcm", "can-gw", "can-raw", "kheaders", "ptp_kvm", "coresight",
    "coresight-etm4x", "coresight-funnel", "coresight-replicator",
    "coresight-trbe", "vcpu_stall_detector", "cctrng", "wonder",
)


def module_paths(directory):
    items = lines(directory / "modules.order")
    require(items, f"{directory}: empty modules.order")
    for entry in items:
        path = Path(entry)
        require(not path.is_absolute() and ".." not in path.parts and path.suffix in (".o", ".ko"),
                f"{directory}: invalid modules.order entry {entry}")
        yield directory / path.with_suffix(".ko")


def gki_paths(ksrc, kout):
    bzl = (ksrc / "bazel/modules_private.bzl").read_text()
    built = set(module_paths(kout))
    keys = ["COMMON", "ARM64"]
    if "CONFIG_RUST=y" in lines(kout / ".config"):
        keys.append("RUST")
    for key in keys:
        match = re.search(rf"^_{key}_GKI_MODULES_LIST\s*=\s*(\[.*?^\])", bzl, re.MULTILINE | re.DOTALL)
        require(match, f"ACK module declaration missing: {key}")
        for rel in ast.literal_eval(match.group(1)):
            path = kout / rel
            require(path in built, f"ACK module missing from modules.order: {rel}")
            yield path


def collect(ksrc, kout, mout):
    sources = {}
    system = set()

    def add(path):
        name = module_name(path.stem)
        require(name not in sources, f"duplicate module {path} and {sources.get(name)}")
        require(path.is_file() and not path.is_symlink(), f"missing module {path}")
        sources[name] = path
        return name

    for path in gki_paths(ksrc, kout):
        system.add(add(path))
    stages = lines(BASE / "modules.stages")
    require(len(stages) == len(set(stages)) == 32, "expected 32 distinct OOT stages")
    for stage in stages:
        for path in module_paths(mout / stage):
            add(path)
    return sources, system


def check_exports(kout, mout, modules):
    expected = {n: {} for n in modules}
    tables = [kout / "Module.symvers"]
    tables.extend(mout / stage / "Module.symvers" for stage in lines(BASE / "modules.stages"))
    for table in tables:
        for line in table.read_text().splitlines():
            crc, symbol, owner, *_ = line.split()
            name = module_name(Path(owner).name)
            if name in modules:
                require(symbol not in expected[name], f"duplicate export {symbol} in {table}")
                expected[name][symbol] = int(crc, 16)
    for name, exports in expected.items():
        require(exports == modules[name].exports, f"{name}: ELF exports disagree with Module.symvers")


def partition(sources, system, modules, seeds):
    graph = dependencies(modules)
    names = {p.name: n for n, p in sources.items()}
    require(len(seeds) == len(set(seeds)), "duplicate vendor_boot seed")
    require(set(seeds) <= names.keys(), f"missing vendor_boot seeds: {sorted(set(seeds) - names.keys())}")
    selected = [names[seed] for seed in seeds]
    require(selected and selected[0] == "qcom_gki_compat", "missing first-stage compatibility shim")
    rank = {s: i for i, s in enumerate(selected)}

    def priority(n):
        return rank.get(n, len(rank)), sources[n].name

    visited, active = set(), set()

    def ordered(entries):
        order = []

        def visit(name):
            if name in visited:
                return
            require(name not in active, f"module dependency cycle at {name}")
            active.add(name)
            for dep in sorted(graph[name], key=priority):
                visit(dep)
            active.remove(name)
            visited.add(name)
            order.append(name)

        for name in sorted(entries, key=priority):
            visit(name)
        return order

    boot = ordered(selected)
    promoted = system.intersection(boot)
    require(promoted == {"gpio_shared_proxy"}, f"unexpected early GKI dependencies: {promoted}")
    common = ordered(system)
    require(set(common) <= system, "a system_dlkm module requires an OOT driver")
    late = ordered(sources)
    return dict(zip(PARTS, (boot, common, late)))


def write_lines(path, rows):
    path.write_text("".join(row + "\n" for row in rows))


def depmod_paths(root, installed):
    dep = {}
    for line in lines(root / "modules.dep"):
        name, rest = line.split(":", 1)
        require(name in installed and name not in dep, f"unexpected depmod entry {name}")
        dep[name] = [installed[p] for p in rest.split()]
    require(dep.keys() == installed.keys(), "depmod did not cover the staged modules")
    return dep


def install_modules(dist, stage, sources, order, modules):
    installed = {sources[n].name: MOUNTS[part] + sources[n].name
                 for part in PARTS for n in order[part]}
    dep = depmod_paths(stage, installed)
    aliases = lines(stage / "modules.alias")
    for part in PARTS:
        target = dist / part / "lib/modules"
        target.mkdir(parents=True)
        own = set(order[part])
        files = [sources[name].name for name in order[part]]
        blocked = [name for name in SYSTEM_BLOCKLIST if part == "system_dlkm" and module_name(name) in own]
        skip = {module_name(name) for name in blocked}
        load = [f for f in files if module_name(Path(f).stem) not in skip]
        for filename in files:
            os.replace(stage / filename, target / filename)
        write_lines(target / "modules.load", load)
        write_lines(target / "modules.order", files)
        write_lines(target / "modules.blocklist", (f"blocklist {n}" for n in blocked))
        # Providers loaded by earlier Android phases have no entry in this modprobe process.
        local = {installed[f] for f in files}
        write_lines(target / "modules.dep",
                    (f"{installed[f]}: {' '.join(d for d in dep[f] if d in local)}".rstrip() for f in files))
        write_lines(target / "modules.alias", (a for a in aliases if module_name(a.split()[-1]) in own))
        write_lines(target / "modules.softdep", local_softdeps(modules, own))
        write_lines(dist / part / "modules.load", load)


def assemble(args, dist, staging):
    image = args.kout / "arch/arm64/boot/Image"
    image_size(image)
    dt = args.dtbout / "merged"
    release_file = args.kout / "include/config/kernel.release"
    release = release_file.read_text().strip()
    require(re.fullmatch(r"7\.3\.[a-zA-Z0-9._+-]+", release), f"invalid kernel release: {release}")
    sources, system = collect(args.ksrc, args.kout, args.mout)
    print(f"Staging {release}, {len(system)} GKI and {len(sources) - len(system)} OOT modules")

    dist.mkdir()
    (dist / "dtbs").mkdir()
    for path in (image, args.kout / "Module.symvers", args.kout / "System.map",
                 release_file, dt / "dtb.img", dt / "dtbo.img", BASE / "BoardConfigKernel.mk"):
        shutil.copy2(path, dist)
    for name in ("sun-soc.dtb", "sun-v2-soc.dtb", "hummer-24811-T0.dtbo", "hummer-24811-evb.dtbo"):
        shutil.copy2(dt / name, dist / "dtbs")

    stage = staging / "lib/modules" / release
    stage.mkdir(parents=True)
    # Operate only on fresh copies, including when input files share hard links.
    for path in sources.values():
        shutil.copy2(path, stage / path.name)
    subprocess.run([args.strip, "--strip-debug", *[str(stage / p.name) for p in sources.values()]],
                   check=True)
    gki_signing.sign(args.kout, dist, (stage / sources[n].name for n in sorted(system)))
    modules = read_modules(sorted(stage.glob("*.ko")))
    check_exports(args.kout, args.mout, modules)
    order = partition(sources, system, modules, lines(BASE / "modules.list.vendor_boot"))
    write_lines(stage / "modules.order", (sources[n].name for part in PARTS for n in order[part]))
    for name in ("modules.builtin", "modules.builtin.modinfo"):
        shutil.copy2(args.kout / name, stage)
    subprocess.run([args.depmod, "-a", "-e", "-b", str(staging), "-F", str(dist / "System.map"),
                    release], check=True)
    install_modules(dist, stage, sources, order, modules)
    (dist / CHECKSUMS).write_text(checksums(dist))
    return verify(dist)


def check_destination(path):
    require(path.name not in ("", ".", "..") and not path.is_symlink(), f"unsafe DIST: {path}")
    if not path.exists():
        return
    require(path.is_dir() and not path.is_mount(), f"invalid DIST: {path}")
    known = {"BoardConfigKernel.mk", "Image", "Module.symvers", "System.map", "dtb.img",
             "dtbo.img", "dtbs", "kernel.release", gki_signing.CERTIFICATE, CHECKSUMS, *PARTS}
    entries = {p.name for p in path.iterdir()}
    if entries:
        require({"Image", "Module.symvers", *PARTS} <= entries <= known,
                f"refusing to replace unrelated files in {path}")
        for child in path.rglob("*"):
            require(not child.is_symlink(), f"unexpected link in DIST: {child}")
            if not child.is_file():
                continue
            rel = child.relative_to(path)
            if len(rel.parts) == 1:
                continue
            if rel.parts[0] == "dtbs":
                require(child.suffix in (".dtb", ".dtbo"), f"unrelated file: {child}")
            else:
                require(rel.parts[0] in PARTS and (child.suffix == ".ko" or child.name in {
                    "modules.load", "modules.dep", "modules.order", "modules.blocklist",
                    "modules.alias", "modules.softdep"}), f"unrelated file: {child}")


def publish(staged, target):
    # Both directories are on the same filesystem. Never expose a partial distribution.
    if not target.exists():
        staged.rename(target)
        return
    libc = ctypes.CDLL(None, use_errno=True)
    require(hasattr(libc, "renameat2"), "atomic replacement of an existing DIST requires renameat2")
    exchange = libc.renameat2
    exchange.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    exchange.restype = ctypes.c_int
    if exchange(-100, os.fsencode(staged), -100, os.fsencode(target), 2):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("ksrc", "kout", "mout", "dtbout", "dist"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--strip", required=True)
    parser.add_argument("--depmod", required=True)
    args = parser.parse_args()
    os.umask(0o022)
    target = args.dist.absolute()
    require(target.name and not target.is_symlink(), f"invalid DIST: {target}")
    for source in (args.ksrc, args.kout, args.mout, args.dtbout, BASE):
        require(target.resolve() not in (source.resolve(), *source.resolve().parents),
                f"DIST contains a source directory: {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with (target.parent / f".{target.name}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        check_destination(target)
        with tempfile.TemporaryDirectory(prefix=f".{target.name}.", dir=target.parent) as root:
            candidate = Path(root) / "dist"
            report = assemble(args, candidate, Path(root) / "staging")
            publish(candidate, target)
    print(f"Published {target}, {report['modules']} modules, {report['verified_imports']} CRCs")
    print(report["partitions"])


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, IndexError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Packaging failed: {exc}")
