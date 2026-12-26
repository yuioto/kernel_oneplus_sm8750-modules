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

    def test_skin_sensor(self):
        adc, skip, gpu = self.tree.symbols("pmk8550_vadc", "sys_therm2_config0", "gpu_dump_skip_cdev")
        zone = "/soc/thermal-zones/sys-therm-2"
        sensor = adc + "/pm8550_skin_therm"
        link = zone + "/cooling-maps/gpu_dump_skip"
        self.reject(dt.check_skin_sensor, [
            (adc, "interrupt-names", "adc-sdam0"), (adc, "reg", 0x9000),
            (adc, "interrupts", 0, 144, 1, 1, 0, 144, 1, 1),
            (sensor, "status", "disabled"), (sensor, "qcom,adc-tm-type", 2), (sensor, "reg", 0x145),
            (zone, "thermal-sensors", 1, 0x144), (zone, "polling-delay", 1000),
            (skip, "hysteresis", 2000), (skip, "temperature", 48000), (gpu, "status", "disabled"),
            (link, "trip", 0), (link, "cooling-device", 0, 1, 1),
            (zone + "/trips/active-config0", "temperature", 48000),
            (zone + "/trips/active-config1", "hysteresis", 2000),
        ])

    def test_skin_profile(self):
        zone = "/soc/thermal-zones/sys-therm-2"
        has_events = len(self.tree.children(zone + "/trips")) > 3
        dt.check_skin_sensor(self.tree, "qcom" if has_events else "board")
        with self.assertRaisesRegex(ValueError, "unexpected skin trips"):
            dt.check_skin_sensor(self.tree, "board" if has_events else "qcom")
        if not has_events:
            return
        self.reject(dt.check_skin_sensor, [
            (zone + "/trips/skin-light", "type", "hot"), (zone + "/trips/skin-moderate", "status", "disabled"),
            (zone + "/trips/skin-severe", "temperature", 50001), (zone + "/trips/skin-critical", "hysteresis", 0),
            (zone + "/trips/skin-emergency", "temperature", 60000), (zone + "/trips/skin-shutdown", "type", "critical"),
        ])

    def test_tsens(self):
        t0, t1, t2, t3 = self.tree.symbols("tsens0", "tsens1", "tsens2", "tsens3")
        (first,), (second,) = self.tree.props([(t1, "phandle"), (t2, "phandle")])
        self.reject(dt.check_tsens, [
            ("/", "qcom,msm-id", 618, 0x10000),
            (t0, "status", "disabled"), (t1, "#qcom,sensors", 15),
            (t2, "interrupts", 0, 773, 4, 0, 485, 4), (t3, "interrupt-names", "critical", "uplow"),
            (t3, "phandle", first), (t3, "#thermal-sensor-cells", 0),
            ("/soc/thermal-zones/ddr", "thermal-sensors", first, 14),
            ("/soc/thermal-zones/gpuss-6", "thermal-sensors", second, 8),
            ("/soc/thermal-zones/camera-1", "status", "disabled"),
        ])

    def test_cpu_cooling(self):
        cpu6, cpu7, scmi = self.tree.symbols("CPU6", "CPU7", "scmi_perf")
        (peer,), (clock,) = self.tree.props([(cpu7, "phandle"), (scmi, "phandle")])
        zone = "/soc/thermal-zones/cpu-1-0-1"
        threshold = zone + "/trips/cpu6-emerg1"
        link = zone + "/cooling-maps/cpu101_cdev"
        pause = "/soc/qcom,cpu-pause/"
        self.reject(dt.check_cpu_cooling, [
            ("/cpus/cpu-map/cluster1/core0", "cpu", peer),
            (cpu6, "clocks", clock, 0), ("/soc/qcom,cpufreq-thermal", "qcom,policy-cpus", 0, 4),
            (pause + "apc1-mx-cx-pause", "qcom,cpus", peer, peer),
            (pause + "cpu1-pause", "qcom,cdev-alias", "thermal-pause-4"),
            (pause + "pause-cpu6", "qcom,cpus", peer),
            ("/soc/qcom,cpu-hotplug/cpu6-hotplug", "qcom,cpu", peer),
            (threshold + "-cfg", "temperature", 110000), (threshold + "-1-cfg", "hysteresis", 0),
            (threshold + "-1-cfg", "type", "hot"), (link, "trip", 1),
            (link + "1", "cooling-device", peer, 1, 1), (link + "1", "status", "disabled"),
        ])

    def test_remote_cooling(self):
        qmi, display = self.tree.symbols("qmi_sensor", "display_fps")
        (sensor,), (panel,) = self.tree.props([(qmi, "phandle"), (display, "phandle")])
        link = "/soc/thermal-zones/sys-therm-0/cooling-maps/"
        dsp = "/soc/qmi-tmd-devices/cdsp"
        modem = "/soc/qmi-tmd-devices/modem"
        self.reject(dt.check_remote_cooling, [
            (qmi + "/modem", "qcom,qmi-sensor-names", "mmw0", "mmw0"),
            (dsp, "qcom,instance-id", 0), (modem + "/modem_bcl", "qcom,qmi-dev-name", "modem_bcl"),
            (dsp + "/cdsp", "qcom,qmi-dev-name", "cdsp_sw_hvx"),
            (modem + "/mmw0_dsc", "qcom,qmi-dev-name", "a" * 33),
            ("/soc/thermal-zones/sdr0_pa", "thermal-sensors", sensor, 38),
            (link + "nr_cdev", "cooling-device", panel, 1, 1),
            (link + "cdsp_cdev", "cooling-device", 0, 7, 5),
            (display, "qcom,max-level", 2), (display, "status", "disabled"),
            (link + "display_cdev3", "cooling-device", panel, 3, 4),
            (link + "display_cdev1", "trip", 0),
        ])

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
