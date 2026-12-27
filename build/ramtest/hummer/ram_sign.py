#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Build and check a signed RAM-only module batch. This utility never contacts a phone."""
import argparse
import hashlib
import os
import re
import stat
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
import verify_dist as v
from ramtest import audit_platform

PROVIDERS = """deferred-free-helper qcom_stats oplusboot buildvariant oplus_project
gpio-shared-proxy panel_event_notifier drm_display_helper sync_fence ipclite"""
WIRELESS = """mdt_loader msm_geni_serial oplusboot buildvariant oplus_project
rfkill bluetooth btbcm btqca cfg80211 hci_uart smem-mailbox cnss_utils btpower
cnss_plat_ipc_qmi_svc cnss_prealloc pcie-pdc pci-msm-drv mhi wlan_firmware_service
cnss2 cnss_nl gsim rmnet_mem usb_f_gsi ipam qca_cld3_peach_v2"""
SOFTWARE = """6lowpan 8021q mii usbnet aqc111 asix ax88179_178a
slhc ppp_generic bsd_comp btsdio can can-dev cdc-acm cdc_eem cdc_ether cdc_ncm
crc-ccitt usbserial ftdi_sio gnss hidp ieee802154 ieee802154_6lowpan
ieee802154_socket l2tp_core pppox l2tp_ppp libarc4 mac80211
mac802154 macsec nhc_dest nhc_fragment nhc_hop nhc_ipv6 nhc_mobility
nhc_routing nhc_udp ppp_deflate ppp_mppe pps_core pptp ptp r8152 r8153_ecm
rfcomm rtl8150 slcan tcp_bbr tipc tipc_diag vcan wwan zsmalloc
oplus_bsp_tp_notify oplus_ftm_mode oplus_boot_mode oplus_charger_present
qcom-vadc-common oplus_bsp_haptic_feedback snd-soc-hdmi-codec ipanetm
rmnet_ctl rmnet_core rmnet_aps rmnet_offload rmnet_perf rmnet_perf_tether
rmnet_sch rmnet_shs rmnet_wlan btfmcodec btfm_i2s qti_userspace_cdev
governor_gpubw_mon"""
GROUPS = {k: frozenset(v.module_name(x) for x in names.split()) for k, names in
          (("providers", PROVIDERS), ("wireless", WIRELESS), ("software", SOFTWARE))}
ALLOWED = frozenset.union(*GROUPS.values())
GROUPS["all"] = ALLOWED
RADIO = GROUPS["wireless"] - GROUPS["providers"]
LIMIT, TOTAL = 24 << 20, 48 << 20
SIG_LEN = 384
PREFIX = struct.Struct("<5s32sB")
ITEM = struct.Struct("<BI32s")
MAGIC = b"H73S\x01"
require = v.require


@dataclass
class Catalog:
    dist: Path
    paths: dict
    modules: dict
    order: list
    deps: dict
    public: object
    release: str
    hashes: dict
    context: bytes = b""

    def pinned(self, name):
        return self.paths[name].parents[2].name == "system_dlkm" or name == "gpio_shared_proxy"


@dataclass
class Batch:
    manifest: bytes
    entries: list


def new_key(directory):
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric import rsa
    directory.mkdir(mode=0o700)
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    with os.fdopen(os.open(directory / "hummer.pem", os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                           0o600), "wb") as f:
        f.write(key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))
    (directory / "hummer.pub").write_bytes(
        key.public_key().public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo))


def public_key(pem):
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric import rsa
    pub = ser.load_pem_public_key(pem)
    require(isinstance(pub, rsa.RSAPublicKey) and pub.key_size == 3072
            and pub.public_numbers().e == 65537, "expected RSA-3072 public key with e=65537")
    return pub


def private_key(path, pub):
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric import rsa
    st = path.lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o077,
            "use a private file owned by this user (mode 0600)")
    key = ser.load_pem_private_key(path.read_bytes(), None)
    require(isinstance(key, rsa.RSAPrivateKey) and
            key.public_key().public_numbers() == pub.public_numbers(), "signer does not match image")
    return key


def pss():
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    return padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=32), hashes.SHA256()


def verify_signature(pub, signature, data):
    from cryptography.exceptions import InvalidSignature
    try:
        pub.verify(signature, data, *pss())
    except InvalidSignature:
        raise ValueError("invalid batch or module signature") from None


def catalog(dist, base, modules, release, pub):
    graph = v.dependencies(modules)
    seen = {v.module_name(Path(f).stem) for f in base}
    excluded = set(audit_platform.excluded_modules(graph, graph))
    require(ALLOWED <= modules.keys() and not ALLOWED & (seen | excluded), "unexpected hardware scope")
    order, paths, deps = [], {}, {}
    for part in v.PARTS:
        root = dist / part / "lib/modules"
        for f in v.lines(root / "modules.load"):
            name = v.module_name(Path(f).stem)
            if name not in ALLOWED:
                continue
            require(re.fullmatch(r"[-a-z0-9_]+\.ko", f) and name not in paths and
                    not graph[name] - seen, f"unexpected module or ordering for {name}")
            paths[name] = root / f
            deps[name] = graph[name] & ALLOWED
            order.append(name)
            seen.add(name)
    require(set(order) == ALLOWED and len(order) < 256, "unexpected RAM catalog")
    sums = set((dist / "SHA256SUMS").read_text().splitlines())
    hashes = {n: hashlib.sha256(p.read_bytes()).digest() for n, p in paths.items()}
    for n, p in paths.items():
        require(not p.is_symlink() and f"{hashes[n].hex()}  {p.relative_to(dist)}" in sums,
                f"changed baseline module {n}")
    return Catalog(dist, paths, modules, order, deps, pub, release, hashes)


def c_bytes(data):
    return "{" + ",".join(str(b) for b in data) + "}"


def header(cat):
    modulus = cat.public.public_numbers().n.to_bytes(SIG_LEN, "big")
    layout = v.kernel_exports(cat.dist / "Module.symvers")["module_layout"]
    vermagic = cat.modules[cat.order[0]].vermagic
    require(re.fullmatch(r"[a-zA-Z0-9._+ -]+", vermagic), "invalid vermagic")
    lines = [f'#define RAM_VERMAGIC "{vermagic}"', f"#define SIGNATURE_BYTES {SIG_LEN}",
             f"#define RAM_LIMIT {LIMIT}", f"#define RAM_TOTAL {TOTAL}",
             f"#define LAYOUT_CRC {layout:#x}U",
             "static const unsigned char modulus[] = " + c_bytes(modulus) + ";",
             "struct approved { const char *name; unsigned char radio, deps[32], pinned, sha[32]; };",
             "static const struct approved approved[] = {"]
    for name in cat.order:
        bits = sum(1 << cat.order.index(x) for x in cat.deps[name]).to_bytes(32, "little")
        pinned = cat.pinned(name)
        sha = c_bytes(cat.hashes[name]) if pinned else "{0}"
        lines.append(f'    {{"{name}", {int(name in RADIO)}, {c_bytes(bits)}, {int(pinned)}, {sha}}},')
    return "\n".join(lines + ["};", ""])


def select(cat, names):
    wanted = set()
    pending = list(names)
    require(pending and set(pending) <= ALLOWED, "unknown or empty module selection")
    while pending:
        name = pending.pop()
        if name not in wanted:
            wanted.add(name)
            pending.extend(cat.deps[name])
            # Peach shares TLMM 16/18 and PM8550VE GPIO 3 outside the ELF graph.
            if name in ("btpower", "cnss2"):
                pending.append("gpio_shared_proxy")
    return [name for name in cat.order if name in wanted]


def compatible(cat, data):
    mods = cat.modules.copy()
    require(list(data) == select(cat, list(data)), "wrong module order or missing dependency")
    for name, raw in data.items():
        require(0 < len(raw) <= LIMIT, "invalid module size")
        orig = cat.modules[name]
        if hashlib.sha256(raw).digest() == cat.hashes[name]:
            continue
        require(not cat.pinned(name), f"immutable GKI module {name}")
        mod = v.parse_module(raw)
        for field in ("name", "vermagic", "depends", "softdeps", "of_aliases", "exports"):
            require(getattr(mod, field) == getattr(orig, field), f"{name}: changed {field}")
        require(not mod.init_callbacks, f"{name}: retained init callback")
        dangerous = re.compile(r"(?:^|_)(?:blkdev|bsg|filp|ufs|vfs|nvmem|rpmb|qsee|spcom|"
                               r"scm|spss|secure|kernel_write|request_firmware)(?:_|$)")
        require(not any(dangerous.search(s) for s in (mod.requires | mod.imports.keys()) -
                        (orig.requires | orig.imports.keys())), f"{name}: new hardware or I/O import")
        mods[name] = mod
    v.check_abi(cat.dist, mods, cat.release)
    require(sum(map(len, data.values())) <= TOTAL, "batch too large")


def encode(cat, key, data):
    compatible(cat, data)
    require(len(cat.context) == 32, "missing build context")
    raw = PREFIX.pack(MAGIC, cat.context, len(data)) + b"".join(
        ITEM.pack(cat.order.index(n), len(d), hashlib.sha256(d).digest()) for n, d in data.items())
    return raw + key.sign(raw, *pss()) + b"".join(key.sign(d, *pss()) + d for d in data.values())


def decode(cat, packet):
    require(PREFIX.size <= len(packet) <= TOTAL + 128 * 1024, "invalid packet length")
    magic, ctx, count = PREFIX.unpack_from(packet)
    require(magic == MAGIC and ctx == cat.context and 0 < count <= len(cat.order),
            "invalid manifest or different image")
    end = PREFIX.size + count * ITEM.size
    pos = end + SIG_LEN
    verify_signature(cat.public, packet[end:pos], packet[:end])
    entries, data = [], {}
    for idx, size, digest in ITEM.iter_unpack(packet[PREFIX.size:end]):
        require(idx < len(cat.order) and 0 < size <= LIMIT and pos + SIG_LEN + size <= len(packet),
                "invalid module descriptor")
        name = cat.order[idx]
        sig = packet[pos:pos+SIG_LEN]
        raw = packet[pos+SIG_LEN:pos+SIG_LEN+size]
        require(name not in data and hashlib.sha256(raw).digest() == digest, "duplicate or changed module")
        verify_signature(cat.public, sig, raw)
        entries.append((name, sig, raw))
        data[name] = raw
        pos += SIG_LEN + size
    require(pos == len(packet), "extra data after batch")
    compatible(cat, data)
    return Batch(packet[:end + SIG_LEN], entries)


def make(cat, key, names, replacements):
    order = select(cat, names)
    data = {n: cat.paths[n].read_bytes() for n in order}
    require(all(hashlib.sha256(d).digest() == cat.hashes[n] for n, d in data.items()),
            "baseline changed since validation")
    changed = set()
    for path in replacements:
        n = v.module_name(path.stem)
        require(path.suffix == ".ko" and n in data and n not in changed and
                not path.is_symlink() and path.is_file() and 0 < path.stat().st_size <= LIMIT,
                f"invalid replacement {path}")
        data[n] = path.read_bytes()
        changed.add(n)
    packet = encode(cat, key, data)
    decode(cat, packet)
    return packet


def main():
    from ramtest.hummer import smoke_stage
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = p.add_subparsers(required=True, dest="command")
    sub.add_parser("keygen").add_argument("directory", type=Path)
    sign = sub.add_parser("sign", allow_abbrev=False)
    catalog_list = sub.add_parser("list", allow_abbrev=False)
    for command in (sign, catalog_list):
        for opt in ("dist", "image"):
            command.add_argument("--" + opt, type=Path, required=True)
        choice = command.add_mutually_exclusive_group(required=command == sign)
        choice.add_argument("--group", choices=tuple(GROUPS))
        choice.add_argument("--only", nargs="+", metavar="NAME")
    for opt in ("key", "output"):
        sign.add_argument("--" + opt, type=Path, required=True)
    sign.add_argument("--replace", type=Path, action="append", default=[])
    args = p.parse_args()
    if args.command == "keygen":
        new_key(args.directory)
        return
    key, _, _, header, cat = smoke_stage.recipe(args.dist.resolve(), args.image, stream=True)
    require(header == (args.image / "smoke_modules.h").read_text(), "wrong image")
    names = [v.module_name(n) for n in args.only] if args.only else GROUPS[args.group or "all"]
    if args.command == "list":
        print("order\tmode\tname\tfile\tbaseline_sha256")
        for i, n in enumerate(select(cat, names), 1):
            mode = "pinned" if cat.pinned(n) else "build"
            print(i, mode, n, cat.paths[n].name, cat.hashes[n].hex(), sep="\t")
        return
    signer = private_key(args.key, cat.public)
    packet = make(cat, signer, names, args.replace)
    with args.output.open("xb") as f:
        f.write(packet)
    print(f"{key} {len(select(cat, names))} modules, {len(packet)} bytes, SHA256 "
          f"{hashlib.sha256(packet).hexdigest()}")


if __name__ == "__main__":
    os.umask(0o022)
    main()
