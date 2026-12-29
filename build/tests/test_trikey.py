# SPDX-License-Identifier: GPL-2.0-only
"""Exercise Hummer's AK09970 and shared tri-key callbacks with host providers."""
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parents[2]
ROOT = Path(os.getenv("HUMMER_TRIKEY_SRC", BASE / "oplus/kernel/device_info/tri_state_key"))
HALL = (ROOT / "digital_hall_ic/oplus_ak09970.c").read_text()
HEADER = (ROOT / "digital_hall_ic/oplus_ak09970.h").read_text()
CORE = (ROOT / "oplus_tri_key.c").read_text()


def functions(source, *names):
    result = []
    for name in names:
        match = re.search(rf"(?m)^\w[\w *]+\b{name}\([^;{{]*?\)\s*\{{", source)
        if not match:
            raise ValueError(name)
        result.append(source[match.start():source.index("\n}", match.end()) + 2])
    return "\n".join(result) + "\n"


def check(code, *flags):
    with tempfile.TemporaryDirectory() as path:
        exe = Path(path) / "trikey"
        subprocess.run([os.environ.get("HOSTCC", "cc"), "-std=gnu11", "-O1", "-g", "-Wall",
                        "-Wextra", "-Werror", "-Wno-pointer-sign", "-Wno-unused-parameter", "-Wno-unused-but-set-variable",
                        "-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-fno-omit-frame-pointer",
                        "-no-pie", "-pthread", *flags, "-x", "c", "-", "-o", exe], input=code, text=True, check=True)
        subprocess.run([exe], check=True, timeout=20)


PRELUDE = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define TRI_KEY_LOG(...) ((void)0)
#define TRI_KEY_ERR(...) ((void)0)
#define IS_ENABLED(v) (v)
#define READ_ONCE(v) (v)
#define WRITE_ONCE(v, x) ((v) = (x))
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define mutex_lock(m) do { assert(!*(m)); *(m) = 1; } while (0)
#define mutex_unlock(m) do { assert(*(m)); *(m) = 0; } while (0)
#define msleep(v) assert((v) > 0)
typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
enum { UP_STATE, DOWN_STATE, MID_STATE };
enum { DHALL_0, DHALL_1, DHALL_2 };
struct dhall_data_xyz { short hall_x, hall_y, hall_z; int hall_v; u8 st; };
"""

CHIP_DEFS = "\n".join(re.findall(
    r"^#define (?:AK09970_[A-Z0-9_]+|MAX_SQRT_TIME|[XY]B[OR]P_TOL)\b.*", HEADER, re.MULTILINE
)) + "\n" + re.search(r"(?m)^#define MAX_I2C_RETRY_TIME\b.*", HALL).group() + "\n"

BUS = PRELUDE + CHIP_DEFS + r"""
#define I2C_M_RD 1
#define kzalloc(n, flags) calloc(1, n)
#define kfree free
struct i2c_client { int addr; void *adapter; };
struct i2c_msg { int addr, flags, len; u8 *buf; };
struct oplus_dhall_chip { struct i2c_client *client; bool fpga_trans_support; };
static struct i2c_client client = { .addr = 0x10 };
static struct oplus_dhall_chip chip = { .client = &client };
static struct oplus_dhall_chip *g_chip = &chip;
static int ak09970_i2c_mutex, ak09970_getData_mutex;
static int reads, writes, read_rc, write_rc, bad_reads, bad_writes, good_reads, good_writes;
static u8 addr_log[32], val_log[32], frames[256][8];
static int i2c_transfer(void *a, struct i2c_msg *m, int n) {
    assert(ak09970_i2c_mutex && n == 2 && m[0].len == 1 && m[1].flags == I2C_M_RD);
    if (++reads > good_reads && reads <= good_reads + bad_reads) {
        memset(m[1].buf, 0xa5, m[1].len);
        return read_rc;
    }
    memcpy(m[1].buf, frames[*m[0].buf], m[1].len);
    return n;
}
static int i2c_master_send(struct i2c_client *c, char *buf, int n) {
    assert(c == &client && ak09970_i2c_mutex && n >= 2 && n <= 8 && writes < 32);
    addr_log[writes] = buf[0];
    val_log[writes++] = buf[1];
    return writes > good_writes && writes <= good_writes + bad_writes ? write_rc : n;
}
#define ak09970_get_irq_gpio_val(c) 1
""" + functions(HALL, "ak09970_i2c_read_block", "ak09970_i2c_write_block", "ak09970_reset_device",
                "mysqrt", "ak09970_get_data", "ak09970_inttobuff", "ak09970_update_threshold")

BUS_TEST = r"""
int main(void) {
    u8 sample[2] = { 0 };
    frames[0x17][0] = 1;
    frames[0x17][1] = 42;
    for (int rc = -1; rc <= 1; ++rc) {
        read_rc = rc;
        bad_reads = 1;
        reads = 0;
        assert(ak09970_i2c_read_block(&chip, 0x17, sample, 2) == 0);
        assert(reads == 2 && sample[0] == 1 && sample[1] == 42);
        bad_reads = 2;
        reads = 0;
        assert(ak09970_i2c_read_block(&chip, 0x17, sample, 2) == -EIO);
        assert(reads == 2 && sample[0] == 1 && sample[1] == 42);
        write_rc = rc;
        writes = 0;
        bad_writes = 1;
        assert(ak09970_reset_device(&chip) >= 0);
        assert(writes == 3 && addr_log[0] == 0x30 && addr_log[1] == 0x30);
        assert(val_log[0] == 1 && val_log[1] == 1 && addr_log[2] == 0x21 && val_log[2] == 0x2a);
        bad_writes = 2;
        writes = 0;
        assert(ak09970_reset_device(&chip) < 0 && writes == 2);
        assert(addr_log[0] == 0x30 && addr_log[1] == 0x30);
    }
    reads = writes = bad_reads = bad_writes = 0;
    struct dhall_data_xyz sample_xyz = {0};
    memcpy(frames[0x17], (u8[]){1, 0, 12, 0, 4, 0, 3}, 7);
    frames[0x18][0] = 1;
    assert(!ak09970_get_data(&sample_xyz));
    assert(sample_xyz.hall_x == 3 && sample_xyz.hall_y == 4 &&
           sample_xyz.hall_z == 12 && sample_xyz.hall_v == 13);
    frames[0x18][0] = 0;
    frames[0x18][1] = 0x90;
    assert(!ak09970_get_data(&sample_xyz) && sample_xyz.hall_v == 49152);
    for (int p = 0; p < 3; ++p) {
        for (int flag = 0; flag < 2; ++flag) {
            writes = bad_writes = 0;
            assert(ak09970_update_threshold(p, 0, 1, &sample_xyz, flag));
            assert(writes == 4 && addr_log[0] == 0x20 && addr_log[3] == 0x25);
            assert(addr_log[1] == (p == MID_STATE ? 0x23 : 0x22));
            assert(addr_log[2] == (p == MID_STATE ? 0x22 : 0x23));
        }
    }
    frames[0x17][0] = 0;
    assert(ak09970_get_data(&sample_xyz) == -EAGAIN && sample_xyz.hall_v == 49152);
    frames[0x17][0] = 1;
    reads = 0;
    good_reads = 1;
    bad_reads = 2;
    read_rc = 0;
    assert(ak09970_get_data(&sample_xyz) == -EIO && !sample_xyz.st && sample_xyz.hall_v == 49152);
    bad_reads = 0;
    bad_writes = 2;
    write_rc = 1;
    writes = 0;
    good_writes = 1;
    assert(ak09970_reset_device(&chip) == -EIO && writes == 3);
    assert(addr_log[1] == 0x21 && addr_log[2] == 0x21);
    for (int p = 0; p < 3; ++p) {
        for (good_writes = 0; good_writes < 4; ++good_writes) {
            writes = 0;
            assert(!ak09970_update_threshold(p, 0, 1, &sample_xyz, 0));
            assert(writes == good_writes + 2);
        }
        bad_writes = 0;
        bad_reads = 2;
        for (good_reads = 0; good_reads < (p == DOWN_STATE ? 3 : 1); ++good_reads) {
            writes = reads = 0;
            assert(!ak09970_update_threshold(p, 0, 1, &sample_xyz, 0));
            assert(reads == good_reads + 2);
        }
        bad_reads = 0;
        bad_writes = 2;
    }
    assert(!ak09970_getData_mutex && !ak09970_i2c_mutex);
    puts("transport: retries, persistent failures, reset sequence, XYZ/V, six threshold sequences and 17 threshold faults");
}
"""



LIFECYCLE = PRELUDE + CHIP_DEFS + r"""
#define CONFIG_QCOM_PANEL_EVENT_NOTIFIER 1
#define KERNEL_VERSION(a,b,c) ((a)*65536+(b)*256+(c))
#define LINUX_VERSION_CODE KERNEL_VERSION(7,3,0)
#define EPROBE_DEFER 517
#define IS_ERR(p) ((uintptr_t)(p) >= (uintptr_t)-4095)
#define IS_ERR_OR_NULL(p) (!(p) || IS_ERR(p))
#define ERR_PTR(e) ((void *)(intptr_t)(e))
#define PTR_ERR(e) ((long)(e))
#define DHALL_NUM 1
#define mdelay msleep
#define GFP_KERNEL 0
#define TRI_KEY_DEVICE "oplus,hall_tri_state_key"
#define IRQF_TRIGGER_LOW 8
#define IRQF_ONESHOT 0x2000
#define OFFECT_UP "up"
#define OFFECT_DOWN "down"
#define __init
#define mutex_init(m) (*(m) = 0)
#define cmpxchg(p,a,b) ({ __typeof__(*(p)) old = *(p); if (old == (a)) *(p) = (b); old; })
enum { PRIMARY_PANEL, SECONDARY_PANEL, MAX_RETRY_PANEL = 10 };
enum { PANEL_EVENT_NOTIFICATION_PRIMARY, PANEL_EVENT_NOTIFICATION_SECONDARY,
       PANEL_EVENT_NOTIFIER_CLIENT_TRI_STATE_KEY };
enum panel_event_notifier_tag { PRIMARY };
enum { DRM_PANEL_EVENT_BLANK, DRM_PANEL_EVENT_UNBLANK, DRM_PANEL_EVENT_BLANK_LP, DRM_PANEL_EVENT_FOR_TOUCH };
enum { IRQ_NONE, IRQ_HANDLED, DETECTION_MODE_INTERRUPT };
typedef int irqreturn_t;
enum fault {
    OK, FUNCTIONALITY, ALLOC1, ALLOC2, REGULATOR, PINCTRL, PANEL, CHIP_ACTION, SELECT_STATE,
    VDD, VCC, RESET, RESET_FPGA, GPIO_DEFER, GPIO_BUSY, MAP, MAP_ZERO, WS, CORE_ACTION, DTS,
    INPUT, REGISTER_INPUT, INPUT_ACTION, DATA, POSITION, MODE, REQUEST_IRQ, IRQ_ACTION, PROC,
    PROC_ACTION, CHILD, WQ, COOKIE_NULL, COOKIE_ERR, PANEL_ACTION, FAULT_COUNT, WAKE_RETRY, WAKE_FAIL,
    GPIO_FALLBACK, PANEL_FALLBACK, DISABLE_VCC
};
static enum fault fail;
struct device_node { const char *full_name; };
struct device { struct device_node *of_node; };
struct i2c_client { struct device dev; void *adapter, *data; };
struct input_dev { const char *name; bool registered; };
struct device_node panel_node = { "panel" };
struct drm_panel { int id; };
struct proc_dir_entry { int id; };
struct panel_event_notification { int notif_type; struct { bool early_trigger; } notif_data; };
struct monitor_data {
    bool threeaxis_hall_support, health_monitor_support;
    int pm_suspend_count, pm_resume_count, irq_need_dev_resume_all_count;
};
struct dhall_operations { int (*set_detection_mode)(u8); int (*enable_irq)(bool); int (*clear_irq)(void); };
struct extcon_dev_data {
    struct device *dev;
    struct i2c_client *client;
    struct input_dev *input_dev;
    struct dhall_operations *threeaxis_dhall_ops, *dhall_up_ops, *dhall_down_ops;
    bool health_monitor_support, threeaxis_hall_support, bus_ready, enable_esd_check;
    bool secondry_panel_notify, is_suspended;
    struct monitor_data monitor_data;
    struct drm_panel *active_panel, *active_panel_sec;
    int mtx, communicate_test_cnt, register_work, speed_up_work, position, state, dwork, trigger_id;
    struct dhall_data_xyz hall_value, pre_hall_value;
    void *speedup_resume_wq, *notifier_cookie, *notifier_cookie_sec;
    const char *d_name;
    char data_offect_name[8];
};
struct oplus_dhall_chip {
    struct i2c_client *client;
    bool is_power_on, irq_enabled, irq_registered, irq_wake, fpga_trans_support, enable_hidden, is_turn_upside_down;
    unsigned id;
    int irq, irq_gpio, reset_gpio, wait, bias_ratio;
    void *ws, *pctrl, *irq_state, *irq_gpiod;
    int *power_1v8, *power_2v8;
};
static struct oplus_dhall_chip *g_chip;
static struct extcon_dev_data *g_the_chip, *g_hall_dev;
static bool is_has_data_offect, is_has_esd_check;
static int tri_key_mutex, last_position, last_interf;
static int allocations, input, irq, wake, vdd, vcc, ws, wq, cookie, queued, proc, refs;
static int awake, irq_events, wake_tries, action_no, wakes, gpio_fallback;
static int irq_depth, unbalanced, dual_queued, toggles;
static void enable_irq(int n) {
    assert(n == 321 && irq == 1);
    if (irq_depth) --irq_depth;
    else ++unbalanced;
    ++toggles;
}
static void disable_irq_nosync(int n) {
    assert(n == 321 && irq == 1);
    ++irq_depth;
    ++toggles;
}
struct file;
#define __user
#define copy_from_user(d,s,n) (memcpy((d),(s),(n)),0)
#define kstrtoint(buf,b,tmp) (sscanf((buf),"%d",(tmp)) != 1)
#define TRI_KEY_DEBUG(...) ((void)0)
static struct proc_dir_entry dir;
static struct drm_panel lcd;
static int panel_refs;
static struct { void (*fn)(void *); void *p; } stack[16];
static int top;
static void push(void (*fn)(void *), void *p) {
    assert(p && top < 16);
    stack[top].fn = fn; stack[top++].p = p;
}
static void unwind(void) {
    while (top) {
        --top;
        stack[top].fn(stack[top].p);
    }
    assert(!g_chip && !g_the_chip && !g_hall_dev && !tri_key_mutex && !allocations && !input);
    assert(!irq && !wake && !vdd && !vcc && !ws && !wq && !cookie && !queued && !proc && !refs && !panel_refs && !awake);
    action_no = wake_tries = 0;
}
static void release_alloc(void *p) { --allocations; free(p); }
static void *devm_kzalloc(void *dev, size_t size, int flags) {
    if ((!allocations && fail == ALLOC1) || (allocations == 1 && fail == ALLOC2)) return NULL;
    void *p = calloc(1, size); ++allocations; push(release_alloc, p); return p;
}
static int devm_add_action_or_reset(struct device *d, void (*fn)(void *), void *p) {
    static const enum fault phases[] = { PANEL_ACTION, CHIP_ACTION, CORE_ACTION, INPUT_ACTION, IRQ_ACTION, PROC_ACTION };
    assert(action_no < (int)ARRAY_SIZE(phases));
    if (fail == phases[action_no++]) { fn(p); return -ENOMEM; }
    push(fn, p); return 0;
}
#define i2c_set_clientdata(c,p) ((c)->data = (p))
#define i2c_get_clientdata(c) ((c)->data)
#define i2c_check_functionality(c,f) (fail != FUNCTIONALITY)
#define gpio_is_valid(g) ((g) >= 0)
#define of_get_named_gpio(n,s,i) (strstr(s, "reset") ? -ENOENT : 97)
#define devm_regulator_get(d,s) (fail == REGULATOR ? ERR_PTR(-EPROBE_DEFER) : (strstr(s, "2v8") ? &vdd : &vcc))
#define regulator_count_voltages(p) 1
#define regulator_set_voltage(...) 0
#define regulator_set_load(...) 0
static int regulator_enable(int *p) {
    if ((p == &vcc && fail == VCC) || (p == &vdd && fail == VDD)) return -EIO;
    assert(!*p); ++*p; return 0;
}
static int regulator_disable(int *p) {
    assert(!irq && *p == 1); --*p; return (p == &vcc && fail == DISABLE_VCC) ? -EIO : 0;
}
#define devm_pinctrl_get(d) (fail == PINCTRL ? ERR_PTR(-EPROBE_DEFER) : &panel_node)
#define pinctrl_lookup_state(...) (&panel_node)
#define pinctrl_select_state(...) (fail == SELECT_STATE ? -EIO : 0)
#define of_property_read_bool(n,s) (fail == RESET_FPGA && !strcmp(s,"fpga_trans_support"))
#define of_property_read_u32(n,s,p) (*(p) = 0, -EINVAL)
#define devm_gpiod_get(...) (fail == GPIO_DEFER ? ERR_PTR(-EPROBE_DEFER) : fail == GPIO_BUSY ? \
                            ERR_PTR(-EBUSY) : fail == GPIO_FALLBACK ? ERR_PTR(-ENOENT) : &panel_node)
#define devm_gpio_request_one(d,g,f,n) (gpio_fallback++, 0)
#define gpiod_to_irq(p) (fail == MAP ? -EPROBE_DEFER : fail == MAP_ZERO ? 0 : 321)
#define gpio_to_irq(g) 321
#define ak09970_gpio_set_value(...) ((void)0)
#define ak09970_reset_device(c) (fail == RESET || fail == RESET_FPGA ? -EIO : 2)
#define init_waitqueue_head(w) (*(w) = 1)
#define wake_up_interruptible(w) do { assert(*(w)); ++wakes; } while (0)
#define wait_event_interruptible_timeout(w,c,t) do { assert((w) && !(c)); } while (0)
#define wakeup_source_register(...) (fail == WS ? NULL : (++ws, &ws))
#define wakeup_source_unregister(p) do { assert(!irq && !awake && (p) == &ws); --ws; } while (0)
#define __pm_stay_awake(w) (++awake)
#define __pm_relax(w) (--awake)
#define threeaxis_hall_irq_handler(i) do { assert(awake && g_the_chip->bus_ready); ++irq_events; } while (0)
static int request_threaded_irq(int n, void *h, irqreturn_t (*thread)(int,void *), int flags,
                                const char *name, void *data) {
    assert(!irq && n == 321 && flags == (IRQF_TRIGGER_LOW | IRQF_ONESHOT));
    assert(g_the_chip && g_the_chip->input_dev->registered && g_hall_dev == g_the_chip && ws);
    if (fail == REQUEST_IRQ) return -EBUSY;
    ++irq;
    assert(thread(n,data) == IRQ_HANDLED && !awake);
    return 0;
}
static int enable_irq_wake(int n) {
    assert(n == 321 && irq && !wake);
    ++wake_tries;
    if (fail == WAKE_FAIL || (fail == WAKE_RETRY && wake_tries == 1)) return -EIO;
    ++wake; return 0;
}
#define disable_irq_wake(n) (assert((n) == 321 && irq && wake == 1), --wake)
#define free_irq(n,c) do { assert(irq == 1 && !wake && !proc && !wq && input && ws && (c) == g_chip->client); \
    assert(g_chip->irq_enabled == !irq_depth); irq_depth = 0; --irq; } while (0)
#define ak09970_i2c_read_block(c,addr,b,n) ((void)(b),fail == MODE ? -EIO : 0)
#define ak09970_i2c_write_block(...) 0
#define of_find_node_by_name(...) (fail == PANEL_FALLBACK ? NULL : (++refs, &panel_node))
#define of_node_get(n) (++refs, (n))
#define of_node_put(n) do { assert((n) && refs > 0); --refs; } while (0)
#define strscpy(d,s,n) ((void)snprintf((d),(n),"%s",(s)))
#define of_count_phandle_with_args(...) 1
#define of_parse_phandle(...) (++refs, &panel_node)
#define of_drm_find_panel(n) (fail == PANEL ? ERR_PTR(-EPROBE_DEFER) : (++panel_refs, &lcd))
static void drm_panel_put(struct drm_panel *p) {
    if (p) { assert(!cookie && !wq && p == &lcd && panel_refs > 0); --panel_refs; }
}
#define init_parse_dts(d,c) ((c)->health_monitor_support = (c)->threeaxis_hall_support = \
                            !!(c)->threeaxis_dhall_ops, fail == DTS ? -EINVAL : 0)
#define tri_healthinfo_init(...) ((void)0)
#define threeaxis_get_data(c) (fail == DATA ? -EIO : 0)
#define threeaxis_judge_interference(c) ((void)0)
#define threeaxis_get_position(c) (fail == POSITION ? -EIO : 1)
#define threeaxis_reboot_get_position(c) ((c)->position = MID_STATE)
#define threeaxis_reupdata_threshold(c) (fail == POSITION ? -EIO : 1)
#define kzalloc(n,f) calloc(1,n)
#define schedule_work(w) do { assert(*(w)); ++dual_queued; } while (0)
#define INIT_WORK(w,f) do { assert(!*(w)); *(w) = 1; } while (0)
#define set_bit(...) ((void)0)
#define input_allocate_device() (fail == INPUT ? NULL : (++input, calloc(1,sizeof(struct input_dev))))
#define input_register_device(d) (fail == REGISTER_INPUT ? -ENOSPC : ((d)->registered = true, 0))
#define input_free_device(d) do { assert(!(d)->registered); free(d); --input; } while (0)
static void input_unregister_device(struct input_dev *d) {
    assert(!irq && !wq && !proc && g_the_chip && d->registered); free(d); --input;
}
#define proc_mkdir(...) (fail == PROC ? NULL : (++proc, &dir))
#define proc_create(n,m,p,o) (assert(proc && (p) == &dir && irq), fail == CHILD ? NULL : &dir)
#define proc_create_data(n,m,p,o,d) proc_create(n,m,p,o)
#define proc_remove(d) do { assert((d) == &dir && irq && input && !wq); --proc; } while (0)
#define create_singlethread_workqueue(n) (fail == WQ ? NULL : (++wq, &wq))
#define queue_work(q,w) do { assert(wq && (q) == &wq && *(w)); queued = 1; } while (0)
#define cancel_work_sync(w) do { assert(!cookie && wq); queued = 0; } while (0)
#define flush_workqueue(q) assert(!queued)
#define destroy_workqueue(q) do { assert(!queued && !cookie && (q) == &wq); --wq; } while (0)
static void *panel_event_notifier_register(int tag, int handle, void *p,
                   void (*cb)(enum panel_event_notifier_tag,struct panel_event_notification *,void *), void *ctx) {
    assert(wq && !cookie && proc && irq && p == &lcd);
    if (fail == COOKIE_NULL) return NULL;
    if (fail == COOKIE_ERR) return ERR_PTR(-EEXIST);
    ++cookie;
    struct panel_event_notification msg = { .notif_type = DRM_PANEL_EVENT_BLANK };
    cb(PRIMARY,&msg,ctx);
    msg.notif_type = DRM_PANEL_EVENT_UNBLANK;
    msg.notif_data.early_trigger = 1;
    cb(PRIMARY,&msg,ctx);
    assert(queued);
    return &cookie;
}
#define panel_event_notifier_unregister(c) do { assert(wq && (c) == &cookie && cookie == 1); --cookie; } while (0)
#define i2c_add_driver(d) (-EIO)
"""

def lifecycle_source():
    callbacks = re.sub(r"(?m)^#if [^\n]+\n(static (?:int ak09970_i2c_probe|void ak09970_i2c_remove)[^\n]*)"
                       r"\n#else\nstatic [^\n]+\n#endif", r"\1", HALL)
    providers = functions(HALL, "ak09970_set_power", "ak09970_parse_dts", "ak09970_setup_eint",
                          "ak09970_release_chip", "ak09970_irq_handler", "ak09970_release_irq",
                          "ak09970_enable_wake", "ak09970_set_detection_mode", "ak09970_enable_irq",
                          "ak09970_clear_irq", "ak09970_get_irq_state")
    providers += ("static struct dhall_operations ak09970_ops = {ak09970_set_detection_mode, "
                  "ak09970_enable_irq, ak09970_clear_irq};\n")
    platform = functions(CORE, "trikey_dev_get_panel", "trikey_panel_notifier_callback",
                         "oplus_hall_register_notifier", "oplus_hall_unregister_notifier",
                         "oplus_hall_set_detection_mode", "trikey_unregister_input", "trikey_register_input",
                         "trikey_remove_proc", "init_trikey_proc", "trikey_release_threeaxis",
                         "threeaxis_position_state", "trikey_register_threeaxis", "oplus_register_hall", "oplus_hall_irq_handler",
                         "oplus_hall_clear_irq", "oplus_hall_enable_irq", "proc_hall_enable_irq_write")
    driver = functions(callbacks, "ak09970_release_panels", "register_panel_notifier", "ak09970_i2c_probe", "ak09970_i2c_remove",
                       "ak09970_i2c_suspend", "ak09970_i2c_resume", "ak09970_init")
    return LIFECYCLE + providers + platform + driver + r"""
static void set_irq(const char *value) {
    assert(proc_hall_enable_irq_write(NULL,value,1,NULL) == 1);
}
static void check_dual(struct i2c_client *c) {
    struct extcon_dev_data down = {.dev = &c->dev}, up = {.dev = &c->dev};
    struct dhall_operations lower = {0}, upper = {0};
    fail = OK;
    assert(!dual_queued && !g_the_chip);
    assert(!oplus_register_hall("hall_down",&lower,&down));
    assert(!dual_queued && g_hall_dev == &down && g_the_chip != &down);
    assert(!oplus_register_hall("hall_up",&upper,&up));
    assert(dual_queued == 1 && g_the_chip->register_work && !g_the_chip->threeaxis_dhall_ops);
    assert(!g_the_chip->threeaxis_hall_support && g_the_chip->dhall_up_ops == &upper);
    assert(g_the_chip->dhall_down_ops == &lower && !g_the_chip->input_dev);
    assert(oplus_register_hall("three_axis_hall",&ak09970_ops,&down) == -EBUSY);
    g_the_chip->dwork = 1;
    assert(oplus_hall_irq_handler(DHALL_0) == IRQ_HANDLED && dual_queued == 2);
    free(g_the_chip);
    g_the_chip = g_hall_dev = NULL;
}
int main(void) {
    struct i2c_client c = { .dev = {&panel_node} };
    static const int expected[] = {
        0, -EOPNOTSUPP, -ENOMEM, -ENOMEM, -EPROBE_DEFER, -EPROBE_DEFER, -EPROBE_DEFER,
        -ENOMEM, -EIO, -EIO, -EIO, -EIO, -EPROBE_DEFER, -EPROBE_DEFER, -EBUSY,
        -EPROBE_DEFER, -EINVAL, -ENOMEM, -ENOMEM, -EINVAL, -ENOMEM, -ENOSPC, -ENOMEM,
        -EIO, -EIO, -EIO, -EBUSY, -ENOMEM, -ENOMEM, -ENOMEM, -ENOMEM, -ENOMEM, -ENODEV, -EEXIST, -ENOMEM
    };
    assert(ARRAY_SIZE(expected) == FAULT_COUNT && ak09970_init() == -EIO);
    for (int step = 1; step < FAULT_COUNT; ++step) {
        fail = step;
        int ret = ak09970_i2c_probe(&c);
        if (ret != expected[step]) fprintf(stderr, "case=%d actual=%d expected=%d\n",step,ret,expected[step]);
        assert(ret == expected[step]);
        unwind();
        assert(!c.data && !gpio_fallback);
    }
    for (int run = 0; run < 64; ++run) {
        fail = run < 5 ? WAKE_RETRY + run : OK;
        assert(ak09970_i2c_probe(&c) == 0);
        assert(g_chip && g_the_chip == c.data && ws == 1 && irq == 1 && cookie == 1 && panel_refs == 1);
        assert(gpio_fallback == (fail == GPIO_FALLBACK));
        gpio_fallback = 0;
        assert(!g_the_chip->register_work && queued && g_the_chip->bus_ready);
        assert(wake == (fail != WAKE_RETRY && fail != WAKE_FAIL));
        assert(ak09970_irq_handler(321, NULL) == IRQ_NONE);
        assert(oplus_hall_irq_handler(DHALL_0) == IRQ_NONE && !dual_queued);
        toggles = 0;
        set_irq("0"); set_irq("0"); set_irq("1");
        int after_enable = irq_depth;
        set_irq("1"); set_irq("1");
        if (!run)
            fprintf(stderr, "IRQ 0 0 1 depth=%d, subsequent 1 1 warnings=%d, toggles=%d\n",
                    after_enable,unbalanced,toggles);
        assert(!after_enable && !unbalanced && toggles == 2 && ak09970_get_irq_state() == 1);
        for (int i = 0; i < 16; ++i) {
            int before = irq_events;
            set_irq("0"); set_irq("0");
            assert(irq_depth == 1 && !ak09970_get_irq_state());
            assert(!ak09970_i2c_suspend(&c.dev) && !g_the_chip->bus_ready);
            assert(ak09970_irq_handler(321,&c) == IRQ_HANDLED && !awake && irq_events == before);
            assert(!ak09970_i2c_resume(&c.dev) && g_the_chip->bus_ready);
            set_irq("1"); set_irq("1");
            assert(!irq_depth && !unbalanced && ak09970_get_irq_state() == 1);
            assert(ak09970_irq_handler(321,&c) == IRQ_HANDLED && !awake && irq_events == before + 1);
            assert(wake == (fail != WAKE_FAIL));
        }
        assert(wake_tries == (fail == WAKE_FAIL ? 17 : fail == WAKE_RETRY ? 2 : 1));
        assert(g_the_chip->monitor_data.pm_suspend_count == 16);
        assert(g_the_chip->monitor_data.pm_resume_count == 16);
        assert(g_the_chip->monitor_data.irq_need_dev_resume_all_count == 16);
        if (run % 2) set_irq("0");
        ak09970_i2c_remove(&c);
        unwind();
        assert(!c.data);
    }
    assert(wakes == 1024);
    check_dual(&c);
    printf("lifetime: %d failing probes, 64 binds and removes, %d suspend/resumes, balanced resources\n",
           FAULT_COUNT - 1, wakes);
}
"""

SLIDER_INPUT = r"""
#define KEY_F3 61
#define KOBJ_CHANGE 2
struct input_dev { struct { int kobj; } dev; };
static struct input_dev input;
"""

SLIDER_EVENTS = r"""
static int last;
#define input_report_key(d,k,v) do { assert((k) == KEY_F3); if (keys++ % 2 == 0) { \
    assert((v) == g_the_chip->state); last = (v); } else { assert((v) == 0); } } while (0)
#define input_sync(d) (++syncs)
static int notices, last_notice;
static int kobject_uevent_env(int *kobj, int action, char **envp) {
    char expected[24];
    assert(kobj == &input.dev.kobj && action == KOBJ_CHANGE && g_the_chip->mtx);
    assert(g_the_chip->threeaxis_hall_support && g_the_chip->new_posupdate_support);
    assert(last == g_the_chip->state && last != last_notice && keys == syncs);
    snprintf(expected, sizeof(expected), "SWITCH_STATE=%d", last);
    assert(envp[0] && !strcmp(envp[0], expected) && !envp[1]);
    ++notices;
    last_notice = last;
    return 0;
}
"""

def events_source():
    helpers = functions(CORE, "threeaxis_hall_get_data", "oplus_hall_get_data", "threeaxis_get_data",
                        "threeaxis_reboot_get_position", "threeaxis_judge_interference",
                        "threeaxis_hall_update_threshold", "threeaxis_reupdata_threshold",
                        "threeaxis_update_position_V2", "threeaxis_update_position", "threeaxis_get_position",
                        "report_key_value", "threeaxis_position_state", "threeaxis_judge_calibration_data", "threeaxis_hall_irq_handler",
                        "trikey_speedup_resume", "trikey_register_threeaxis", "threeaxis_apply_calibration",
                        "proc_hall_data_calib_write")
    return PRELUDE + SLIDER_INPUT + r"""
#include <pthread.h>
#include <sched.h>
static pthread_mutex_t host_mutex = PTHREAD_MUTEX_INITIALIZER;
#undef mutex_lock
#undef mutex_unlock
#define mutex_lock(m) do { assert(!pthread_mutex_lock(&host_mutex)); assert(!*(m)); *(m) = 1; } while (0)
#define mutex_unlock(m) do { assert(*(m)); *(m) = 0; assert(!pthread_mutex_unlock(&host_mutex)); } while (0)
typedef int64_t s64, ktime_t;
#define ktime_get() 1
#define ktime_to_ms(t) (t)
#define fallthrough __attribute__((fallthrough))
struct work_struct { int ignored; };
struct history_data { int dhall_data0, dhall_data1, state, msecs64, interf_type; struct dhall_data_xyz hall_value; };
struct dhall_operations {
    int (*get_data)(short *);
    int (*get_threeaxis_data)(struct dhall_data_xyz *);
    bool (*update_threeaxis_threshold)(int, short, short, struct dhall_data_xyz *, int);
};
struct extcon_dev_data {
    struct input_dev *input_dev;
    struct dhall_operations *dhall_down_ops, *dhall_up_ops, *threeaxis_dhall_ops;
    struct dhall_data_xyz hall_value, pre_hall_value;
    short dhall_data0, dhall_data1, state;
    bool turn_upside_down_support, health_monitor_support, deformation_interference_support;
    bool threeaxis_hall_support, new_posupdate_support, bus_ready;
    int threeaxis_calib_data[9], position, interf, mtx, irq, default_up_xdata, default_down_xdata;
    int communicate_test_cnt, dnhall_upv, uphall_upv, dnhall_mdv, uphall_mdv, dnhall_dnv, uphall_dnv;
    const char *d_name;
    bool exception_upload_support;
    struct { bool threeaxis_hall_support, health_monitor_support; } monitor_data;
    int interf_exist_sumlimit, interf_exist_zlimit, interf_stable_xlimit, interf_stable_ylimit, interf_stable_zlimit;
};
static struct extcon_dev_data *g_the_chip;
static struct extcon_dev_data *g_hall_dev;
static int tri_key_mutex, sample_step, inverted;
static int last_position = -1, last_interf = -1;
static int invalid_irq, samples, fail_at, not_ready, thresholds, health, keys, syncs;
static bool fail_threshold, concurrent;
""" + SLIDER_EVENTS + r"""
static struct dhall_data_xyz frame;
static int get_frame(struct dhall_data_xyz *out) {
    if (concurrent) {
        assert(g_the_chip->mtx);
        sched_yield();
    }
    ++samples;
    if (fail_at == samples) return -EIO;
    if (not_ready) { --not_ready; return -EAGAIN; }
    *out = frame; frame.hall_x += sample_step; return 0;
}
static bool update(int p, short l, short h, struct dhall_data_xyz *d, int invert) {
    assert(p == g_the_chip->position && d == &g_the_chip->hall_value);
    inverted = invert;
    if (g_the_chip->threeaxis_calib_data[1])
        assert(invert == (g_the_chip->threeaxis_calib_data[0] < 0));
    assert(p == UP_STATE ? l == -3500 && h == -3000 :
           p == MID_STATE ? l == 14000 && h == 14200 : l == 3500 && h == 4000);
    ++thresholds;
    return !fail_threshold;
}
#define disable_irq(n) (++invalid_irq)
#define enable_irq(n) (++invalid_irq)
#define threeaxis_update_position_V1(...) abort()
#define check_deformation_interference_position(...) abort()
#define check_position(...) abort()
#define tri_healthinfo_report(...) (++health)
#define reupdata_threshold(c) abort()
#define devm_add_action_or_reset(...) 0
#define init_parse_dts(...) 0
#define trikey_register_input(...) 0
#define tri_healthinfo_init(...) ((void)0)
#define oplus_hall_set_detection_mode(...) 0
#define init_trikey_proc(...) 0
struct file;
#define __user
#define HALL_CALIB_NUM 128
#define copy_from_user(d,s,n) (memcpy((d),(s),(n)),0)
#define tri_key_exception_report(...) abort()
#define initialCalibValue(...) abort()
#define report_calibration_location(...) abort()
""" + helpers + r"""
static void initial_positions(struct extcon_dev_data template, struct dhall_operations *ops) {
    static const struct { int x, y, pos, state; bool inverted; } positions[] = {
        {  3100,  500, UP_STATE,   1, false }, { 0,  500, MID_STATE, 2, false },
        { -3100,  500, DOWN_STATE, 3, false }, {  3000, 500, MID_STATE, 2, false },
        { -3100, -500, UP_STATE,   1, true  }, { 0, -500, MID_STATE, 2, true  },
        {  3100, -500, DOWN_STATE, 3, true  }, { -3000, 500, MID_STATE, 2, false }
    };
    int invalid = 0;
    for (size_t i = 0; i < ARRAY_SIZE(positions); i++) {
        struct extcon_dev_data chip = template;
        g_the_chip = g_hall_dev = NULL;
        samples = thresholds = inverted = 0;
        frame = (struct dhall_data_xyz){positions[i].x, positions[i].y, 10, 3000, 1};
        assert(!trikey_register_threeaxis(ops, &chip));
        assert(!memcmp(chip.threeaxis_calib_data, template.threeaxis_calib_data, sizeof(chip.threeaxis_calib_data)));
        invalid += chip.position != positions[i].pos || chip.state != positions[i].state ||
                   inverted != positions[i].inverted || samples != 1 || thresholds != 1 ||
                   chip.pre_hall_value.hall_x != frame.hall_x || keys != 0;
        if (i == 1 || i == 2)
            fprintf(stderr, "cold x=%d y=%d state=%d position=%d reads=%d writes=%d\n",
                    frame.hall_x, frame.hall_y, chip.state, chip.position, samples, thresholds);
    }
    struct extcon_dev_data chip = template;
    g_the_chip = g_hall_dev = NULL;
    frame = (struct dhall_data_xyz){-3100,500,10,3000,1};
    chip.turn_upside_down_support = true;
    samples = thresholds = 0;
    not_ready = 1;
    assert(!trikey_register_threeaxis(ops, &chip));
    invalid += samples != 2 || thresholds != 1 || !inverted || chip.state != 1;
    chip = template;
    g_the_chip = g_hall_dev = NULL;
    frame = (struct dhall_data_xyz){0,500,10,3000,1};
    samples = thresholds = 0;
    fail_at = 2;
    int ret = trikey_register_threeaxis(ops, &chip);
    fprintf(stderr, "cold valid first frame, failed second read: ret=%d reads=%d\n", ret,samples);
    invalid += ret || samples != 1 || thresholds != 1;
    fail_at = 0;
    samples = thresholds = 0;
    g_the_chip = &chip;
    fail_threshold = true;
    threeaxis_hall_irq_handler(0);
    fprintf(stderr, "uncalibrated threshold error: key events=%d\n",keys);
    invalid += keys != 0 || thresholds != 1;
    keys = syncs = thresholds = samples = 0;
    const char cal[] = "6000,1000,100,0,7000,100,-6000,1000,100";
    frame = (struct dhall_data_xyz){6000,1000,100,6083,1};
    struct extcon_dev_data before=chip;
    int old_pos=last_position, old_interf=last_interf;
    assert(proc_hall_data_calib_write(NULL,"1,2",3,NULL)==-EINVAL);
    chip.bus_ready=false;
    assert(proc_hall_data_calib_write(NULL,cal,strlen(cal),NULL)==-EAGAIN);
    chip.bus_ready=true;
    fail_at=1;
    assert(proc_hall_data_calib_write(NULL,cal,strlen(cal),NULL)==-EIO);
    fail_at=0;
    frame.hall_x=3100;
    assert(proc_hall_data_calib_write(NULL,cal,strlen(cal),NULL)==-EAGAIN);
    frame.hall_x=6000;
    assert(proc_hall_data_calib_write(NULL,cal,strlen(cal),NULL)==-EIO);
    assert(!memcmp(before.threeaxis_calib_data,chip.threeaxis_calib_data,sizeof(chip.threeaxis_calib_data)));
    assert(chip.position==before.position && chip.interf==before.interf && chip.state==before.state);
    assert(chip.hall_value.hall_x==before.hall_value.hall_x && chip.pre_hall_value.hall_x==before.pre_hall_value.hall_x);
    assert(last_position==old_pos && last_interf==old_interf && !chip.mtx);
    fprintf(stderr, "calibration threshold error: key events=%d writes=%d\n",keys,thresholds);
    invalid += keys != 0 || thresholds != 1;
    fail_threshold = false;
    keys = syncs = thresholds = samples = 0;
    assert(proc_hall_data_calib_write(NULL,cal,strlen(cal),NULL)==(ssize_t)strlen(cal));
    invalid += keys != 2 || thresholds != 1 || chip.state != 1;
    keys = syncs = thresholds = samples = 0;
    frame.hall_x = 3100;
    threeaxis_hall_irq_handler(0);
    fprintf(stderr, "V2 gap: key events=%d reads=%d writes=%d\n",keys,samples,thresholds);
    invalid += keys != 0 || samples != 3 || thresholds != 0 || chip.state != 1;
    keys = syncs = thresholds = samples = 0;
    frame.hall_x = 12000;
    sample_step = 1200;
    chip.interf_stable_xlimit = chip.interf_stable_ylimit = chip.interf_stable_zlimit = 700;
    threeaxis_hall_irq_handler(0);
    fprintf(stderr, "unstable interference: key events=%d reads=%d writes=%d\n",keys,samples,thresholds);
    invalid += keys != 0 || samples != 3 || thresholds != 0 || chip.state != 1;
    keys = syncs = thresholds = samples = health = 0;
    frame.hall_x = -3100;
    sample_step = -2900;
    threeaxis_hall_irq_handler(0);
    assert(keys == 2 && samples == 2 && thresholds == 1 && chip.state == 3);
    sample_step = 0;
    assert(!invalid);
    keys = syncs = thresholds = samples = health = 0;
    g_the_chip = g_hall_dev = NULL;
    last_position = last_interf = -1;
}
static void *events(void *resume) {
    for (int i = 0; i < 512; ++i) {
        if (resume)
            trikey_speedup_resume(NULL);
        else
            threeaxis_hall_irq_handler(0);
    }
    return NULL;
}
int main(void) {
    struct dhall_operations ops = { .get_threeaxis_data = get_frame, .update_threeaxis_threshold = update };
    struct extcon_dev_data chip = { .input_dev = &input, .threeaxis_dhall_ops = &ops,
        .threeaxis_hall_support = true,
        .health_monitor_support = true, .bus_ready = true, .new_posupdate_support = true,
        .default_up_xdata = 3000, .default_down_xdata = 3000,
        .interf_exist_sumlimit = 4000, .interf_exist_zlimit = 2000 };
    initial_positions(chip,&ops);
    assert(notices == 2 && last_notice == 3);
    notices = last_notice = 0;
    g_the_chip = &chip;
    frame = (struct dhall_data_xyz) { 6000, 1000, 100, 6083, 1 };
    fail_at = 1;
    threeaxis_hall_irq_handler(0);
    assert(!invalid_irq);
    assert(samples == 1 && !keys && !thresholds && !chip.threeaxis_calib_data[4] && !chip.mtx);
    fail_at = 0;
    not_ready = 2;
    threeaxis_hall_irq_handler(0);
    assert(samples == 3 && !keys && !thresholds && !chip.mtx);
    not_ready = 1;
    threeaxis_hall_irq_handler(0);
    assert(samples == 5 && keys == 2 && last == 1 && chip.threeaxis_calib_data[0] == 6000);
    frame.hall_x = 0; frame.hall_y = 7000;
    threeaxis_hall_irq_handler(0);
    assert(keys == 4 && last == 2 && chip.threeaxis_calib_data[4] == 7000);
    frame.hall_x = -6000; frame.hall_y = 1000;
    threeaxis_hall_irq_handler(0);
    assert(keys == 6 && last == 3 && chip.threeaxis_calib_data[6] == -6000);
    assert(!health && thresholds == 3 && keys == syncs);
    assert(notices == 3 && last_notice == 3);

    for (int sign = -1; sign <= 1; sign += 2) {
        chip.threeaxis_calib_data[0] = sign * 6000;
        chip.threeaxis_calib_data[6] = -sign * 6000;
        for (int i = 0; i < 90; ++i) {
            int key = 1 + i % 3;
            frame.hall_x = sign * (2 - key) * 6000;
            frame.hall_y = key == 2 ? 7000 : 1000;
            int before = keys;
            threeaxis_hall_irq_handler(0);
            assert(keys == before + 2 && keys == syncs && last == key && !chip.mtx);
        }
    }
    assert(health == 360 && thresholds == 183 && !invalid_irq);
    assert(notices == 183 && last_notice == 3);
    int before = keys, reads = samples;
    chip.bus_ready = false;
    threeaxis_hall_irq_handler(0);
    trikey_speedup_resume(NULL);
    assert(samples == reads && keys == before && !chip.mtx);
    chip.bus_ready = true;
    trikey_speedup_resume(NULL);
    assert(samples == reads + 1 && keys == before && thresholds == 184);
    fail_at = samples + 1;
    threeaxis_hall_irq_handler(0);
    assert(keys == before && thresholds == 184 && !chip.mtx);
    frame.hall_x = 3100;
    fail_at = samples + 2;
    threeaxis_hall_irq_handler(0);
    assert(samples == fail_at && keys == before && thresholds == 184);
    frame.hall_x = 12000;
    fail_at = samples + 2;
    threeaxis_hall_irq_handler(0);
    assert(samples == fail_at && keys == before && thresholds == 184);
    frame.hall_x = 6000;
    fail_threshold = true;
    threeaxis_hall_irq_handler(0);
    assert(keys == before && thresholds == 185 && !chip.mtx && !invalid_irq);
    fail_threshold = false;
    threeaxis_hall_irq_handler(0);
    assert(keys == before + 2 && last == 1 && thresholds == 186 && health == 362);
    pthread_t irq_thread, resume_thread;
    concurrent = true;
    before = keys;
    reads = samples;
    assert(!pthread_create(&irq_thread, NULL, events, NULL));
    assert(!pthread_create(&resume_thread, NULL, events, &chip));
    assert(!pthread_join(irq_thread, NULL) && !pthread_join(resume_thread, NULL));
    assert(keys == before + 1024 && samples == reads + 1024 && keys == syncs);
    assert(thresholds == 186 + 1024 && !chip.mtx && !invalid_irq);
    assert(notices == 184 && last_notice == 1);
    chip.threeaxis_hall_support = false;
    chip.position = DOWN_STATE;
    report_key_value(&chip);
    chip.threeaxis_hall_support = true;
    chip.new_posupdate_support = false;
    chip.position = MID_STATE;
    report_key_value(&chip);
    assert(notices == 184 && chip.state == 2);
    puts("uevent: V2 changes only, no repeats or legacy notifications");
    puts("events: three calibration positions, 180 V2 changes, stale frame faults and 512 IRQ/resume pairs");
}
"""


class TriKey(unittest.TestCase):
    def test_transport(self):
        check(BUS + BUS_TEST)

    def test_lifecycle(self):
        check(lifecycle_source())

    def test_events(self):
        check(events_source())


if __name__ == "__main__":
    unittest.main()
