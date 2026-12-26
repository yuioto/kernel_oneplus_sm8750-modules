# SPDX-License-Identifier: GPL-2.0-only
"""Inject failures into the HBP SPI parent with the hummer regulator and GPIO models."""
import unittest

from test_charging import BASE
from test_hbp import LOCKS, run
from test_lpm import functions

SPI = (BASE / "oplus/kernel/touchpanel/synaptics_hbp/syna_tcm2_platform_spi.c").read_text()
STUBS = LOCKS + r"""
#define LINUX_VERSION_CODE 70300
#define KERNEL_VERSION(a,b,c) (10000*(a) + 100*(b) + (c))
#define CONFIG_OF 1
#define PLATFORM_DRIVER_NAME "HBP"
#define PSU_GPIO 1
#define PSU_REGULATOR 2
#define SPI_MODE_0 0
#define SPI_MODE_1 1
#define SPI_MODE_2 2
#define SPI_MODE_3 3
#define EPROBE_DEFER 517
#define DEFER ((void *)(intptr_t)-EPROBE_DEFER)
#define syna_pal_mutex_alloc(m) do { assert(!*(m)); ++*(m); ++locks; } while (0)
#define syna_pal_mutex_free(m) do { assert(*(m) == 1); --*(m); --locks; } while (0)
#define syna_pal_mem_free free
#define syna_pal_sleep_ms(t) ((void)(t))
typedef unsigned u32;
struct device_node { int n; };
struct device { struct device *parent; struct device_node *of_node; void *platform_data; };
struct spi_device { struct device dev; int mode, bits_per_word; void *controller_data;
                    struct { int value, unit; } cs_setup; };
struct platform_device { struct device dev; };
struct syna_hw_attn_data { int irq_gpio, irq_en_mutex, irq_on_state; unsigned long irq_flags; };
struct syna_hw_rst_data { int reset_gpio, reset_en_mutex, reset_on_state, reset_delay_ms, reset_active_ms; };
struct syna_hw_bus_data { int switch_gpio, switch_state, io_mutex, spi_mode, spi_byte_delay_us, spi_block_delay_us;
    void *pinctrl, *pin_spi_mode_active, *pin_spi_mode_suspend;
    struct { int spi_cs_clk_delay, spi_inter_words_delay; } delay_params; };
struct syna_hw_pwr_data { int psu, vdd_gpio, avdd_gpio, power_on_state, power_on_delay_ms; unsigned vdd;
    const char *vdd_reg_name, *avdd_reg_name; void *vdd_reg_dev, *avdd_reg_dev; };
struct syna_hw_interface { struct syna_hw_attn_data bdata_attn; struct syna_hw_rst_data bdata_rst;
    struct syna_hw_bus_data bdata_io; struct syna_hw_pwr_data bdata_pwr; struct spi_device *pdev; };
static struct syna_hw_interface syna_spi_hw_if;
static const struct syna_hw_interface syna_spi_defaults = {0};
static pthread_mutex_t syna_spi_bind_lock = PTHREAD_MUTEX_INITIALIZER;
static struct platform_device *syna_spi_device;
static void *saved_controller_data, *xfer, *rx_buf, *tx_buf;
static unsigned buf_size, xfer_count;
struct regulator { int held, on; };
static struct regulator vdd, avdd;
static int locks, step, fault, mode, installed, pins[200], value[200], controllers, fail_power;
static int fail(void) { return ++step == fault; }
static struct regulator *regulator_get(struct device *d, const char *name) {
    struct regulator *r = !strcmp(name, "vdd") ? &vdd : &avdd;
    assert(d && !r->held);
    if (fail()) return DEFER;
    r->held = 1; return r;
}
static int regulator_count_voltages(struct regulator *r) { assert(r->held); return 1; }
static int regulator_set_voltage(struct regulator *r, int min, int max) {
    assert(r->held && min == max && min == (r == &vdd ? 1800000 : 3100000));
    return fail() ? -EIO : 0;
}
static int regulator_set_load(struct regulator *r, int load) {
    assert(r->held && load == 200000); return fail() ? -EIO : 0;
}
static void regulator_put(struct regulator *r) { assert(r->held && !r->on); r->held = 0; }
static int regulator_enable(struct regulator *r) {
    assert(r->held && !r->on);
    if (fail_power == (r == &vdd ? 1 : 2)) return -EIO;
    r->on = 1; return 0;
}
static int regulator_disable(struct regulator *r) { assert(r->held && r->on); r->on = 0; return 0; }
static int gpio_request(int g, char *s) { assert(!pins[g]); if (fail()) return -EBUSY; pins[g] = 1; return 0; }
static void gpio_free(int g) { assert(pins[g]); pins[g] = 0; }
static int gpio_direction_input(int g) { assert(pins[g]); return fail() ? -EIO : 0; }
static int gpio_direction_output(int g, int v) {
    assert(pins[g]);
    if (fail() || (v == (mode == 2) && ((g == 21 && fail_power == 1) || (g == 22 && fail_power == 2)))) return -EIO;
    value[g] = v; return 0;
}
static void gpio_set_value(int g, int v) { assert(pins[g]); value[g] = v; }
struct property { unsigned length; };
static struct property *of_find_property(struct device_node *n, const char *key, void *ignored) {
    static struct property prop = {12};
    if (mode == 2 && strstr(key,"power-on-state")) return &prop;
    if (strstr(key,"irq-gpio") || strstr(key,"reset-gpio")) return &prop;
    return mode && (strstr(key,"-gpio") || strstr(key,"power-supply")) ? &prop : NULL;
}
static int of_get_named_gpio(struct device_node *n, const char *k, int slot) {
    if (fail()) return -EPROBE_DEFER;
    if (strstr(k,"reset")) return 161;
    if (strstr(k,"irq")) return 162;
    if (strstr(k,"avdd")) return 22;
    if (strstr(k,"vdd")) return 21;
    return 23;
}
static int of_property_read_u32_array(struct device_node *n, const char *k, int *a, int count) {
    if (strcmp(k, "synaptics,irq-gpio")) return -ENOENT;
    assert(count == 3); a[2] = mode ? 0x2002 : 0x2008; return 0;
}
static int of_property_read_u32(struct device_node *n, const char *k, u32 *v) {
    if (strstr(k, "power-on-state")) { *v = 1; return 0; }
    if (!strstr(k, "power-supply")) return -ENOENT;
    if (fail()) return -EINVAL;
    *v = PSU_GPIO; return 0;
}
static int of_property_read_string(struct device_node *n, const char *k, const char **v) {
    *v = strstr(k,"avdd") ? "vcc" : "vdd"; return 0;
}
static void *devm_pinctrl_get(struct device *d) { return fail() ? DEFER : d; }
static void *pinctrl_lookup_state(void *p, const char *state) { return fail() ? DEFER : p; }
static int pinctrl_select_state(void *p, void *s) { assert(p == s); return fail() ? -EIO : 0; }
static int spi_setup(struct spi_device *s) { assert(locks == 3); return fail() ? -EIO : 0; }
static struct platform_device *platform_device_alloc(const char *name, int id) {
    if (fail()) return NULL;
    ++controllers; return calloc(1,sizeof(struct platform_device));
}
static int platform_device_add(struct platform_device *p) {
    assert(locks == 3 && p->dev.platform_data == &syna_spi_hw_if && !installed);
    if (fail()) return -ENOMEM;
    installed = 1; return 0;
}
static void platform_device_del(struct platform_device *p) {
    assert(installed && p->dev.platform_data == &syna_spi_hw_if && locks == 3);
    assert(pins[161] && pins[162] && (mode ? (pins[21] && pins[22]) : (vdd.held && avdd.held)));
    installed = 0;
}
static void platform_device_put(struct platform_device *p) {
    assert(!installed && !p->dev.platform_data); --controllers; free(p);
}
"""
CASES = r"""
static void clean(struct spi_device *spi) {
    assert(!syna_spi_device && !syna_spi_hw_if.pdev && spi->controller_data == spi);
    assert(!locks && !installed && !controllers && !vdd.held && !avdd.held);
    assert(!syna_spi_hw_if.bdata_pwr.vdd_reg_dev && !syna_spi_hw_if.bdata_pwr.avdd_reg_dev);
    for (int i = 0; i < 200; ++i) assert(!pins[i]);
    assert(!buf_size && !xfer_count && !xfer && !rx_buf && !tx_buf);
}
int main(void) {
    struct spi_device spi = {.controller_data = &spi}, other = {0};
    int count = 0;
    for (mode = 0; mode <= 2; ++mode) {
        step = fault = 0;
        assert(!syna_spi_probe(&spi));
        int steps = step;
        assert(steps > 15);
        assert(syna_spi_probe(&other) == -EBUSY && !other.controller_data);
        assert(syna_spi_hw_if.bdata_attn.irq_flags == (mode ? 0x2002 : 0x2008));
        for (fail_power = 1; fail_power <= 2; ++fail_power) {
            assert(syna_spi_power_on(&syna_spi_hw_if, true) == -EIO);
            assert(!vdd.on && !avdd.on);
            if (mode) assert(value[21] == (mode == 1) && value[22] == (mode == 1));
        }
        fail_power = 0;
        assert(!syna_spi_power_on(&syna_spi_hw_if, true));
        assert(mode ? (value[21] == (mode == 2) && value[22] == (mode == 2)) : (vdd.on && avdd.on));
        assert(!syna_spi_power_on(&syna_spi_hw_if, false));
        buf_size = xfer_count = 8;
        xfer = malloc(8); tx_buf = malloc(8); rx_buf = malloc(8);
        syna_spi_remove(&spi); clean(&spi);
        for (int i = 1; i <= steps; ++i) {
            step = 0; fault = i;
            int ret = syna_spi_probe(&spi);
            assert(ret < 0);
            if (i == 2 || (i == 3 && !mode)) assert(ret == -EPROBE_DEFER);
            if (i == 3 && mode) assert(ret == -EINVAL);
            clean(&spi);
            step = fault = 0;
            assert(!syna_spi_probe(&spi));
            syna_spi_remove(&spi); clean(&spi); ++count;
        }
    }
    printf("spi probe failures=%d power=6 rebind=%d\n",count,count);
}
"""


def spi_source():
    start = SPI.index("static void syna_spi_remove(")
    remove = SPI[start:SPI.index("\n#else", start)] + "\n" + SPI[SPI.index("\n{", start):SPI.index("\n}", start) + 2]
    return STUBS + functions(SPI, "syna_spi_request_gpio", "syna_spi_release_gpio", "syna_spi_active_pinctrl",
                             "syna_spi_config_gpio", "syna_spi_enable_pwr_gpio", "syna_spi_enable_regulator",
                             "syna_spi_power_on", "syna_spi_get_regulator", "syna_spi_config_psu",
                             "syna_spi_release_psu", "syna_spi_parse_dt", "syna_spi_put_device", "syna_spi_probe"
                             ) + "\n" + remove + CASES


class HbpSpiTests(unittest.TestCase):
    def test_spi(self):
        self.assertEqual(run(spi_source()), "spi probe failures=65 power=6 rebind=65")
