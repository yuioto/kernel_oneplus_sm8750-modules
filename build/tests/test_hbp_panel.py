# SPDX-License-Identifier: GPL-2.0-only
"""Follow an HBP blank, PM suspend, resume and early unblank through real callbacks."""
import re
import unittest

from test_charging import check, declaration
from test_hbp import PM, PROC, SPI, TOUCH
from test_hbp_frames import CORE, HEADER, STUBS, SYSFS
from test_lpm import functions

PANEL = r"""
#define __user
static char *strim(char *s) {
    s += strspn(s, " \t\n");
    size_t n = strlen(s);
    while (n && strchr(" \t\n", s[n-1])) s[--n] = 0;
    return s;
}
static int kstrtoint(char *s, int base, int *out) {
    char *end;
    long v = strtol(s, &end, base);
    if (end == s || *end || v > INT_MAX || v < INT_MIN) return -EINVAL;
    *out = (int)v; return 0;
}
#undef TPD_INFO
#define TPD_INFO(...) do { if (0) printf(__VA_ARGS__); } while (0)
#define POWER_ALIVE_AT_SUSPEND
#define RESET_ON_RESUME
#define RESUME_EARLY_UNBLANK
#define DC_GESTURE_TYPE_ENABLE 42
#define DC_TOUCH_AND_HOLD 43
#define SIG_DISPLAY_ON 44
#define SIG_DISPLAY_OFF 45
#define FWUPDATE_BL_MAX 5
#define ATOMIC_GET(v) (v)
#define ATOMIC_SET(v,n) ((v) = (n))
#define reset_healthinfo_time_counter(p) (*(p) = 0)
#define syna_dev_fw_update_in_bl(t) assert(0)
#define syna_dev_enter_normal_sensing(t) (-ENOSYS)
#define syna_dev_disable_hbp_mode(t) 0
#define syna_dev_set_up_app_fw(t) 0
#define syna_dev_free_input_events(t) ((void)0)
#define syna_dev_set_fingerprint_enable(t,v) ((void)0)
#define syna_dev_set_gesture_type(t,v) 0
#define syna_pal_sleep_ms(n) assert(0)
#define syna_dev_disable_lbp_mode(t) (++lbp, 0)
#define touch_call_notifier_fp(t,i) ((void)0)
#define file_inode(f) ((f)->tcm)
#define PDE_DATA(p) (p)
#define copy_from_user(d,s,n) (memcpy(d,s,n), 0)
#define copy_to_user(d,s,n) (memcpy(d,s,n), 0)
#define gpio_is_valid(n) ((n)>=0)
#define gpio_get_value_cansleep(n) 1
#define kmalloc(size,gfp) malloc(size)
#define kfree free
#define syna_tcm_get_message_crc(d) 0
#define syna_tcm_get_extra_rc_byte(d) 0
typedef uint64_t u64;
struct fp_underscreen_info { int ignored; };
struct platform_device { struct device dev; };
struct file { struct syna_tcm *tcm; };
enum panel_event_notifier_tag { PRIMARY };
enum { DRM_PANEL_EVENT_UNBLANK, DRM_PANEL_EVENT_BLANK, DRM_PANEL_EVENT_BLANK_LP,
       DRM_PANEL_EVENT_FPS_CHANGE, DRM_PANEL_EVENT_FOR_TOUCH };
struct panel_event_notification { int notif_type; struct { bool early_trigger; } notif_data; };
static int on, off, resets, lbp, waits, expired, interrupted;
static bool syna_cdev_stopping;
static void syna_speedup_resume(struct work_struct *work);
static void queue_work(void *wq, struct work_struct *work) {
    assert(wq == work);
    work->pending = true;
}
static void flush_workqueue(struct work_struct *work) {
    if (work->pending) {
        work->pending = false;
        syna_speedup_resume(work);
    }
}
static void syna_send_signal(struct syna_tcm *t, int sig) {
    assert(sig == SIG_DISPLAY_ON || sig == SIG_DISPLAY_OFF);
    if (sig == SIG_DISPLAY_ON) ++on; else ++off;
}
static int syna_tcm_reset(struct tcm_dev *d) {
    assert(registered && !depth && !wake_depth);
    d->is_sleep = false;
    ++resets;
    return 0;
}
enum scenario { READY, MID_WAIT, NEVER, STOP, SIGNAL } action;
#define msecs_to_jiffies(ms) (ms)
#define wait_event_interruptible_timeout(q,condition,ticks) ({ \
    assert((ticks) == 200 && !(condition)); \
    ++waits; \
    int before = (q); \
    if (action == MID_WAIT) daemon_write(tcm, "5"); \
    if (action == STOP) begin_remove(tcm); \
    long ret = 1; \
    if (action == SIGNAL) { ++interrupted; ret = -EINTR; } \
    else if ((q) == before || !(condition)) { ++expired; ret = 0; } \
    ret; })
"""

FIELDS = r"""
    struct platform_device *pdev;
    int daemon_state, driver_current_state, fb_ready, pwr_state, gesture_type, touch_and_hold;
    bool is_connected, syna_screenon_fingerprint_mode, slept_in_early_suspend, under_water;
    bool fingerprint_not_report_in_suspend, tp_data_record_support, differ_read_every_frame;
    bool is_fp_down, probe_done, char_dev_ref_count, fp_active, fp_prevent, under_water_detect;
    struct work_struct speed_up_work, *speedup_resume_wq;
    pthread_mutex_t mutex;
    struct list_head frame_fifo_queue;
    unsigned fifo_remaining_frame, frame_over_cnt_report_en, wait_frame;
"""

TESTS = r"""
static void notify(struct syna_tcm *t, int type, bool early) {
    struct panel_event_notification n = {type, {early}};
    ts_panel_notifier_callback(PRIMARY, &n, t);
}
static void status(struct syna_tcm *t, int power, bool lpwg, bool irq, bool queued) {
    struct tcm_power_state_info p = {};
    struct tcm_driver_state_info d = {};
    unsigned len = 0;
    assert(!syna_cdev_ioctl_get_driver_status(t, (void *)&d, sizeof(d), &len));
    assert(len == sizeof(d) && !d.hw_resetting);
    assert(!syna_cdev_ioctl_get_power_status(t, (void *)&p, sizeof(p), &len));
    assert(len == sizeof(p) && p.driver_req_mode == (power == LOW_PWR));
    assert(d.power_state == power && d.lpwg_enabled == lpwg && d.irq_enabled == irq);
    assert(p.power_state == power && p.lpwg_enabled == lpwg && p.irq_enabled == irq);
    assert(t->fifo_remaining_frame == queued);
    if (queued) {
        syna_pal_mutex_lock(&g_fifo_queue_mutex);
        struct fifo_queue *f = list_first_entry(&t->frame_fifo_queue, struct fifo_queue, next);
        assert(f->data_length == sizeof(p) + 3);
        assert(f->fifo_data[0] == REPORT_POWER_STATE_INFO && f->fifo_data[1] == sizeof(p));
        assert(!f->fifo_data[2] && !memcmp(f->fifo_data + 3, &p, sizeof(p)));
        syna_pal_mutex_unlock(&g_fifo_queue_mutex);
        syna_cdev_clean_queue(t);
    }
}
int main(void) {
    struct syna_hw_interface hw = {
        .bdata_attn = {.irq_gpio = 162, .irq_flags = 0x2008, .irq_en_mutex = PTHREAD_MUTEX_INITIALIZER},
        .ops_enable_irq = syna_spi_enable_irq,
    };
    struct tcm_dev fw = {.hw_if = &hw};
    struct syna_tcm t = {.hw_if = &hw, .health_monitor_support = true, .tcm_dev = &fw,
        .pwr_state = PWR_ON, .is_connected = true, .probe_done = true, .char_dev_ref_count = true,
        .mutex = PTHREAD_MUTEX_INITIALIZER, .speedup_resume_wq = &t.speed_up_work,
        .frame_fifo_queue = {&t.frame_fifo_queue, &t.frame_fifo_queue}};
    struct platform_device dev = {{&t}};
    t.pdev = &dev;
    map_irq = 99;
    assert(!syna_dev_request_irq(&t));
    status(&t, PWR_ON, false, true, false);
    struct file state_node = {&t};
    char record[64];
    memset(record, ' ', sizeof(record));
    record[63] = '1';
    assert(proc_daemon_state_write(&state_node, record, 64, NULL) == 64);
    assert(t.daemon_state == STATE_START);
    assert(!proc_daemon_state_write(&state_node, "", 0, NULL) && t.daemon_state == STATE_START);
    assert(proc_daemon_state_write(&state_node, "5x", 2, NULL) == 2 && t.daemon_state == STATE_START);
    int cycles = 0;
    for (int i = 0; i < 16; ++i) {
        action = (enum scenario[]){READY, MID_WAIT, NEVER, SIGNAL}[i % 4];
        daemon_write(&t, action == READY ? "5" : "1");
        int event = i & 4 ? DRM_PANEL_EVENT_BLANK_LP : DRM_PANEL_EVENT_BLANK;
        notify(&t, event, true);
        notify(&t, event, false);
        notify(&t, event, event == DRM_PANEL_EVENT_BLANK);
        assert(t.sub_pwr_state == SUB_PWR_SUSPEND_DONE && wake_depth == 1 && !depth);
        assert(off == cycles + 1 && on == cycles && t.wait_frame == (unsigned)cycles + 1);
        status(&t, LOW_PWR, true, true, true);
        if (i & 8) {
            t.touch_and_hold = 0;
            syna_dev_update_lpwg_mode(&t);
            assert(!wake_depth && depth == 1 && fw.is_sleep);
            status(&t, LOW_PWR, false, false, false);
        }
        assert(!syna_spi_suspend(&dev.dev) && !t.bus_ready && wake_depth == !(i & 8));
        assert(!syna_spi_resume(&dev.dev) && t.bus_ready && !wake_depth && depth == !!(i & 8));
        notify(&t, DRM_PANEL_EVENT_UNBLANK, true);
        assert(t.speed_up_work.pending);
        flush_workqueue(t.speedup_resume_wq);
        notify(&t, DRM_PANEL_EVENT_UNBLANK, false);
        assert(!t.speed_up_work.pending && t.sub_pwr_state == SUB_PWR_RESUME_DONE);
        assert(!wake_depth && !depth && !fw.is_sleep && !t.slept_in_early_suspend);
        ++cycles;
        assert(on == cycles && off == cycles && resets == cycles && lbp == cycles);
        status(&t, PWR_ON, !(i & 8), true, false);
    }
    assert(writes == cycles && reports == 2 * cycles && !exceptions);
    daemon_write(&t, "1");
    action = STOP;
    notify(&t, DRM_PANEL_EVENT_BLANK, true);
    notify(&t, DRM_PANEL_EVENT_UNBLANK, true);
    assert(!t.speed_up_work.pending && on == cycles && off == cycles);
    assert(!t.fifo_remaining_frame && !wake_depth && !depth && t.pwr_state == PWR_ON);
    syna_dev_release_irq(&t);
    assert(!registered && !hw.bdata_attn.irq_id);
    printf("panel cycles=%d waits=%d expired=%d interrupted=%d\n", cycles, waits, expired, interrupted);
}
"""


def panel_source():
    pm = PM.replace("#define SUB_PWR_SUSPEND_DONE 2", "")
    pm = pm.replace("struct syna_hw_interface {", """struct syna_hw_rst_data { int reset_gpio, reset_on_state; };
struct syna_hw_interface {
    struct syna_hw_rst_data bdata_rst;
    void (*ops_hw_reset)(struct syna_hw_interface *);
""")
    pm = pm.replace("struct tcm_dev {", """struct work_struct { bool pending; };
struct tcm_dev {
    struct syna_hw_interface *hw_if;
    int firmware_flashing, firmware_mode_count;
""")
    pm = pm.replace("struct syna_tcm {", "struct syna_tcm {" + FIELDS)
    pm = pm.replace("unsigned pm_suspend_count", """unsigned bus_not_ready_event_count, bus_not_ready_notify_count;
    unsigned bus_not_ready_off_early_event_count, bus_not_ready_off_event_count;
    unsigned bus_not_ready_tp_suspend_count, pm_suspend_count""")
    pm = re.sub(r"(?m)^static void syna_dev_update_lpwg_status\(.*$", "", pm)
    pm = pm.replace("assert(id == 9 && !mode);", "if (id != 9) { *result = 0; return 0; }\n    assert(!mode);")
    queue = STUBS[STUBS.index("#define U8_MAX"):STUBS.index("struct syna_hw_rst_data")]
    pm = pm.replace("struct syna_hw_attn_data {", "#define LEGACY 0\n" + queue + "\nstruct syna_hw_attn_data {")
    sysfs = SYSFS.read_text()
    constants = "\n".join(re.findall(
        r"(?m)^#define (?:FIFO_QUEUE_MAX_FRAMES|SEND_MESSAGE_HEADER_LENGTH|"
        r"TCM_MSG_CRC_LENGTH|TCM_EXTRA_RC_LENGTH)\s+.*", sysfs + "\n" + CORE))
    power = re.search(r"(?m)^\s*REPORT_POWER_STATE_INFO\s*=\s*(\w+)", CORE)[1]
    enums = [declaration(HEADER, "enum " + name) for name in
             ("power_state", "sub_power_state", "driver_state", "driver_req_mode",
              "daemon_states", "FingerprintEnableBit")]
    teardown = functions(TOUCH, "syna_dev_teardown")
    stopping = teardown[teardown.index("WRITE_ONCE("):teardown.index("#ifdef HAS_SYSFS_INTERFACE")]
    return "\n".join([pm, PANEL, constants, *enums, f"#define REPORT_POWER_STATE_INFO {power}",
                      declaration(CORE, "struct tcm_power_state_info"),
                      declaration(CORE, "struct tcm_driver_state_info"),
                      declaration(sysfs, "struct fifo_queue"),
                      functions(sysfs, "syna_cdev_insert_fifo", "syna_cdev_clean_queue",
                                "syna_cdev_power_state", "syna_cdev_ioctl_get_power_status",
                                "syna_cdev_ioctl_get_driver_status", "syna_cdev_queue_power_state",
                                "syna_cdev_update_power_state_report_queue"),
                      functions(SPI, "syna_spi_enable_irq"),
                      functions(TOUCH, "syna_dev_set_irq_wake", "syna_dev_pm_mask_irq",
                                "syna_dev_update_lpwg_status", "syna_dev_enable_lowpwr_gesture",
                                "syna_dev_request_irq", "syna_dev_release_irq",
                                "syna_spi_suspend", "syna_spi_resume"),
                      functions(PROC, "proc_daemon_state_write", "syna_dev_update_lpwg_mode"),
                      """static void daemon_write(struct syna_tcm *t, const char *s) {
    struct file f = {t};
    assert(proc_daemon_state_write(&f, s, 1, NULL) == 1);
}
static void begin_remove(struct syna_tcm *tcm) {""", stopping, "}",
                      functions(TOUCH, "syna_dev_enter_lowpwr_sensing", "syna_dev_resume",
                                "syna_speedup_resume", "syna_dev_suspend", "syna_dev_early_suspend",
                                "ts_panel_notifier_callback"), TESTS])


class HbpPanel(unittest.TestCase):
    def test_blank_resume(self):
        self.assertEqual(check(panel_source(), "-pthread", "-Wno-unused-parameter"),
                         "panel cycles=16 waits=13 expired=4 interrupted=4")
