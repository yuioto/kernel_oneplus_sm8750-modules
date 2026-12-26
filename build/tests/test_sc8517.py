# SPDX-License-Identifier: GPL-2.0-only
"""Check Hummer charge-pump probe, interrupt and I2C paths without using hardware."""
import unittest

from test_charging import CHARGER, PRELUDE, check
from test_lpm import functions
from test_vooc_qos import AP

SC = (CHARGER / "voocphy/phy/oplus_sc8517.c").read_text()

IRQ = PRELUDE + r"""
#define GPIOF_IN 1
#define IRQF_TRIGGER_FALLING 2
#define IRQF_ONESHOT 4
#define EPROBE_DEFER 517
#define ERR(e) ((void *)(intptr_t)(e))
#define IS_ERR_OR_NULL(p) (!(p) || (uintptr_t)(p) >= (uintptr_t)-4095)
#define PTR_ERR_OR_ZERO(p) ((int)(intptr_t)(p))
#define gpio_is_valid(n) ((n) >= 0)
#define voocphy_info(...) ((void)0)
struct device_node { int unused; };
struct device { struct device_node *of_node; };
struct oplus_voocphy_manager {
    struct device *dev;
    int irq_gpio, irq;
    void *pinctrl, *charging_inter_active, *charging_inter_sleep;
};
struct sc8517_device { struct device *dev; struct oplus_voocphy_manager *voocphy; };
struct irqaction { void *thread; };
struct irq_desc { struct irqaction *action; };
struct cpumask { unsigned bits; };
static struct device_node node;
static struct device dev = {&node};
static struct oplus_voocphy_manager manager = { .dev = &dev };
static struct sc8517_device chip = {&dev, &manager};
static struct cpumask online;
#define cpu_online_mask (&online)
#define cpumask_clear(m) ((m)->bits = 0)
#define cpumask_and(m,a,b) ((m)->bits = (a)->bits & (b)->bits)
#define cpumask_empty(m) (!(m)->bits)
#define cpumask_set_cpu(n,m) ((m)->bits |= 1U << (n))
#define cpumask_clear_cpu(n,m) ((m)->bits &= ~(1U << (n)))
#define for_each_possible_cpu(n) for ((n) = 0; (n) < 8; (n)++)
static int failure, gpio, fallback, wake, requested, affinity, symmetric;
static void (*cleanup)(void *);
static unsigned arch_scale_cpu_capacity(unsigned cpu) { return cpu < 6 || symmetric ? 0x700 : 0x766; }
static int of_get_named_gpio(struct device_node *n, const char *key, int i) {
    assert(n == &node && !i);
    if (!strcmp(key, "oplus,irq_gpio")) return gpio;
    assert(!strcmp(key, "oplus_spec,irq_gpio") && gpio != -EPROBE_DEFER);
    return fallback;
}
static int devm_gpio_request_one(struct device *d, int n, unsigned f, const char *name) {
    assert(d == &dev && n == 163 && f == GPIOF_IN && !strcmp(name,"irq_gpio"));
    return failure == 1 ? -EBUSY : 0;
}
static int gpio_to_irq(int n) { assert(n == 163); return failure == 2 ? -EIO : failure == 3 ? 0 : 48; }
static void *devm_pinctrl_get(struct device *d) {
    assert(d == &dev);
    return failure == 4 ? ERR(-EPROBE_DEFER) : &dev;
}
static void *pinctrl_lookup_state(void *p, const char *key) {
    assert(p == &dev);
    if (!strcmp(key,"charging_inter_active")) return failure == 5 ? ERR(-ENOMEM) : &chip;
    assert(!strcmp(key,"charging_inter_sleep"));
    return failure == 6 ? NULL : &node;
}
static int pinctrl_select_state(void *p, void *s) {
    assert(p == &dev && s == &chip);
    return failure == 7 ? -EIO : 0;
}
#define sc8517_interrupt_handler 1
static int devm_request_threaded_irq(struct device *d, int irq, void *handler, int thread,
                                     unsigned flags, const char *name, void *opaque) {
    assert(d == &dev && irq == 48 && !handler && thread && flags == 6);
    assert(!strcmp(name, "voocphy_irq") && opaque == &manager);
    if (failure == 8) return -EBUSY;
    requested++;
    return 0;
}
static int enable_irq_wake(int irq) {
    assert(irq == 48 && requested == 1 && !wake);
    if (failure == 9) return -ENOSYS;
    wake++;
    return 0;
}
static void disable_irq_wake(int irq) { assert(irq == 48 && requested && wake-- == 1); }
static int devm_add_action_or_reset(struct device *d, void (*fn)(void *), void *p) {
    assert(d == &dev && p == &manager && !cleanup);
    if (failure == 10) { fn(p); return -ENOMEM; }
    cleanup = fn;
    return 0;
}
static struct irq_desc *irq_to_desc(int irq) {
    static struct irqaction action;
    static struct irq_desc desc;
    assert(irq == 48 && requested);
    desc.action = failure == 12 ? NULL : &action;
    action.thread = failure == 13 ? NULL : &chip;
    return failure == 11 ? NULL : &desc;
}
static void set_cpus_allowed_ptr(void *t, struct cpumask *mask) {
    assert(t == &chip && !affinity && mask->bits && !(mask->bits & ~online.bits));
    affinity = mask->bits;
}
"""
IRQ_CHECK = r"""
int main(void) {
    static const int errors[] = {0,-EBUSY,-EIO,-EINVAL,-EPROBE_DEFER,-ENOMEM,-EINVAL,
                                 -EIO,-EBUSY,0,-ENOMEM,0,0,0};
    gpio = -EPROBE_DEFER;
    assert(sc8517_irq_register(&chip) == -EPROBE_DEFER);
    gpio = -ENOENT;
    fallback = -EPROBE_DEFER;
    assert(sc8517_irq_register(&chip) == -EPROBE_DEFER);
    fallback = -EINVAL;
    assert(sc8517_irq_register(&chip) == -EINVAL);
    int cases = 0;
    for (failure = 0; failure < (int)ARRAY_SIZE(errors); failure++)
        for (symmetric = 0; symmetric <= 1; symmetric++)
            for (int cpus = 0; cpus <= 255; cpus++) {
                gpio = cpus % 2 ? 163 : -ENOENT;
                fallback = 163;
                online.bits = cpus;
                int rc = sc8517_irq_register(&chip);
                assert(rc == errors[failure]);
                assert(requested == (!rc || failure == 10));
                assert(wake == (!rc && failure != 9));
                assert(affinity == (!rc && failure < 11 && !symmetric ? cpus & 0xc0 : 0));
                if (cleanup) cleanup(&manager);
                assert(!wake);
                requested = affinity = 0;
                cleanup = NULL;
                cases++;
            }
    printf("SC8517 IRQ, wake and CPU affinity checks=%d\n", cases);
    return 0;
}
"""

BLOCK = PRELUDE + r"""
typedef uint8_t u8;
#define SC8517_REG_09 9
#define SC8517_REG_02 2
#define SC8517_REG_04 4
#define DISENABLE_MOS 0x78
#define BIT(n) (1U << (n))
struct oplus_voocphy_manager { struct i2c_client *client; void *priv_data; u8 int_column[6]; };
struct i2c_client { struct oplus_voocphy_manager *data; };
struct sc8517_device { struct oplus_voocphy_manager *voocphy; int i2c_rw_lock, input_imp_node; struct i2c_client *client; };
struct oplus_chg_ic_dev { struct sc8517_device *priv; };
#define i2c_get_clientdata(c) ((c)->data)
#define oplus_chg_ic_get_priv_data(c) ((c)->priv)
#define oplus_imp_node_set_active(p,on) ((p) = (on))
#define mutex_lock(l) assert(!(*(l))++)
#define mutex_unlock(l) assert((*(l))-- == 1)
static int sample[4], reads, sleeps, failures, success, read_status, switches, writes;
static void sc8517_i2c_error(struct oplus_voocphy_manager *chip, bool error) {
    if (!chip) return;
    if (error) failures++; else success++;
}
static void usleep_range(int a, int b) { assert(a == 5000 && b >= a); sleeps++; }
static int i2c_smbus_read_i2c_block_data(struct i2c_client *c, u8 reg, u8 n, u8 *out) {
    assert(c && (reg == 9 || reg == 0x1c) && reads < 4);
    int count = sample[reads++];
    for (int j = 0; j < count && j < n; j++) out[j] = (u8)(0x40 + j);
    return count;
}
static int sc8517_read_byte(struct i2c_client *c, u8 reg, u8 *v) {
    assert(c && reg == 2);
    *v = DISENABLE_MOS;
    return read_status;
}
static int sc8517_write_byte(struct i2c_client *c, u8 reg, u8 v) {
    assert(c && reg == 4 && (v == 0x06 || v == 0x36));
    writes++;
    return 0;
}
static int sc8517_set_chg_enable(struct oplus_voocphy_manager *p, bool on) {
    assert(p && (!on || !read_status));
    switches++;
    return 0;
}
"""
BLOCK_CHECK = r"""
int main(void) {
    struct i2c_client client = {0};
    struct oplus_voocphy_manager manager = { .client = &client };
    struct sc8517_device chip = {&manager, 0, 0, &client};
    struct oplus_chg_ic_dev dev = {&chip};
    u8 buf[6];
    assert(sc8517_read_i2c_block(&client, 9, 6, buf) == -ENODEV);
    client.data = &manager;
    assert(sc8517_read_i2c_block(&client, 9, 6, buf) == -ENODEV);
    manager.priv_data = &chip;
    for (int k = 0; k < 4096; k++) {
        int first = -1;
        for (int i = 0; i < 4; i++) {
            sample[i] = ((k >> (3*i)) & 7) - 1;
            if (sample[i] == 6 && first < 0) first = i;
        }
        reads = sleeps = failures = success = 0;
        memset(manager.int_column, 0xff, sizeof(manager.int_column));
        assert(sc8517_get_int_value(&manager) == (first >= 0 ? 0x41 : 1));
        assert(success == (first >= 0) && failures == (first < 0));
        assert(reads == (first < 0 ? 4 : first + 1) && sleeps == reads - 1);
        assert(!chip.i2c_rw_lock);
        for (int i = 0; i < 6; i++)
            assert(manager.int_column[i] == (first < 0 ? i == 1 : 0x40 + i));
    }
    read_status = -EREMOTEIO;
    assert(sc8517_cp_set_work_start(&dev, true) == -EREMOTEIO && !writes && !switches);
    assert(!sc8517_cp_set_work_start(&dev, false) && writes == 1 && switches == 1);
    read_status = 0;
    assert(!sc8517_cp_set_work_start(&dev, true) && writes == 2 && switches == 2);
    puts("SC8517 block transactions=4096, failed status reads and stop checked");
    return 0;
}
"""


class Sc8517Tests(unittest.TestCase):
    def test_irq(self):
        check(IRQ + functions(AP, "update_highcap_mask") +
              functions(SC, "sc8517_irq_gpio_init", "sc8517_disable_irq_wake", "sc8517_irq_register") + IRQ_CHECK)

    def test_transfer(self):
        check(BLOCK + functions(SC, "sc8517_read_block_unlocked", "sc8517_read_i2c_block",
                                "sc8517_get_int_value", "sc8517_cp_set_work_start") + BLOCK_CHECK)
