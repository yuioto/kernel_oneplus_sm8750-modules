# SPDX-License-Identifier: GPL-2.0-only
"""Tests for the diskless cooling device test harness."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ramtest import check_cooling as vm


class VirtCoolingTests(unittest.TestCase):
    def test_cpu_handles(self):
        self.assertIn("qcom,cpu = <12>", vm.overlay([11, 12, 13, 14]))
        for handles in ([], [1, 2, 3], [1, 1, 2, 3], [1, 2, 3, 0], [1, 2, 3, 0xffffffff]):
            with self.subTest(handles=handles), self.assertRaises(ValueError):
                vm.overlay(handles)

    def test_disposable_peer(self):
        overlay = vm.overlay([11, 12, 13, 14])
        self.assertIn("pkr110-thermal-test;", overlay)
        self.assertIn("thermal-sensors = <&qmi_ts 72>", overlay)
        self.assertNotIn("virt_peer", vm.DRIVERS)
        self.assertTrue({"qti_qmi_cdev", "qti_qmi_sensor_v2", "qmi_helpers", "qrtr"} <= set(vm.DRIVERS))

    def test_fail_closed(self):
        init = "KernelAddressSanitizer initialized (hw-tags, mode=sync, vmalloc=on)"
        log = "\n".join([init, vm.OOT_NOTICE, "PKR110_VM cooling=release",
                         *(["PKR110_VM display=17", "PKR110_VM hotplug=owned", "PKR110_VM pause=overlap",
                            "PKR110_VM qmi=restored"] * 2),
                         "PKR110_COOLING_PASS"])
        vm.check_result(log, "release")
        for more in (vm.OOT_NOTICE, "GKI: module verification failed", "WARNING:", "BUG: KASAN:",
                     "enqueued on deprecated workqueue", "UBSAN:", "PKR110_VM_FAIL", "Oops:", "PKR110_COOLING_PASS"):
            with self.subTest(more=more), self.assertRaises(ValueError):
                vm.check_result(log + "\n" + more, "release")
        for line in log.splitlines():
            with self.subTest(missing=line), self.assertRaises(ValueError):
                vm.check_result(log.replace(line, "", 1), "release")
        with self.assertRaises(ValueError):
            vm.check_result(log, "mismatched")


if __name__ == "__main__":
    unittest.main()
