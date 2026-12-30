# SPDX-License-Identifier: GPL-2.0-only
"""Check console ordering and the limits of the eUSB2 virtual platform."""
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ramtest import check_eusb2 as vm

try:
    import libfdt
except ImportError:
    libfdt = None


class VirtEusbTests(unittest.TestCase):
    def setUp(self):
        self.lines = [
            "KernelAddressSanitizer initialized (hw-tags, mode=sync, vmalloc=on)",
            vm.NOTICE, "PKR110_VM eusb=test aarch64 linux,dummy-virt 4096",
        ]
        for n in range(1, 4):
            self.lines.extend(f"[    1.123456][    T1] VIRT_EUSB {event}" for event in vm.kernel_events())
            self.lines.extend(f"PKR110_EUSB_OK {case}" for case in vm.CASES)
            self.lines.append(f"PKR110_EUSB_CYCLE {n}")
        self.lines.extend(["PKR110_EUSB_PASS", "[    4.000000][    T1] reboot: Power down"])
        self.log = "\n".join(self.lines) + "\n"

    def test_complete_and_interleaved(self):
        vm.check_result(self.log, "test")
        split = self.log.replace("_OK reads", "_OK re[    2.100000][    T1] status:OK\r\nads")
        vm.check_result(split, "test")

    def test_frequency_readback(self):
        alternate = self.log.replace("FSEL=60", "FSEL=40")
        vm.check_result(alternate, "test", 19200000)
        for trace, rate in ((self.log, 19200000), (alternate, 38400000)):
            with self.assertRaisesRegex(ValueError, "sequence"):
                vm.check_result(trace, "test", rate)

    def test_clock_retries(self):
        for label in ("six clock failures", "two uninterrupted gate holds", "twelve unsupported rates"):
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, "sequence"):
                vm.check_result(self.log.replace(label, "no failures", 1), "test")

    def test_missing_step(self):
        for i in range(len(self.lines)):
            with self.subTest(line=i), self.assertRaises(ValueError):
                vm.check_result("\n".join(self.lines[:i] + self.lines[i+1:]) + "\n", "test")

    def test_reject_wrong_result(self):
        for old, new in (("aarch64", "arm"), ("4096", "16384"), ("sync,", "async,"),
                         ("status=-121", "status=0"), ("refs=1", "refs=0"), ("load=32000", "load=0"),
                         ("deassert=0", "deassert=1"), ("se0=35", "se0=b5"),
                         ("_CYCLE 3", "_CYCLE 1"), ("_OK writes", "_OK reads"),
                         ("_OK basic", "_OK basic\nPKR110_EUSB_OK basic")):
            with self.subTest(field=old), self.assertRaises(ValueError):
                vm.check_result(self.log.replace(old, new, 1), "test")
        with self.assertRaises(ValueError):
            vm.check_result(self.log, "other")

    def test_reject_diagnostics(self):
        for event in ("WARNING:", "BUG:", "Oops:", "Call trace:", "KASAN:", "UBSAN:",
                      "refcount_t:", "PKR110_VM_FAIL", "PKR110_EUSB_FAIL", "VIRT_EUSB FAIL",
                      "module verification failed", vm.NOTICE, "Kernel panic", "soft lockup"):
            with self.subTest(event=event), self.assertRaises(ValueError):
                vm.check_result(self.log + event + "\n", "test")

    def test_reject_unmatched_tools(self):
        for tool in ("the compiler", "pahole version"):
            warning = f"warning: {tool} differs from the one used to build the kernel"
            result = subprocess.CompletedProcess(["make"], 0, stdout=warning)
            with (self.subTest(tool=tool), tempfile.TemporaryDirectory() as tmp,
                  patch.object(vm.subprocess, "run", return_value=result),
                  contextlib.redirect_stdout(io.StringIO()),
                  self.assertRaisesRegex(ValueError, "Clang and pahole")):
                vm.build_provider(Path(tmp), Path(tmp), "test")

    def test_qemu(self):
        command = vm.qemu(vm.MACHINE)
        for flag in ("-nodefaults", "-no-user-config", "-no-reboot"):
            self.assertIn(flag, command)
        for device in ("-drive", "-blockdev", "-usb", "-device", "-fsdev", "-virtfs", "-netdev"):
            self.assertNotIn(device, command)
        for flag in ("-nic", "-monitor", "-display"):
            self.assertEqual(command[command.index(flag) + 1], "none")


@unittest.skipUnless(libfdt, "requires Python libfdt")
class VirtEusbTreeTests(unittest.TestCase):
    def setUp(self):
        self.tree = libfdt.Fdt.create_empty_tree(4096)
        self.tree.setprop(0, "compatible", b"linux,dummy-virt\0")
        mem = self.tree.add_subnode(0, "memory@40000000")
        self.tree.setprop(mem, "reg", vm.cells(0, 0x40000000, 0, 0x40000000))
        self.settings = (vm.cells(1, 2), vm.cells(3, 4), vm.cells(0, 880000, 880000))

    def build(self):
        return libfdt.Fdt(vm.make_guest_tree(libfdt, self.tree.as_bytearray(), self.settings))

    def test_guest_tree(self):
        self.tree.setprop(0, "phandle", vm.cells(0x8005))
        tree = self.build()
        pmic = tree.path_offset("/virt-pmic")
        self.assertEqual(tree.getprop(pmic, "memory-region"), vm.cells(0xa08))
        mem = tree.node_offset_by_phandle(0xa08)
        self.assertEqual(tree.getprop(mem, "reg"), vm.cells(0, 0x68000000, 0, 0x2000))
        self.assertEqual(tree.getprop(mem, "no-map"), b"")
        rep = tree.node_offset_by_phandle(0xa06)
        self.assertEqual(tree.getprop(rep, "qcom,param-override-seq"), self.settings[0])
        self.assertEqual(tree.getprop(rep, "qcom,host-param-override-seq"), self.settings[1])
        phy = tree.path_offset("/hsphy@68000000")
        self.assertEqual(tree.getprop(phy, "qcom,vdd-voltage-level"), self.settings[2])
        self.assertEqual(tree.getprop(phy, "test,ram-only"), b"")

    def test_reference_clocks(self):
        for rate in (38400000, 19200000):
            tree = libfdt.Fdt(vm.make_guest_tree(libfdt, self.tree.as_bytearray(), self.settings, rate))
            phy = tree.path_offset("/hsphy@68000000")
            self.assertEqual(tree.getprop(phy, "clocks"), vm.cells(0xa00, 0, 0xa00, 1))
            clock = tree.path_offset("/virt-pmic")
            self.assertEqual(tree.getprop(clock, "#clock-cells"), vm.cells(1))
            self.assertEqual(tree.getprop(clock, "clock-frequency"), vm.cells(rate))
        with self.assertRaisesRegex(ValueError, "reference rate"):
            vm.make_guest_tree(libfdt, self.tree.as_bytearray(), self.settings, 24000000)

    def test_reject_guest_conflicts(self):
        for handle in range(0xa00, 0xa0a):
            self.tree.setprop(0, "phandle", vm.cells(handle))
            with self.subTest(handle=handle), self.assertRaisesRegex(ValueError, "phandles"):
                self.build()
        self.tree.setprop(0, "phandle", vm.cells(0x8000))
        self.tree.setprop(self.tree.path_offset("/memory@40000000"), "reg", vm.cells(0, 1))
        with self.assertRaisesRegex(ValueError, "memory"):
            self.build()
        self.tree.setprop(0, "compatible", b"qcom,sun\0")
        with self.assertRaisesRegex(ValueError, "QEMU"):
            self.build()

    @unittest.skipUnless(os.environ.get("TEST_DTB") and os.environ.get("TEST_DIST"),
                         "set TEST_DTB and TEST_DIST to matching outputs")
    def test_hummer_trees(self):
        merged = Path(os.environ["TEST_DTB"])
        with contextlib.redirect_stdout(io.StringIO()):
            settings = vm.board_settings(libfdt, Path(os.environ["TEST_DIST"]), merged)
        blob = (merged / "sun-hummer-24811.dtb").read_bytes()
        self.assertEqual(vm.parameters(libfdt, blob), settings)
        tree = libfdt.Fdt(blob)
        tree.resize(tree.totalsize() + 1024)
        phy = libfdt.fdt_node_offset_by_compatible(tree.as_bytearray(), -1, "qcom,usb-m31-eusb2-phy")
        xo = tree.path_offset("/soc/clocks/xo_board")
        tree.setprop(xo, "clock-frequency", vm.cells(38400000))
        with self.assertRaisesRegex(ValueError, "clock source"):
            vm.parameters(libfdt, tree.as_bytearray())
        tree.setprop(xo, "clock-frequency", vm.cells(76800000))
        clocks = bytes(tree.getprop(phy, "clocks"))
        for offset in (4, 12):
            changed = clocks[:offset] + vm.cells(0) + clocks[offset + 4:]
            tree.setprop(phy, "clocks", changed)
            with self.assertRaisesRegex(ValueError, "clock source"):
                vm.parameters(libfdt, tree.as_bytearray())
        tree.setprop(phy, "clocks", clocks)
        tree.setprop(phy, "qcom,vdd-voltage-level", vm.cells(0, 880000))
        with self.assertRaisesRegex(ValueError, "VDD"):
            vm.parameters(libfdt, tree.as_bytearray())
        tree.setprop(phy, "qcom,param-override-seq", vm.cells(1, 2))
        with self.assertRaisesRegex(ValueError, "override"):
            vm.parameters(libfdt, tree.as_bytearray())


if __name__ == "__main__":
    unittest.main()
