# SPDX-License-Identifier: GPL-2.0-only
"""Check logical backlight readback through the ACK sysfs and SDE callbacks."""
import os
from pathlib import Path
import re
import unittest

from test_trikey import check, functions

ROOT = Path(__file__).resolve().parents[2]
SDE = (ROOT / "qcom/opensource/display-drivers/msm/sde/sde_connector.c").read_text()


def kernel():
    if os.environ.get("KSRC"):
        return Path(os.environ["KSRC"])
    paths = [ROOT.parent / ROOT.name.removesuffix("-modules"), ROOT.parent / "kernel_oneplus_sm8750",
             ROOT.parent / "common", *(p.parent / "common" for p in ROOT.parents if p.name == "private")]
    for path in paths:
        if (path / "include/linux/backlight.h").is_file():
            return path
    raise unittest.SkipTest("set KSRC to an ACK checkout for backlight tests")


PREAMBLE = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/types.h>
#define READ_ONCE(a) (a)
#define WRITE_ONCE(a, b) ((a) = (b))
#define min_t(t,a,b) ((t)(a) < (t)(b) ? (t)(a) : (t)(b))
#define SDE_DEBUG(...) ((void)0)
#define mutex_lock(p) assert(!(*(p))++)
#define mutex_unlock(p) assert(1 == (*(p))--)
#define sysfs_emit(buf,...) snprintf(buf, 32, __VA_ARGS__)
struct sde_connector { unsigned long thermal_max_brightness; };
struct backlight_device;
struct backlight_ops { int (*get_brightness)(struct backlight_device *); };
struct backlight_device {
    struct { int brightness, power, state; } props;
    struct sde_connector *data;
    int ops_lock;
    const struct backlight_ops *ops;
};
struct device { struct backlight_device *bd; };
struct device_attribute;
struct notifier_block;
#define to_backlight_device(d) ((d)->bd)
#define bl_get_data(d) ((d)->data)
static int updates, level;
static int sde_backlight_device_update_status(struct backlight_device *bd);
"""

CASES = r"""
static int sde_backlight_device_update_status(struct backlight_device *bd)
{
    updates++;
    level = sde_backlight_device_get_brightness(bd);
    return 0;
}
int main(void)
{
    const struct backlight_ops ops = {sde_backlight_device_get_brightness};
    struct sde_connector conn = {.thermal_max_brightness = 4094};
    struct backlight_device bd = {.ops = &ops, .data = &conn};
    struct device dev = {&bd};
    int caps[] = {4094, 2047, 1, 0, 4094};
    char buf[32];

    for (int input = 0; input <= 4094; input++) {
        bd.props.brightness = input;
        for (int j = 0; j < 5; j++) {
            int visible = input > caps[j] ? caps[j] : input;
            assert(!sde_backlight_cooling_cb(NULL, caps[j], &bd));
            assert(level == visible);
            for (int state = 0; state < 4; state++) {
                for (int power = 0; power <= 4; power++) {
                    bd.props.state = state;
                    bd.props.power = power;
                    assert(actual_brightness_show(&dev, NULL, buf) > 0);
                    assert(atoi(buf) == (state || power ? 0 : visible));
                    assert(!bd.ops_lock && bd.props.brightness == input);
                }
            }
            bd.props.state = 0;
            bd.props.power = 0;
        }
    }
    assert(updates == 4095 * 5);
    bd.ops = NULL;
    assert(actual_brightness_show(&dev, NULL, buf) > 0);
    assert(atoi(buf) == 4094 && !bd.ops_lock);
    return 0;
}
"""


class DisplayBrightnessTest(unittest.TestCase):
    def test_readback(self):
        src = kernel()
        header = (src / "include/linux/backlight.h").read_text()
        core = (src / "drivers/video/backlight/backlight.c").read_text()
        defs = re.findall(r"^#define (?:BL_CORE_SUSPENDED|BL_CORE_FBBLANK|BACKLIGHT_POWER_ON)\s+.*$",
                          header, re.M)
        check(PREAMBLE + "\n".join(defs) + "\n" +
              functions(header, "backlight_is_blank", "backlight_get_brightness") +
              functions(core, "actual_brightness_show") +
              functions(SDE, "sde_backlight_device_get_brightness", "sde_backlight_cooling_cb") +
              CASES)

    def test_install(self):
        setup = functions(SDE, "sde_backlight_setup")
        self.assertLess(setup.index("thermal_max_brightness = bl_config->brightness_max_level"),
                        setup.index("backlight_device_register("))
        self.assertIn(".get_brightness = sde_backlight_device_get_brightness,", SDE)
        status = functions(SDE, "sde_backlight_device_update_status")
        self.assertIn("brightness = sde_backlight_device_get_brightness(bd);", status)
        self.assertIn("if (brightness > display->panel->bl_config.brightness_max_level)", status)


if __name__ == "__main__":
    unittest.main()
