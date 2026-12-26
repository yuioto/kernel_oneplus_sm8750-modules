# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the four applied boards and temporary DT mutations with TEST_DTB."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import verify_hummer_dtb as dt


@unittest.skipUnless(os.environ.get("TEST_DTB"), "set TEST_DTB to the merged DT directory")
class AppliedTreeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(os.environ["TEST_DTB"])
        cls.trees = [dt.Tree(os.environ.get("FDTGET", "fdtget"), root / f"{soc}-hummer-24811{variant}.dtb")
                     for soc in ("sun", "sun-v2") for variant in ("", "-evb")]
        cls.tree = cls.trees[-1]

    def test_boards(self):
        for tree in self.trees:
            with self.subTest(path=tree.path):
                dt.check(tree)

    def reject(self, verify, mutations):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "mutant.dtb"
            for node, name, *values in mutations:
                with self.subTest(node=node, name=name, values=values):
                    shutil.copyfile(self.tree.path, path)
                    kind = "s" if isinstance(values[0], str) else "u"
                    subprocess.run([os.environ.get("FDTPUT", "fdtput"), "-t", kind, path,
                                    node, name, *map(str, values)], check=True)
                    with self.assertRaises(ValueError):
                        verify(dt.Tree(self.tree.fdtget, path))

    def test_ddr(self):
        ddr, table = self.tree.symbols("ddr_cdev", "thermal_ddr_freq_table")
        link = "/soc/thermal-zones/ddr/cooling-maps/ddr_cdev"
        self.reject(dt.check_ddr, [
            (ddr, "qcom,freq-table", 1), (ddr, "qcom,bus-width", 0),
            (ddr, "interconnects", 2, 3, 2, 514), (ddr, "#cooling-cells", 1),
            (table, "qcom,freq-tbl", 0), (table, "qcom,freq-tbl", 0xffffffff),
            (table, "status", "disabled"), (link, "trip", 0),
            (link, "cooling-device", 0, 1, 1),
        ])

    def test_sdam(self):
        bank, ocp, alarm, restart, cell = self.tree.symbols(
            "pmk8550_sdam_1", "ocp_log", "alarm_log", "restart_reason", "xo_calib_data")
        notifier = "/soc/regulator-ocp-notifier"
        self.reject(dt.check_sdam, [
            (bank, "status", "disabled"), (bank, "reg", 0x7100),
            (cell, "bits", 5, 5), (cell, "bits", 8, 1), (cell, "bits", 0, 0),
            (cell, "bits", 1), (cell, "bits", 0xffffffff, 2),
            (cell, "reg", 0x59, 0), (cell, "reg", 0xff, 2),
            (ocp, "reg", 0x76, 1), (alarm, "reg", 0x77, 6),
            (restart, "bits", 0, 7), (notifier, "nvmem-cells", 1, 2),
            (notifier, "nvmem-cell-names", "alarm_log", "ocp_log"),
        ])


if __name__ == "__main__":
    unittest.main()
