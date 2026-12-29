# SPDX-License-Identifier: GPL-2.0-only
"""Regression tests for the CPUFreq QEMU transcript."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ramtest import check_cpufreq as vm


class VirtCpuFreqTests(unittest.TestCase):
    def setUp(self):
        self.events = [
            "KernelAddressSanitizer initialized (hw-tags, mode=sync, vmalloc=on)",
            vm.NOTICE, "PKR110_VM cpufreq=kernel aarch64 linux,dummy-virt 4096",
            *vm.STEPS[:3], "PASS replacing shared policies during live requests, commits=9 retries=8",
            *vm.STEPS[3:],
        ]
        self.log = "\n".join(self.events)

    def test_complete(self):
        vm.check_result(self.log, "kernel")
        vm.check_result(self.log.replace("1600", "16[  1.012345][    T1] hello\n00"), "kernel")

    def test_require_each_step_once_in_order(self):
        for i, event in enumerate(self.events):
            with self.subTest(missing=event), self.assertRaises(ValueError):
                vm.check_result("\n".join(self.events[:i] + self.events[i + 1:]), "kernel")
        with self.assertRaises(ValueError):
            vm.check_result(self.log, "other")
        with self.assertRaises(ValueError):
            vm.check_result("\n".join(self.events[:-2] + self.events[-2:][::-1]), "kernel")

    def test_require_progress(self):
        for old, new in (("commits=9", "commits=8"), ("retries=8", "retries=7")):
            with self.subTest(old=old), self.assertRaises(ValueError):
                vm.check_result(self.log.replace(old, new), "kernel")

    def test_diagnostics(self):
        for event in (vm.NOTICE, "other: module verification failed", "WARNING:", "BUG: KASAN:",
                      "Call trace:", "UBSAN:", "PKR110_VM_FAIL", "Oops:", "PKR110_CPUFREQ_PASS"):
            with self.subTest(event=event), self.assertRaises(ValueError):
                vm.check_result(self.log + "\n" + event, "kernel")


if __name__ == "__main__":
    unittest.main()
