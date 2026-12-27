#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Host regressions. Set TEST_DIST to run the real-image and ELF cases."""
import os
import shutil
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gki_signing
import pack_dist as pack
import verify_dist as check


def mod(name, depends=(), soft=()):
    return check.Module(name, "7.3.test SMP modversions aarch64", set(), set(),
                        {"module_layout": 1}, {}, set(depends), list(soft))


class DistTests(unittest.TestCase):
    def test_blocklist_uses_module_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            order = {part: [] for part in pack.PARTS}
            order["system_dlkm"] = ["can_bcm", "ptp_kvm", "ok"]
            sources = dict(zip(order["system_dlkm"], map(Path, ["can_bcm.ko", "ptp-kvm.ko", "ok.ko"])))
            for name in sources.values():
                (root / name).touch()
            (root / "modules.alias").touch()
            pack.write_lines(root / "modules.dep", [f"{name}:" for name in sources.values()])
            pack.install_modules(root / "dist", root, sources, order, {name: mod(name) for name in sources})
            for sub in ("", "lib/modules"):
                self.assertEqual(pack.lines(root / "dist/system_dlkm" / sub / "modules.load"), ["ok.ko"])

    def test_battery_bindings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            modules = {name: mod(name) for name in ("bcl_pmic5", "bcl_soc")}
            modules["bcl_pmic5"].of_aliases = ("of:N*T*Cqcom,bcl-v5", "of:N*T*Cqcom,pm8550-bcl-v5")
            modules["bcl_soc"].of_aliases = ("of:N*T*Cqcom,msm-bcl-soc",)
            index = root / "modules.alias"
            aliases = [f"alias {alias} {name}\n" for name, item in modules.items()
                       for alias in item.of_aliases]
            index.write_text("".join(aliases))
            check.check_bcl_modules(root, modules, modules)
            with self.assertRaisesRegex(ValueError, "missing early"):
                check.check_bcl_modules(root, modules, {"bcl_pmic5"})
            index.write_text(aliases[0] + aliases[2])
            with self.assertRaisesRegex(ValueError, "unindexed.*pm8550"):
                check.check_bcl_modules(root, modules, modules)
            index.write_text("".join(aliases))
            modules["bcl_pmic5"].of_aliases = modules["bcl_pmic5"].of_aliases[:1]
            with self.assertRaisesRegex(ValueError, "missing OF binding.*pm8550"):
                check.check_bcl_modules(root, modules, modules)

    def test_thermal_bindings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            index = root / "modules.alias"
            for part, bindings in check.THERMAL_BINDINGS.items():
                modules = {name: mod(name) for name in bindings}
                for name, compatibles in bindings.items():
                    modules[name].of_aliases = tuple("of:N*T*C" + c for c in compatibles)
                rows = [f"alias {alias} {name}\n" for name, m in modules.items() for alias in m.of_aliases]
                index.write_text("".join(rows))
                check.check_thermal_modules(root, part, modules, modules)
                for name in bindings:
                    with self.subTest(module=name), self.assertRaisesRegex(ValueError, f"missing {part}"):
                        check.check_thermal_modules(root, part, modules, modules.keys() - {name})
                index.write_text("".join(rows[1:]))
                with self.assertRaisesRegex(ValueError, "unindexed"):
                    check.check_thermal_modules(root, part, modules, modules)
                index.write_text("".join(rows))
                bad = next(iter(modules.values()))
                bad.of_aliases = ()
                with self.assertRaisesRegex(ValueError, "missing OF binding"):
                    check.check_thermal_modules(root, part, modules, modules)
                bad.init_callbacks = (".rodata+0x80 -> .init.text+0x4",)
                with self.assertRaisesRegex(ValueError, "persistent callbacks"):
                    check.check_thermal_modules(root, part, modules, modules)

    def test_callback_sections(self):
        names = ["", ".symtab", ".rodata", ".init.text", ".rela.rodata", ".text"]
        sections = [[0] * 10 for _ in names]
        sections[2][2] = 2
        sections[4][1] = 4
        sections[4][6:8] = [1, 2]
        sections[4][9] = check.RELA.size
        syms = check.SYMBOL.pack
        contents = {
            1: syms(0, 0, 0, 0, 0, 0) + syms(0, 3, 0, 3, 4, 0) + syms(0, 2, 0, 5, 8, 16),
            4: (check.RELA.pack(8, (1 << 32) | 257, 12) +
                check.RELA.pack(16, (1 << 32) | 261, 0) +
                check.RELA.pack(24, (2 << 32) | 257, 0)),
        }

        def refs():
            return check.init_callbacks(sections, names, 1, contents.__getitem__)

        self.assertEqual(refs(), (".rodata+0x8 -> .init.text+0x10",))
        names[2] = ".data.rel.ro"
        names[3] = ".init.text.foo"
        self.assertEqual(refs(), (".data.rel.ro+0x8 -> .init.text.foo+0x10",))
        for name in (".init.rodata", ".gnu.linkonce.this_module", "__jump_table", "_ftrace_eval_map"):
            names[2] = name
            self.assertFalse(refs())
        names[2] = ".data"
        sections[4][9] = 8
        with self.assertRaisesRegex(ValueError, "relocation width"):
            refs()

    def test_abi_failures(self):
        a, b = mod("a"), mod("b", ["a"])
        a.exports["driver"] = 42
        b.imports["driver"] = 42
        b.requires.add("driver")
        kernel = {"module_layout": 1}

        def result():
            return check.abi_report(kernel, {"a": a, "b": b}, "7.3.test")["errors"]

        self.assertFalse(result())
        b.imports["driver"] = 13
        self.assertEqual(result(), {"wrong_crc": 1})
        del b.imports["driver"]
        self.assertEqual(result(), {"unversioned": 1})
        del a.exports["driver"]
        self.assertEqual(result(), {"unresolved": 1, "dependency_mismatch": 1})
        b.vermagic = "6.6"
        a.exports["module_layout"] = 1
        self.assertEqual(result()["kernel_release"], 1)
        self.assertEqual(result()["duplicate_export"], 1)

    def test_load_order(self):
        items = [mod("qcom_gki_compat"), mod("gpio_shared_proxy"), mod("x", ["bus"]),
                 mod("bus"), mod("gov"), mod("gpu", ["bus"], ["pre:gov missing post: end"]), mod("end")]
        modules = {m.name: m for m in items}
        sources = {m.name: Path(m.name + ".ko") for m in items}
        seeds = ["qcom_gki_compat.ko", "gpio_shared_proxy.ko", "x.ko"]

        def order():
            return pack.partition(sources, {"gpio_shared_proxy"}, modules, seeds)

        groups = order()
        self.assertEqual(groups["vendor_boot"], ["qcom_gki_compat", "gpio_shared_proxy", "bus", "x"])
        self.assertEqual(groups["vendor_dlkm"], ["gov", "gpu", "end"])
        self.assertEqual(list(check.local_softdeps(modules, groups["vendor_dlkm"])),
                         ["softdep gpu pre: gov", "softdep gpu post: end"])
        seeds.append("stale.ko")
        with self.assertRaisesRegex(ValueError, "missing vendor_boot"):
            order()
        seeds[-1] = "x.ko"
        with self.assertRaisesRegex(ValueError, "duplicate"):
            order()
        seeds.pop()
        modules["bus"].depends.add("x")
        with self.assertRaisesRegex(ValueError, "cycle"):
            order()

    def test_exact_kbuild_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "stale.ko").touch()
            path = root / "modules.order"
            path.write_text("part/foo.o\nbar.ko\n")
            self.assertEqual(list(pack.module_paths(root)), [root / "part/foo.ko", root / "bar.ko"])
            for text in ("", "../foo.o", "/foo.o", "foo.c"):
                path.write_text(text)
                with self.assertRaises(ValueError):
                    list(pack.module_paths(root))

    def test_guard_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "notes").write_text("keep")
            with self.assertRaisesRegex(ValueError, "unrelated"):
                pack.check_destination(root)
            self.assertEqual((root / "notes").read_text(), "keep")
            link = root / "link"
            link.symlink_to(root)
            with self.assertRaisesRegex(ValueError, "unsafe"):
                pack.check_destination(link)

    def test_abl_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Image"
            for size, flags, ok in ((check.IMAGE_LIMIT - 1, 2, True),
                                    (check.IMAGE_LIMIT, 2, False), (0, 2, False),
                                    (check.IMAGE_LIMIT - 1, 4, False),
                                    (check.IMAGE_LIMIT - 1, 3, False)):
                hdr = bytearray(64)
                hdr[56:60] = b"ARMd"
                struct.pack_into("<QQ", hdr, 16, size, flags)
                with path.open("wb") as f:
                    f.write(hdr)
                    f.truncate(1024 * 1024)
                if ok:
                    self.assertEqual(check.image_size(path), size)
                else:
                    with self.assertRaises(ValueError):
                        check.image_size(path)


@unittest.skipUnless(os.environ.get("TEST_DIST"), "requires an assembled 7.3 distribution")
class PayloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dist = Path(os.environ["TEST_DIST"])

    def test_complete_dist(self):
        self.assertFalse(check.verify(self.dist)["errors"])

    def test_development_template(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "core/certs"
            source.mkdir(parents=True)
            (source / "default_x509.genkey").write_text(
                "keyUsage=digitalSignature\nauthorityKeyIdentifier=keyid\n")
            gki_signing.prepare_config(root / "core", root / "out")
            dest = root / "out/certs/x509.genkey"
            self.assertEqual(dest.read_text(),
                             "keyUsage=critical,digitalSignature\nauthorityKeyIdentifier=keyid:always\n")
            dest.write_text("custom")
            gki_signing.prepare_config(root / "core", root / "out")
            self.assertEqual(dest.read_text(), "custom")
            dest.unlink()
            (dest.parent / "signing_key.pem").touch()
            gki_signing.prepare_config(root / "core", root / "out")
            self.assertFalse(dest.exists())

    def test_gki_signatures(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("Image", gki_signing.CERTIFICATE, "vendor_boot/lib/modules/gpio-shared-proxy.ko"):
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(self.dist / name, target)
            module = root / "system_dlkm/lib/modules/virtio_blk.ko"
            module.parent.mkdir(parents=True)
            original = (self.dist / module.relative_to(root)).read_bytes()
            module.write_bytes(original)
            self.assertEqual(gki_signing.verify(root), 2)
            module.write_bytes(original[:-1])
            with self.assertRaisesRegex(ValueError, "missing GKI module signature"):
                gki_signing.verify(root)
            module.write_bytes(original)
            proxy = root / "vendor_boot/lib/modules/gpio-shared-proxy.ko"
            with proxy.open("r+b") as stream:
                stream.write(b"bad")
            with self.assertRaisesRegex(ValueError, "signature verification failed"):
                gki_signing.verify(root)
            (root / "Image").write_bytes(b"unrelated kernel")
            with self.assertRaisesRegex(ValueError, "certificate missing"):
                gki_signing.verify(root)

    def test_elf_versions(self):
        path = self.dist / "vendor_boot/lib/modules/qcom-gki-compat.ko"
        data = bytearray(path.read_bytes())
        module = check.parse_module(bytes(data))
        self.assertIn("module_layout", module.imports)
        hdr = check.ELF_HEADER.unpack_from(data)
        sections = [check.SECTION.unpack_from(data, hdr[6] + i * check.SECTION.size)
                    for i in range(hdr[12])]
        names = sections[hdr[13]][4]
        crc = next(row for row in sections if check.cstring(data, names + row[0]) == "__version_ext_crcs")
        data[crc[4]] ^= 1
        with self.assertRaisesRegex(ValueError, "version mismatch"):
            check.parse_module(bytes(data))

    def test_metadata_and_dtb(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for part in check.PARTS:
                shutil.copytree(self.dist / part, root / part, ignore=shutil.ignore_patterns("*.ko"))
                for module in (self.dist / part / "lib/modules").glob("*.ko"):
                    (root / part / "lib/modules" / module.name).touch()
            modules = check.read_modules(sorted(self.dist.glob("*/lib/modules/*.ko")))
            check.check_load_lists(root, modules)
            late = root / "vendor_dlkm/lib/modules"
            dep = late / "modules.dep"
            pristine = dep.read_text()
            dep.write_text(pristine.replace("q6_pdr_dlkm.ko:",
                                            "q6_pdr_dlkm.ko: /lib/modules/pdr_interface.ko", 1))
            with self.assertRaisesRegex(ValueError, "bad dependency paths"):
                check.check_load_lists(root, modules)
            dep.write_text(pristine)
            soft = late / "modules.softdep"
            pristine = soft.read_text()
            soft.write_text(pristine + "softdep oplus_bsp_uff_fp_driver pre:mtk_disp_notify\n")
            with self.assertRaisesRegex(ValueError, "invalid local modules.softdep"):
                check.check_load_lists(root, modules)
            soft.write_text(pristine)
            index = root / "vendor_boot/lib/modules/modules.dep"
            index.write_text(index.read_text().replace("/lib/modules/", "/wrong/", 1))
            with self.assertRaisesRegex(ValueError, "bad modules.dep"):
                check.check_load_lists(root, modules)
            shutil.copytree(self.dist / "dtbs", root / "dtbs")
            for filename in ("dtb.img", "dtbo.img"):
                shutil.copy2(self.dist / filename, root)
            check.check_dt_images(root)
            with (root / "dtbo.img").open("r+b") as f:
                f.truncate(64)
            with self.assertRaisesRegex(ValueError, "DTBO"):
                check.check_dt_images(root)


if __name__ == "__main__":
    unittest.main()
