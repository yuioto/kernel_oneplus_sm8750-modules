# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the ADC5 Gen3 driver against simulated registers and devres."""
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_lpm import functions

HERE = Path(__file__).resolve().parent
SOC = HERE.parents[1] / "qcom-soc"
ADC = SOC / "drivers/iio/adc"
CODE = (ADC / "qcom-spmi-adc5-gen3.c").read_text()
VADC = (ADC / "qcom-vadc-common.c").read_text()
LINUX = SOC / "include/linux"


def between(source, start, end):
    pos = source.index(start)
    return source[pos:source.index(end, pos)]


def fixed_point_header():
    modules = SOC.parent
    paths = [modules.parent / modules.name.removesuffix("-modules"), modules.parent / "kernel_oneplus_sm8750",
             next((p.parent / "common" for p in modules.parents if p.name == "private"), modules.parent / "common")]
    if "KSRC" in os.environ:
        paths = [Path(os.environ["KSRC"])]
    for root in paths:
        header = root / "include/linux/fixp-arith.h"
        if header.is_file():
            return header.read_text()
    raise unittest.SkipTest("set KSRC to an ACK checkout for ADC interpolation tests")


def fragment(match):
    name = match[1]
    if name == "REGISTERS":
        return "\n".join(line for line in CODE.splitlines()
                         if re.match(r"#define (ADC5_GEN3|ADC_TM5_GEN3)_", line) and not line.endswith("\\"))
    if name == "CALIB":
        table = between(VADC, "static const struct vadc_map_pt adcmap7_100k[]", "\n};")
        return table + "\n};\n" + functions(fixed_point_header(), "fixp_linear_interpolate")
    if name == "CLIENTS":
        client = (LINUX / "adc-tm-clients.h").read_text()
        header = (LINUX / "iio/adc/qcom-vadc-common.h").read_text()
        constants = re.findall(r"^#define (?:ADC5_FULL_SCALE_CODE|ADC_VDD_REF)\s+.*$", header, re.MULTILINE)
        return "\n".join([between(client, "enum adc_tm_state {", "struct device;"),
                          between(header, "enum adc_tm_rscale_fn_type {", "struct adc_tm_client_info {"),
                          *constants])
    if name == "CLIENT_TYPE":
        return between(CODE, "struct adc5_tm_client {", "static void adc_tm_latch_events")
    if name == "CLIENT_OPS":
        return between(CODE, "static struct adc5_channel_prop *adc_tm_find_channel(",
                       "static struct thermal_zone_device_ops adc_tm_ops =")
    if name.startswith("VADC:"):
        return functions(VADC, name.removeprefix("VADC:"))
    return functions(CODE, name)


class Adc5Gen3(unittest.TestCase):
    def exercise(self, name):
        template = (HERE / "adc" / f"{name}.c.in").read_text()
        data = re.sub(r"^/\* @([\w:]+) \*/$", fragment, template, flags=re.MULTILINE)
        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder) / name
            subprocess.run([os.environ.get("HOSTCC", "clang"), "-std=gnu11", "-O1", "-g", "-Werror",
                            "-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-x", "c", "-",
                            "-o", binary], input=data, text=True, timeout=30, check=True)
            subprocess.run([binary], cwd=folder, timeout=15, check=True)

    def test_coalesced_irqs(self):
        self.exercise("irq")

    def test_lifetime(self):
        self.exercise("life")

    def test_thermal_samples(self):
        self.exercise("samples")

    def test_nonthermal_clients(self):
        self.exercise("clients")

    def test_direct_conversion(self):
        self.exercise("direct")

    def test_temperature_windows(self):
        self.exercise("scale")


if __name__ == "__main__":
    unittest.main()
