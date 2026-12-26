# SPDX-License-Identifier: GPL-2.0-only
"""Exercise allocation, publication and teardown of the Hummer supply bridge."""
import unittest

from test_charging import GKI, PRELUDE, check
from test_lpm import functions


def bridge_source():
    timing = GKI.index("if (oplus_is_power_off_charging() &&")
    timing = GKI[timing:GKI.index("break;", timing)]
    return PRELUDE + r"""
#include <stdlib.h>
#include <pthread.h>
#define __init
#define __exit
#define WRITE_ONCE(dst, v) ((dst) = (v))
#define IS_ERR(p) ((uintptr_t)(p) >= (uintptr_t)-4095)
#define PTR_ERR(p) ((intptr_t)(p))
#define mutex_lock(l) assert(!pthread_mutex_lock(l))
#define mutex_unlock(l) assert(!pthread_mutex_unlock(l))
#define INIT_WORK(p, f) do { assert(!*(p)); *(p) = 1; } while (0)
#define INIT_DELAYED_WORK INIT_WORK
#define BATT_UPDATE_MAX_MS 5000
#define of_find_node_by_path(n) NULL
#define of_property_read_bool(n,p) false
#define of_node_put(n)
#define kzalloc(n, flags) calloc(1, n)
#define kfree free
#define oplus_mms_put(topic) assert(0)
#define wakeup_source_unregister(source) assert(source == NULL)
struct device { int id; };
struct device_node;
struct power_supply { int refs, registrations; };
struct power_supply_config { void *drv_data; };
struct oplus_gki_device {
    struct power_supply *batt_psy, *usb_psy, *wls_psy;
    struct device *dev;
    int gauge_update_work, wired_online_update_work, keep_wired_online_update_work;
    int retention_checkout_work, usb_phy_suspend_recovery_work, status_keep_clean_work;
    int status_keep_delay_unlock_work;
    int gauge_subs, wired_subs, wls_subs, comm_subs, vooc_subs, ufcs_subs;
    int retention_subs, pps_subs, keep_subs, time_to_full;
    void *status_wake_lock, *main_gauge_topic;
    bool smart_charging_screenoff;
};
static pthread_mutex_t battery_lock = PTHREAD_MUTEX_INITIALIZER;
static struct oplus_gki_device *g_gki_dev;
static struct power_supply supply;
static struct device gauge = {1}, platform = {2};
static int fail, attempts, cancelled, stopped, unregistered, notifications, registered, disabled;
static bool fail_batt;
static struct power_supply *power_supply_get_by_name(const char *name) {
    assert(!strcmp(name, "battery"));
    if (!supply.registrations) return NULL;
    ++supply.refs;
    return &supply;
}
static void power_supply_put(struct power_supply *p) { assert(--p->refs == 0); }
static void power_supply_changed(struct power_supply *p) { assert(p->refs); ++notifications; }
static int batt_psy_desc;
static struct power_supply *power_supply_register(struct device *d, const int *desc,
                                                  struct power_supply_config *cfg) {
    assert(cfg->drv_data && desc == &batt_psy_desc && d);
    if (fail_batt) return (void *)(intptr_t)-EIO;
    assert(!supply.registrations++);
    return &supply;
}
static void power_supply_unregister(struct power_supply *p) {
    assert(!p->refs && p == &supply && --p->registrations == 0);
    ++unregistered;
}
""" + functions(GKI, "oplus_gki_register_battery", "oplus_gki_unregister_battery",
                "oplus_gki_battery_update") + r"""
typedef void (*mms_callback_t)(void);
#define oplus_gki_subscribe_gauge_topic NULL
#define oplus_gki_subscribe_wired_topic NULL
#define oplus_gki_subscribe_wls_topic NULL
#define oplus_gki_subscribe_comm_topic NULL
#define oplus_gki_subscribe_vooc_topic NULL
#define oplus_gki_subscribe_ufcs_topic NULL
#define oplus_gki_subscribe_retention_topic NULL
#define oplus_gki_subscribe_pps_topic NULL
#define oplus_gki_subscribe_keep_topic NULL
static int oplus_mms_wait_topic(const char *name, mms_callback_t fn, struct oplus_gki_device *chip) {
    assert(!fn && chip == g_gki_dev && chip->status_keep_clean_work && chip->status_keep_delay_unlock_work);
    if (++attempts == fail) return -ENOMEM;
    if (!strcmp(name, "gauge")) return oplus_gki_register_battery(chip, &gauge);
    return 0;
}
static void disable_work_sync(int *p) { assert(*p == 1); *p = 0; ++disabled; }
#define disable_delayed_work_sync disable_work_sync
#define oplus_mms_unsubscribe(s) assert(!s && disabled == 6 + CONFIG_OPLUS_CHG_STATE_KEEP)
#define oplus_mms_cancel_waits(c) do { assert((c) == g_gki_dev); ++cancelled; } while (0)
#define oplus_msg_filter_init(f, min, max, func) assert(min == 500 && max == 5000)
#define oplus_msg_filter_stop(f) do { assert(cancelled); ++stopped; } while (0)
static int oplus_chg_gki_driver;
static int platform_driver_register(int *d) {
    assert(d == &oplus_chg_gki_driver);
    if (++attempts == fail) return -ENOMEM;
    ++registered;
    return oplus_gki_register_battery(g_gki_dev, &platform);
}
static void platform_driver_unregister(int *d) {
    assert(d == &oplus_chg_gki_driver && registered-- == 1);
    oplus_gki_unregister_battery(g_gki_dev, &platform);
}
""" + functions(GKI, "oplus_gki_release", "oplus_chg_gki_init", "oplus_chg_gki_exit") + r"""
static void *register_supply(void *data) {
    assert(!oplus_gki_register_battery(g_gki_dev, data));
    return NULL;
}
static int reported(uint64_t elapsed, bool offline) {
    struct { int intval; } value = {9040}, *pval = &value;
#define FORCE_VBUS_5V_TIME 10000
#define KPOC_FORCE_VBUS_MV 5000
#define oplus_is_power_off_charging() offline
#define ktime_get() elapsed
#define ktime_to_ms(t) (t)
    """ + timing + r"""
    return value.intval;
}
int main(void) {
    const int steps = 9 + CONFIG_OPLUS_CHG_STATE_KEEP;
    for (fail = 1; fail <= steps + 1; ++fail) {
        stopped = cancelled = unregistered = attempts = disabled = 0;
        assert(oplus_chg_gki_init() == (fail <= steps ? -ENOMEM : 0));
        if (fail > steps) {
            assert(supply.registrations && g_gki_dev->dev == &gauge);
            oplus_gki_battery_update();
            assert(notifications == 1 && !supply.refs);
        }
        oplus_chg_gki_exit();
        assert(!g_gki_dev && !supply.registrations && !registered);
        assert(cancelled == 1 && stopped == 1 && unregistered == (fail > 1));
    }
    struct oplus_gki_device chip = {};
    g_gki_dev = &chip;
    fail_batt = true;
    assert(oplus_gki_register_battery(&chip, &platform) == -EIO && !chip.batt_psy);
    fail_batt = false;
    supply.registrations = 1;
    assert(!oplus_gki_register_battery(&chip, &platform) && !chip.batt_psy && !supply.refs);
    oplus_gki_unregister_battery(&chip, NULL);
    assert(supply.registrations == 1);
    supply.registrations = 0;
    for (int n = 0; n < 64; ++n) {
        pthread_t a, b;
        assert(!pthread_create(&a, NULL, register_supply, &platform));
        assert(!pthread_create(&b, NULL, register_supply, &gauge));
        assert(!pthread_join(a, NULL) && !pthread_join(b, NULL));
        assert(supply.registrations == 1);
        oplus_gki_unregister_battery(&chip, &platform);
        oplus_gki_unregister_battery(&chip, NULL);
        assert(!supply.registrations && !supply.refs && !chip.batt_psy);
    }
    assert(reported(0, false) == 9040 && reported(9999, true) == 5000);
    assert(reported(10000, true) == 9040);
    assert(reported(1ULL << 31, true) == 9040 && reported(1ULL << 32, true) == 9040);
    printf("unwind=%d concurrent registrations=64\n", steps);
}
"""


class BridgeTest(unittest.TestCase):
    def test_bridge(self):
        for keep in (0, 1):
            self.assertEqual(check(bridge_source(), "-pthread", f"-DCONFIG_OPLUS_CHG_STATE_KEEP={keep}"),
                             f"unwind={9 + keep} concurrent registrations=64")
