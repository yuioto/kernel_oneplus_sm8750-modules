#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Check the actual arm64 ELF modules, GKI exports and Android load lists."""
import argparse
import gzip
import hashlib
import json
import mmap
import struct
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

import gki_signing

PARTS = ("vendor_boot", "system_dlkm", "vendor_dlkm")
MOUNTS = dict(zip(PARTS, ("/lib/modules/", "/system/lib/modules/", "/vendor/lib/modules/")))
ELF_HEADER = struct.Struct("<16sHHIQQQIHHHHHH")
SECTION = struct.Struct("<IIQQQQIIQQ")
SYMBOL = struct.Struct("<IBBHQQ")
RELA = struct.Struct("<QQq")
BASIC = struct.Struct("<Q56s")
CRC = struct.Struct("<I")
IMAGE_LIMIT = 39 * 1024 * 1024
CHECKSUMS = "SHA256SUMS"


def require(ok, why):
    if not ok:
        raise ValueError(why)


def image_size(path):
    with path.open("rb") as f:
        header = f.read(64)
    require(len(header) == 64 and header[56:60] == b"ARMd", f"{path}: invalid arm64 Image")
    size, flags = struct.unpack_from("<QQ", header, 16)
    require(flags & 7 == 2, f"{path}: expected little-endian 4K pages, flags={flags:#x}")
    require(1024 * 1024 <= path.stat().st_size <= size < IMAGE_LIMIT,
            f"{path}: invalid image_size={size}, file={path.stat().st_size}, ceiling={IMAGE_LIMIT}")
    return size


def check_embedded_config(image_data, config):
    marker = b"IKCFG_ST\x1f\x8b"
    require(image_data.count(marker) == 1, "missing embedded kernel configuration")
    begin = image_data.index(marker) + 8
    end = image_data.find(b"IKCFG_ED", begin)
    require(end > begin and gzip.decompress(image_data[begin:end]) == config,
            "embedded configuration mismatch")


def cstring(blob, offset):
    return blob[offset:blob.index(b"\0", offset)].decode("ascii")


def module_name(name):
    return name.replace("-", "_")


@dataclass
class Module:
    name: str
    vermagic: str
    requires: set
    weak: set
    imports: dict
    exports: dict
    depends: set
    softdeps: list
    of_aliases: tuple = ()
    init_callbacks: tuple = ()


def read_module(path):
    """Resolve kcrctab entries by export-table position, not ELF symbol order."""
    try:
        return parse_module(path.read_bytes())
    except (ValueError, struct.error, KeyError, IndexError) as exc:
        raise ValueError(f"{path}: {exc}") from exc


def init_callbacks(sections, names, symtab, contents):
    """Find arm64 pointer relocations from persistent data into discarded init code."""
    result = []
    targets = {i for i, name in enumerate(names) if name == ".init.text" or name.startswith(".init.text.")}
    if not targets:
        return ()
    symbols = contents(symtab)
    for index, row in enumerate(sections):
        if row[1] != 4 or row[6] != symtab:  # SHT_RELA
            continue
        src = row[7]
        if not sections[src][2] & 2 or not (names[src] in (".rodata", ".data") or
                                            names[src].startswith((".rodata.", ".data."))):
            continue
        require(row[9] == RELA.size, "unexpected ELF relocation width")
        for offset, info, addend in RELA.iter_unpack(contents(index)):
            if info & 0xffffffff != 257:  # R_AARCH64_ABS64
                continue
            _, _, _, dest, value, _ = SYMBOL.unpack_from(symbols, (info >> 32) * SYMBOL.size)
            if dest in targets:
                result.append(f"{names[src]}+{offset:#x} -> {names[dest]}+{value + addend:#x}")
    return tuple(result)


def parse_module(data):
    hdr = ELF_HEADER.unpack_from(data)
    require(hdr[0][:7] == b"\177ELF\2\1\1" and hdr[1:3] == (1, 183),
            "expected arm64 little-endian ELF64 relocatable")
    require(hdr[11] == SECTION.size and 0 < hdr[13] < hdr[12], "bad section table")
    sections = [SECTION.unpack_from(data, hdr[6] + i * SECTION.size) for i in range(hdr[12])]

    def contents(index):
        offset, size = sections[index][4:6]
        require(offset + size <= len(data), f"truncated section {index}")
        return data[offset:offset + size]

    strings = contents(hdr[13])
    names = [cstring(strings, sec[0]) for sec in sections]
    indexes = {name: i for i, name in enumerate(names)}

    def section(name):
        return contents(indexes[name])

    symtab = sections[indexes[".symtab"]]
    require(symtab[9] == SYMBOL.size, "unexpected ELF symbol width")
    strings = contents(symtab[6])
    required, weak, table = set(), set(), defaultdict(list)
    for name, info, _, idx, value, _ in SYMBOL.iter_unpack(section(".symtab")):
        if not idx and name and info >> 4 in (1, 2):
            (weak if info >> 4 == 2 else required).add(cstring(strings, name))
        elif idx < len(names) and names[idx] in ("__ksymtab", "__ksymtab_gpl"):
            sym = cstring(strings, name)
            if sym.startswith("__ksymtab_"):
                table[idx].append((value, sym[len("__ksymtab_"):]))

    callbacks = init_callbacks(sections, names, indexes[".symtab"], contents)
    exports = {}
    for suffix in ("", "_gpl"):
        key = "__ksymtab" + suffix
        if key not in indexes:
            continue
        idx = indexes[key]
        entries = sorted(table[idx])
        crc_table = section("__kcrctab" + suffix)
        require(len(entries) * CRC.size == len(crc_table) and
                len(entries) * 12 == sections[idx][5], f"incomplete {key} or CRCs")
        for i, ((offset, sym), (crc,)) in enumerate(zip(entries, CRC.iter_unpack(crc_table))):
            require(offset == i * 12 and sym not in exports, f"bad export entry {sym}")
            exports[sym] = crc

    imports = {}
    if "__versions" in indexes:
        for crc, raw in BASIC.iter_unpack(section("__versions")):
            sym = cstring(raw, 0)
            require(sym and sym not in imports, f"duplicate or empty __versions entry {sym}")
            imports[sym] = crc
    if "__version_ext_names" in indexes or "__version_ext_crcs" in indexes:
        raw = section("__version_ext_names")
        names = raw.rstrip(b"\0").split(b"\0") if raw else []
        crcs = section("__version_ext_crcs")
        require(len(names) * CRC.size == len(crcs), "extended CRC count mismatch")
        extended = {}
        for name, (crc,) in zip(names, CRC.iter_unpack(crcs)):
            sym = name.decode("ascii")
            require(sym and sym not in extended, f"duplicate extended version {sym}")
            extended[sym] = crc
        for sym, crc in imports.items():
            require(extended.get(sym) == crc, f"basic/extended version mismatch for {sym}")
        imports = extended

    info = defaultdict(list)
    for row in section(".modinfo").split(b"\0"):
        if b"=" in row:
            key, value = row.split(b"=", 1)
            if key in (b"name", b"vermagic", b"depends", b"softdep") or (
                    key == b"alias" and value.startswith(b"of:")):
                info[key].append(value.decode("ascii"))
    require(len(info[b"name"]) == len(info[b"vermagic"]) == 1, "missing or duplicate module identity")
    depends = {module_name(d) for line in info[b"depends"] for d in line.split(",") if d}
    return Module(info[b"name"][0], info[b"vermagic"][0], required, weak,
                  imports, exports, depends, info[b"softdep"], tuple(info[b"alias"]), callbacks)


def kernel_exports(path):
    result = {}
    for line in path.read_text().splitlines():
        crc, name, owner, *_ = line.split()
        if owner == "vmlinux":
            require(name not in result, f"{path}: duplicate vmlinux export {name}")
            result[name] = int(crc, 16)
    require("module_layout" in result, f"{path}: missing vmlinux module_layout")
    return result


def read_modules(paths):
    modules = {}
    for path in paths:
        mod = read_module(path)
        require(module_name(path.stem) == mod.name, f"{path}: ELF name {mod.name} does not match filename")
        require(mod.name not in modules, f"{path}: duplicate module {mod.name}")
        modules[mod.name] = mod
    return modules


def abi_report(kernel, modules, release, check=None):
    """Compare the full dependency graph or the selected consumers of that graph."""
    providers = {name: ("vmlinux", crc) for name, crc in kernel.items()}
    errors = Counter()
    affected = defaultdict(set)
    samples = defaultdict(list)

    def record(kind, mod, detail):
        errors[kind] += 1
        affected[kind].add(mod)
        if len(samples[kind]) < 6:
            samples[kind].append(f"{mod}: {detail}")

    for name, mod in modules.items():
        for symbol, crc in mod.exports.items():
            if symbol in providers:
                record("duplicate_export", name, f"{symbol} already in {providers[symbol][0]}")
            else:
                providers[symbol] = name, crc

    if check is None:
        check = sorted(modules)
    count, compared, optional = 0, 0, 0
    for name in check:
        count += 1
        mod = modules[name]
        if mod.vermagic.split()[0] != release:
            record("kernel_release", name, mod.vermagic)
        deps = set()
        for symbol in sorted(mod.requires | mod.imports.keys() | {"module_layout"}):
            crc = mod.imports.get(symbol)
            if symbol not in providers:
                if symbol in mod.weak and symbol not in mod.requires:
                    optional += 1
                else:
                    record("unresolved", name, symbol)
                continue
            owner, expected = providers[symbol]
            if owner != "vmlinux" and owner != name:
                deps.add(owner)
            if crc is None:
                record("unversioned", name, symbol)
            elif crc != expected:
                record("wrong_crc", name, f"{symbol} requests {crc:#010x}, {owner} has {expected:#010x}")
            else:
                compared += 1

        if deps != mod.depends:
            record("dependency_mismatch", name, sorted(mod.depends ^ deps))

    return {
        "modules": count,
        "verified_imports": compared,
        "absent_optional_weak": optional,
        "kernel_exports": len(kernel),
        "module_exports": len(providers) - len(kernel),
        "errors": dict(errors),
        "affected_modules": {kind: len(group) for kind, group in affected.items()},
        "examples": dict(samples),
    }


def check_abi(dist, modules, release):
    kernel = kernel_exports(dist / "Module.symvers")
    result = abi_report(kernel, modules, release)
    require(not result["errors"], json.dumps(result, indent=2))
    versions = {m.vermagic for m in modules.values()}
    require(len(versions) == 1 and "modversions" in next(iter(versions)).split(), f"mixed module vermagic: {sorted(versions)}")
    result["vermagic"] = versions.pop()
    result["vm_event_states"] = f'{kernel["vm_event_states"]:#010x}'
    return result


def lines(path):
    return [s for line in path.read_text().splitlines()
            if (s := line.split("#", 1)[0].strip())]


def stock_comparison(root, dist, release):
    """Report stock module compatibility separately from a self-contained 7.3 build."""
    kernel = kernel_exports(dist / "Module.symvers")
    boot = root / "vendor_initrd/lib/modules"
    recovery = root / "recovery_initrd/vendor/lib/modules"
    vendor = root / "vendor_dlkm/lib/modules"
    system = dist / "system_dlkm/lib/modules"
    require((root / "recovery/kernel").stat().st_size == 0, "expected a shared recovery kernel")
    pools = [read_modules(sorted(d.glob("*.ko"))) for d in (boot, recovery, vendor, system)]
    require(all(pools), "expected extracted vendor_boot, recovery, vendor_dlkm and built system_dlkm")
    early, extra, late, common = pools
    recovery_list = lines(boot / "modules.load.recovery")
    require(len(recovery_list) == 511, "unexpected PKR110 recovery module list")
    target = sorted({module_name(Path(x).stem) for x in recovery_list})
    require(set(target) <= early.keys(), "missing recovery module file(s)")
    report = {
        "counts": dict(zip(("vendor_boot", "recovery", "vendor_dlkm", "built_system_dlkm"),
                           map(len, pools))),
        "recovery_entries": len(recovery_list),
        "recovery_repeated": {k: v for k, v in Counter(recovery_list).items() if v > 1},
        "recovery_kernel_size": 0,
        "release": release,
        "scenarios": {},
    }
    # Keep ramdisk and vendor copies separate when they have different builds.
    for name, primary, secondary, include_system, consumers in (
            ("recovery_load", early, extra, False, target),
            ("recovery_ramdisk", extra, early, True, None),
            ("vendor_boot", early, late, True, None),
            ("vendor_dlkm", late, early, True, None)):
        visible = dict(common) if include_system else {}
        shadowed = set(visible) & (primary.keys() | secondary.keys())
        visible.update(secondary)
        visible.update(primary)
        summary = abi_report(kernel, visible, release, consumers or sorted(primary))
        summary["shadowed_system_modules"] = sorted(shadowed)
        report["scenarios"][name] = summary
    return report


def soft_edges(mod):
    for line in mod.softdeps:
        kind = None
        for token in line.replace(":", ": ").split():
            if token in ("pre:", "post:"):
                kind = token
            else:
                require(kind and ":" not in token, f"{mod.name}: malformed softdep {line}")
                yield kind, module_name(token)


def local_softdeps(modules, own):
    """Android matches canonical owner names and expects a space after pre:/post:."""
    for name in sorted(own):
        for kind, target in soft_edges(modules[name]):
            if target in own:
                yield f"softdep {name} {kind} {target}"


def dependencies(modules):
    """Hard dependencies plus soft ordering constraints for drivers present on this board."""
    graph = {name: mod.depends.copy() for name, mod in modules.items()}
    for name, mod in modules.items():
        for kind, other in soft_edges(mod):
            if other in modules:
                before, after = (other, name) if kind == "pre:" else (name, other)
                graph[after].add(before)
    return graph


def closure(modules, name):
    deps = set()
    todo = list(modules[name].depends)
    while todo:
        dep = todo.pop()
        if dep not in deps:
            require(dep in modules, f"{name}: missing dependency {dep}")
            deps.add(dep)
            todo.extend(modules[dep].depends)
    return deps


THERMAL_BINDINGS = {
    "vendor_boot": {
        "nvmem_qcom_spmi_sdam": ("qcom,spmi-sdam",),
        "qcom_spmi_adc5_gen3": ("qcom,spmi-adc5-gen3",),
        "qti_glink_adc": ("qcom,glink-adc",),
        "qcom_spmi_temp_alarm": ("qcom,spmi-temp-alarm",),
        "qcom_tsens": ("qcom,tsens-v2",),
        "qcom_cpufreq_thermal": ("qcom,cpufreq-thermal",),
        "cpu_hotplug": ("qcom,cpu-hotplug",),
        "thermal_pause": ("qcom,thermal-pause",),
    },
    "vendor_dlkm": {
        "qti_userspace_cdev": ("qcom,userspace-cooling-devices",),
        "ddr_cdev": ("qcom,ddr-cooling-device",),
        "qti_cpufreq_cdev": ("qcom,cpufreq-cdev",),
        "qti_devfreq_cdev": ("qcom,devfreq-cdev",),
        "qti_qmi_cdev": ("qcom,qmi-cooling-devices",),
        "qti_qmi_sensor_v2": ("qcom,qmi-sensors",),
    },
}


def check_of_modules(directory, modules, loaded, bindings, label):
    aliases = {tuple(row.split()) for row in lines(directory / "modules.alias")}
    for name, compatibles in bindings.items():
        require(name in loaded and name in modules, f"missing {label} {name}")
        module = modules[name]
        require(not module.init_callbacks, f"{name}: persistent callbacks into init text {module.init_callbacks}")
        for compatible in compatibles:
            alias = "of:N*T*C" + compatible
            require(alias in module.of_aliases, f"{name}: missing OF binding {compatible}")
            require(("alias", alias, name) in aliases, f"unindexed {name} binding {compatible}")


def check_bcl_modules(directory, modules, loaded):
    check_of_modules(directory, modules, loaded, {
        "bcl_pmic5": ("qcom,bcl-v5", "qcom,pm8550-bcl-v5"),
        "bcl_soc": ("qcom,msm-bcl-soc",),
    }, "early battery monitor")


def check_thermal_modules(directory, part, modules, loaded):
    if part in THERMAL_BINDINGS:
        check_of_modules(directory, modules, loaded, THERMAL_BINDINGS[part], f"{part} thermal module")


def check_load_lists(dist, modules):
    graph = dependencies(modules)
    paths, owners, loaded = {}, {}, {}
    counts = {}
    for part in PARTS:
        directory = dist / part / "lib/modules"
        files = {p.name for p in directory.glob("*.ko")}
        order = lines(directory / "modules.order")
        require(files and len(files) == len(order) and files == set(order),
                f"{part}: modules.order and installed files differ")
        for filename in order:
            name = module_name(Path(filename).stem)
            paths[name] = MOUNTS[part] + filename
            owners[name] = part
        blocked = set()
        for line in lines(directory / "modules.blocklist"):
            command, name = line.split()
            require(command == "blocklist", f"{part}: bad blocklist line {line}")
            blocked.add(module_name(name))
        load = lines(directory / "modules.load")
        require(load == lines(dist / part / "modules.load"), f"{part}: inconsistent load list copies")
        require(load == [f for f in order if module_name(Path(f).stem) not in blocked],
                f"{part}: load list differs from unblocked module order")
        for filename in load:
            name = module_name(Path(filename).stem)
            missing = graph[name] - loaded.keys()
            require(not missing, f"{part}/{filename}: loaded before {sorted(missing)}")
            loaded[name] = len(loaded)
        if part == "vendor_boot":
            check_bcl_modules(directory, modules, loaded)
        check_thermal_modules(directory, part, modules, {module_name(Path(f).stem) for f in load})
        counts[part] = {"installed": len(order), "load": len(load)}

    require(loaded.get("qcom_gki_compat") == 0, "qcom-gki-compat must be first")
    require(owners.get("gpio_shared_proxy") == "vendor_boot", "shared GPIO proxy required at stage 1")
    for consumer in ("msm_drm", "oplus_bsp_synaptics_tcm2", "oplus_chg_v2"):
        require(owners.get(consumer) == "vendor_boot" and
                loaded.get("gpio_shared_proxy", len(loaded)) < loaded.get(consumer, -1),
                f"load gpio-shared-proxy before {consumer} in vendor_boot")
    for governor in ("governor_msm_adreno_tz", "governor_gpubw_mon"):
        require(loaded.get(governor, len(loaded)) < loaded.get("msm_kgsl", -1),
                f"missing or late GPU governor {governor}")

    for part in PARTS:
        directory = dist / part / "lib/modules"
        own = {name for name, owner in owners.items() if owner == part}
        seen = set()
        for line in lines(directory / "modules.dep"):
            path, rest = line.split(":", 1)
            name = module_name(Path(path).stem)
            require(name in own and paths[name] == path and name not in seen,
                    f"{part}: bad modules.dep entry {path}")
            seen.add(name)
            # Separate modprobe invocations have separate dependency maps.
            required = closure(modules, name)
            for dep in required - own:
                require(dep in loaded and PARTS.index(owners[dep]) < PARTS.index(part),
                        f"{part}: no earlier provider for {name} -> {dep}")
            expected = {paths[dep] for dep in required & own}
            require(set(rest.split()) == expected and len(rest.split()) == len(expected),
                    f"{part}: bad dependency paths for {name}")
        require(own == seen, f"{part}: missing modules.dep entries {sorted(own - seen)}")
        require(lines(directory / "modules.softdep") == list(local_softdeps(modules, own)),
                f"{part}: invalid local modules.softdep")
        for line in lines(directory / "modules.alias"):
            name = module_name(line.split()[-1])
            require(name in own, f"{part}: foreign modules.alias entry {name}")
    return counts


def checksums(dist):
    rows = []
    for path in sorted(dist.rglob("*")):
        require(not path.is_symlink(), f"unexpected symlink {path}")
        if not path.is_file() or path == dist / CHECKSUMS:
            continue
        digest = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                digest.update(chunk)
        rows.append(f"{digest.hexdigest()}  {path.relative_to(dist)}\n")
    return "".join(rows)


def check_dt_images(dist):
    def read_fdt(name):
        blob = (dist / "dtbs" / name).read_bytes()
        require(len(blob) >= 40 and struct.unpack_from(">II", blob) == (0xd00dfeed, len(blob)),
                f"bad FDT size or magic: {name}")
        return blob

    bases = read_fdt("sun-soc.dtb") + read_fdt("sun-v2-soc.dtb")
    require((dist / "dtb.img").read_bytes() == bases, "dtb.img does not match both SoC DTBs")
    dtbo = (dist / "dtbo.img").read_bytes()
    require(len(dtbo) >= 96 and struct.unpack_from(">8I", dtbo) ==
            (0xd7b7ab1e, len(dtbo), 32, 32, 2, 32, 4096, 0),
            "expected Android DTBO v0 table with two 4K entries")
    cursor = 96
    for index, board in enumerate(("T0", "evb")):
        size, start = struct.unpack_from(">II", dtbo, 32 + index * 32)
        blob = read_fdt(f"hummer-24811-{board}.dtbo")
        require(start == cursor and size == len(blob) and dtbo[start:start + size] == blob,
                f"dtbo.img does not match {board} overlay")
        cursor += size
    require(cursor == len(dtbo), "unexpected trailing DTBO data")


def verify(dist):
    size = image_size(dist / "Image")
    check_dt_images(dist)
    release = (dist / "kernel.release").read_text().strip()
    require(release.startswith("7.3."), f"unexpected release {release}")
    with (dist / "Image").open("rb") as image, mmap.mmap(image.fileno(), 0, access=mmap.ACCESS_READ) as rom:
        require(rom.find(f"Linux version {release} ".encode()) >= 0,
                f"Image banner does not match {release}")
    modules = read_modules(sorted(dist.glob("*/lib/modules/*.ko")))
    report = check_abi(dist, modules, release)
    report["signed_gki_modules"] = gki_signing.verify(dist)
    report["image_size"] = size
    report["partitions"] = check_load_lists(dist, modules)
    require(checksums(dist) == (dist / CHECKSUMS).read_text(), "dist file checksums changed")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist", type=Path)
    parser.add_argument("--stock-root", type=Path, help="also compare an extracted PKR110 OTA")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    report = verify(args.dist)
    success = True
    if args.stock_root:
        release = (args.dist / "kernel.release").read_text().strip()
        stock = stock_comparison(args.stock_root, args.dist, release)
        report["stock"] = stock
        success = all(not (s["errors"] or s["shadowed_system_modules"])
                      for s in stock["scenarios"].values())
    result = json.dumps(report, indent=2, sort_keys=True)
    if args.report:
        args.report.write_text(result + "\n")
    print(result)
    if not success:
        sys.exit("Incompatible stock modules: do not mix this kernel with stock partitions")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, IndexError) as exc:
        sys.exit(f"Module check failed: {exc}")
