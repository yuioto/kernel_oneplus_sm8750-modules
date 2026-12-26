# SPDX-License-Identifier: GPL-2.0-only
"""Run the HBP FIFO's real C handlers against a controlled clock and user buffer."""
import os
import re
import unittest
from pathlib import Path

from test_charging import check, declaration
from test_hbp import HBP, LOCKS
from test_lpm import functions

SYSFS = HBP / "syna_tcm2_sysfs.c"
CORE = (HBP / "tcm/synaptics_touchcom_core_dev.h").read_text()
HEADER = (HBP / "syna_tcm2.h").read_text()
RUNTIME = (HBP / "syna_tcm2_runtime.h").read_text()

STUBS = LOCKS + r"""
#include <endian.h>
#include <sched.h>
#define ENABLE_EXTERNAL_FRAME_PROCESS
#define _EINVAL (-EINVAL)
#define ERESTARTSYS 512
#define U8_MAX UINT8_MAX
#define U16_MAX UINT16_MAX
#define REPLACE_KTIME
#define ktime_get_real_ts64(p) ((void)(p))
#define mb() ((void)0)
#define GFP_KERNEL 0
#define HEALTH_REPORT 1
#define struct_size(p,m,n) (sizeof(*(p)) + (n) * sizeof((p)->m[0]))
#define cpu_to_le32 htole32
typedef uint32_t __le32;
struct timespec64 { long tv_sec, tv_nsec; };
typedef pthread_mutex_t syna_pal_mutex_t;
static pthread_mutex_t g_fifo_queue_mutex = PTHREAD_MUTEX_INITIALIZER;
static _Thread_local bool locked;
#undef syna_pal_mutex_lock
#undef syna_pal_mutex_unlock
#define syna_pal_mutex_lock(m) do { assert(!locked); mutex_lock(m); locked = true; } while (0)
#define syna_pal_mutex_unlock(m) do { assert(locked); locked = false; mutex_unlock(m); } while (0)
#undef READ_ONCE
#undef WRITE_ONCE
#define READ_ONCE(x) __atomic_load_n(&(x), __ATOMIC_RELAXED)
#define WRITE_ONCE(x,y) __atomic_store_n(&(x),(y),__ATOMIC_RELAXED)

struct list_head { struct list_head *next, *prev; };
#define LIST_HEAD(h) struct list_head h = { &(h), &(h) }
#define list_empty(h) (assert(LEGACY || locked), (h)->next == (h))
#define list_first_entry(h,t,m) (assert(locked && !list_empty(h)), container_of((h)->next,t,m))
#define list_for_each_entry_safe(f,tmp,h,m) \
    for ((f) = container_of((h)->next,typeof(*(f)),m); \
         &(f)->m != (h) && ((tmp) = container_of((f)->m.next,typeof(*(tmp)),m),1); (f) = (tmp))
static void list_add_tail(struct list_head *n, struct list_head *h) {
    assert(locked);
    n->next = h; n->prev = h->prev; h->prev->next = n; h->prev = n;
}
static void list_del(struct list_head *n) {
    assert(locked);
    n->prev->next = n->next; n->next->prev = n->prev;
}
#if !LEGACY
static void list_splice_init(struct list_head *src, struct list_head *dest) {
    assert(locked && list_empty(dest));
    if (list_empty(src)) return;
    dest->next = src->next; dest->prev = src->prev;
    dest->next->prev = dest; dest->prev->next = dest;
    src->next = src->prev = src;
}
#endif

struct syna_hw_rst_data { int reset_gpio, reset_on_state; };
struct syna_hw_interface {
    struct { bool irq_enabled; } bdata_attn;
    struct syna_hw_rst_data bdata_rst;
};
#if !LEGACY
#define __user
#define gpio_is_valid(n) ((n) >= 0)
static int reset_level, reads;
static int gpio_get_value_cansleep(int pin) { assert(pin == 161); ++reads; return reset_level; }
#endif
struct tcm_dev { struct syna_hw_interface *hw_if; };
struct syna_tcm {
    struct list_head frame_fifo_queue;
    unsigned fifo_remaining_frame, use_short_frame_waiting;
    int frame_over_cnt_report_en, pwr_state, monitor_data;
    bool health_monitor_support, is_connected, lpwg_enabled;
    struct tcm_dev *tcm_dev;
    atomic_uint wait_frame;
};
static bool syna_cdev_stopping, fail_alloc, fail_in, fail_out, stop_on_alloc;
static int g_sysfs_extra_bytes_read, change_extra = -1;
static atomic_uint allocations, live, copies, crc_calls, rc_calls;
static unsigned high_water, dropped;
static void tp_healthinfo_report(void *data, int kind, const char *value) {
    assert(locked && kind == HEALTH_REPORT);
    if (!strcmp(value, "fifo_remaining_frame_over_cnt")) ++high_water;
    else { assert(!strcmp(value, "FIFO_QUEUE_MAX_CNT")); ++dropped; }
}
static unsigned short syna_tcm_get_message_crc(struct tcm_dev *dev) {
    assert(dev); ++crc_calls; return 0x8d27;
}
static unsigned char syna_tcm_get_extra_rc_byte(struct tcm_dev *dev) {
    assert(dev); ++rc_calls; return 0x59;
}
static void *kmalloc(size_t n, int flags) {
    assert(LEGACY || !locked);
    ++allocations;
    if (fail_alloc) return NULL;
    if (stop_on_alloc) syna_cdev_stopping = true;
    if (change_extra >= 0) g_sysfs_extra_bytes_read = change_extra;
    void *p = malloc(n);
    assert(p); memset(p, 0xa5, n); ++live;
    return p;
}
static void kfree(void *p) {
    assert(LEGACY || !locked);
    if (p) { assert(live); --live; free(p); }
}
#if LEGACY
static void *syna_pal_mem_alloc(unsigned n, unsigned size) {
    void *p = kmalloc(n * size, 0);
    if (p) memset(p, 0, n * size);
    return p;
}
#define syna_pal_mem_free kfree
#endif
static unsigned copy_from_user(void *d, const void *s, unsigned n) {
    if (fail_in) return n;
    memcpy(d,s,n); return 0;
}
static unsigned copy_to_user(void *d, const void *s, unsigned n) {
    if (fail_out) return n;
    memcpy(d,s,n); return 0;
}
static void *track_copy(void *d, const void *s, size_t n) {
    assert(LEGACY || !locked);
    ++copies; return memcpy(d,s,n);
}
#define memcpy track_copy
static unsigned long jiffies;
static unsigned wait_calls;
static long wait_budget[3];
enum { TIMEOUT, SIGNAL, READY, STOP, DRAIN, STOP_READY } wait_action;
static long simulate_wait(struct syna_tcm *t, long ticks);
#define msecs_to_jiffies(ms) ((unsigned long)(ms))
#define wake_up_interruptible(q) do { assert(!locked); ++*(q); } while (0)
#define wait_event_interruptible_timeout(q,condition,ticks) ({ \
    assert(!locked && &(q) == &tcm->wait_frame); \
    long result_ = (condition) ? 1 : simulate_wait(tcm, ticks); \
    if (result_ > 0) assert(condition); \
    if (wait_action == DRAIN && wait_calls == 1) syna_cdev_clean_queue(tcm); \
    result_; })
static void syna_cdev_clean_queue(struct syna_tcm *tcm);
"""

TESTS = r"""
#undef memcpy
static struct syna_hw_interface hw;
static struct tcm_dev dev = {&hw};
static struct syna_tcm t = { .is_connected = true, .tcm_dev = &dev, .health_monitor_support = true,
    .frame_fifo_queue = { &t.frame_fifo_queue, &t.frame_fifo_queue } };
static unsigned char data[U16_MAX + U8_MAX + 4], payload[U16_MAX];
static void report(unsigned code, unsigned len) {
    struct tcm_buffer event = { .buf = len ? payload : NULL, .buf_size = len, .data_length = len };
    syna_cdev_update_report_queue(&t, code, &event);
}
static long simulate_wait(struct syna_tcm *tc, long ticks) {
    assert(tc == &t && wait_calls < ARRAY_SIZE(wait_budget));
    wait_budget[wait_calls++] = ticks;
    if (wait_action == SIGNAL) return -ERESTARTSYS;
    if (wait_action == TIMEOUT) { jiffies += ticks; return 0; }
    if (wait_action != STOP) report(0x40 + wait_calls, 1);
    if (wait_action == STOP || wait_action == STOP_READY) syna_cdev_stopping = true;
    jiffies += 3;
    return ticks > 3 ? ticks - 3 : 1;
}
static void clean(void) {
    syna_cdev_clean_queue(&t);
    assert(!locked && !live && !t.fifo_remaining_frame && t.frame_fifo_queue.next == &t.frame_fifo_queue);
}
static void pop(unsigned size) {
    unsigned length = UINT_MAX;
    memset(data, 0, 4);
    assert(syna_cdev_ioctl_check_frame(&t,data,sizeof(data),4) == 4);
    assert(syna_pal_le4_to_uint(data) == t.fifo_remaining_frame);
    memset(data, 0, 4); data[size < 4 ? 4 : size] = 0xbc;
    assert(syna_cdev_ioctl_get_frame(&t, data, sizeof(data), &length) == (int)size);
    assert(!locked && length == size && data[size < 4 ? 4 : size] == 0xbc);
}
static void wire(void) {
    const unsigned sizes[] = {0,1,257,65535};
    for (unsigned i = 0; i < sizeof(payload); ++i) payload[i] = 13 * i + 7;
    for (unsigned i = 0; i < ARRAY_SIZE(sizes); ++i) {
        unsigned n = sizes[i];
        for (unsigned extra = 0; extra <= U8_MAX; ++extra) {
            g_sysfs_extra_bytes_read = extra;
            unsigned before = allocations, wakes = t.wait_frame, moves = copies, crc = crc_calls, rc = rc_calls;
            report(extra, n);
            assert(allocations - before == (LEGACY ? 3U + !!extra : 1U));
            assert(copies - moves == !!n + (LEGACY ? 1U + (extra >= 2) : 0U));
            assert(crc_calls - crc == (extra >= 2) && rc_calls - rc == (extra >= 3));
            assert(t.wait_frame == wakes + 1 && t.fifo_remaining_frame == 1);
            pop(3+n+extra);
            assert(!live && !t.fifo_remaining_frame && data[0] == extra);
            assert(data[1] == (n & 255) && data[2] == (n >> 8) && !memcmp(data+3,payload,n));
            for (unsigned j = 0; j < extra; ++j) {
                unsigned expected = extra < 2 ? 0 : j == 0 ? 0x27 : j == 1 ? 0x8d : j == 2 ? 0x59 : 0;
                assert(data[3+n+j] == expected);
            }
        }
    }
    for (int mode = 0; mode < 3; ++mode)
        for (int bits = 0; bits < 16; ++bits)
            for (int present = 0; present < 3; ++present) {
                t.pwr_state = bits & 3; t.lpwg_enabled = bits & 4; hw.bdata_attn.irq_enabled = bits & 8;
                t.tcm_dev = present ? &dev : NULL; dev.hw_if = present == 2 ? &hw : NULL;
                unsigned before = allocations, wakes = t.wait_frame, moves = copies;
                if (mode == 2) syna_cdev_update_doze_state_report_queue(&t);
                else syna_cdev_update_power_state_report_queue(&t, mode == 1);
                assert(allocations - before == (LEGACY ? 3 : 1) && copies - moves == (LEGACY ? 2 : 1));
                assert(t.wait_frame == wakes + (mode != 0));
                pop(19);
                unsigned char expected[19] = { 0xfe,16,0, t.pwr_state,0,
                    mode != 2 && (t.pwr_state == PWR_OFF || t.pwr_state == LOW_PWR),0,
                    t.lpwg_enabled,0, present == 2 && hw.bdata_attn.irq_enabled };
                assert(!memcmp(data, expected, sizeof(expected)));
#if !LEGACY
                if (mode != 2) {
                    unsigned size = 0;
                    memset(data,0x55,16);
                    assert(!syna_cdev_ioctl_get_power_status(&t,data,16,&size) && size == 16);
                    assert(!memcmp(data,expected+3,16));
                }
#endif
            }
    assert(!live && !high_water && !dropped && !syna_cdev_stopping && !jiffies);
    printf("touch=1024 power=144 alloc=%u copies=%u\n", (unsigned)allocations, (unsigned)copies);
    g_sysfs_extra_bytes_read = 0;
    clean();
}
#if !LEGACY
static void status(void) {
    unsigned size = 0;
    t.pwr_state = PWR_OFF;
    t.lpwg_enabled = 1;
    t.tcm_dev = NULL;
    assert(syna_cdev_ioctl_get_power_status(&t,data,15,&size) == -EINVAL);
    assert(syna_cdev_ioctl_get_driver_status(&t,data,8,&size) == -ENODEV);
    t.tcm_dev = &dev;
    dev.hw_if = NULL;
    assert(syna_cdev_ioctl_get_driver_status(&t,data,8,&size) == -ENODEV);
    dev.hw_if = &hw;
    hw.bdata_attn.irq_enabled = true;
    hw.bdata_rst.reset_gpio = -1;
    assert(syna_cdev_ioctl_get_driver_status(&t,data,7,&size) == -EINVAL && !size);
    assert(!syna_cdev_ioctl_get_driver_status(&t,data,8,&size) && size == 8 && !reads && !data[2]);
    hw.bdata_rst.reset_gpio = 161;
    for (int active=0; active<=1; ++active) {
        for (reset_level=0; reset_level<=1; ++reset_level) {
            hw.bdata_rst.reset_on_state = active;
            unsigned char expected[8] = {PWR_OFF, 0, reset_level == active, 0, 1, 0, 1, 0};
            assert(!syna_cdev_ioctl_get_driver_status(&t,data,8,&size) && size == 8);
            assert(!memcmp(data,expected,size));
        }
    }
    assert(reads == 4);
    size = 0;
    reset_level = -EIO;
    assert(syna_cdev_ioctl_get_driver_status(&t,data,8,&size) == -EIO && !size);
    reset_level = 0;
    fail_out = true;
    assert(syna_cdev_ioctl_get_power_status(&t,data,16,&size) == -EBADE && !size);
    assert(syna_cdev_ioctl_get_driver_status(&t,data,8,&size) == -EBADE && !size);
    fail_out = false;
}
static void failures(void) {
    struct tcm_buffer event = {0};
    unsigned before = allocations, wakes = t.wait_frame, size;
    syna_cdev_update_report_queue(&t,1,NULL);
    event.data_length = event.buf_size = 1;
    syna_cdev_update_report_queue(&t,1,&event);
    event.buf = payload; event.data_length = 2;
    syna_cdev_update_report_queue(&t,1,&event);
    event.data_length = event.buf_size = UINT_MAX;
    syna_cdev_update_report_queue(&t,1,&event);
    assert(before == allocations && wakes == t.wait_frame && !live);

    stop_on_alloc = true; report(1,12); stop_on_alloc = false;
    report(1,12);
    assert(before + 1 == allocations && !live && wakes == t.wait_frame);
    syna_cdev_stopping = false;
    g_sysfs_extra_bytes_read = 1; change_extra = 255; report(1,12); pop(16);
    assert(!data[15]);
    change_extra = 0; report(2,12); pop(270);
    assert(data[15] == 0x27 && data[16] == 0x8d && data[17] == 0x59 && !data[269]);
    change_extra = -1;

    report(3,12);
    t.is_connected = false;
    assert(syna_cdev_ioctl_get_frame(&t,data,32,&size) == -EINVAL);
    assert(syna_cdev_ioctl_check_frame(&t,data,32,4) == -EINVAL);
    t.is_connected = true;
    assert(syna_cdev_ioctl_get_frame(&t,data,3,&size) == -EINVAL);
    assert(syna_cdev_ioctl_check_frame(&t,data,3,4) == -EINVAL);
    assert(syna_cdev_ioctl_check_frame(&t,data,4,3) == -EINVAL);
    assert(syna_cdev_ioctl_check_frame(&t,data,4,UINT_MAX) == -EINVAL);
    assert(syna_cdev_ioctl_get_frame(&t,data,14,&size) == -EOVERFLOW);
    for (int out = 0; out < 2; ++out) {
        fail_in = !out; fail_out = out;
        assert(syna_cdev_ioctl_get_frame(&t,data,32,&size) == -EBADE);
        assert(syna_cdev_ioctl_check_frame(&t,data,32,4) == -EBADE);
        assert(!locked && !size && t.fifo_remaining_frame == 1 && live == 1);
    }
    fail_in = fail_out = false;
    pop(15); assert(data[0] == 3);
    clean();
}
static void capacity(void) {
    assert(FIFO_QUEUE_MAX_FRAMES == 1200);
    for (unsigned i = 0; i < FIFO_QUEUE_MAX_FRAMES; ++i) {
        report(i,1);
        assert(high_water == (i >= 5) && !dropped);
    }
    unsigned wakes = t.wait_frame;
    fail_alloc = true;
    report(1,1);
    syna_cdev_update_power_state_report_queue(&t,true);
    syna_cdev_update_doze_state_report_queue(&t);
    fail_alloc = false;
    assert(!dropped && live == 1200 && t.wait_frame == wakes && t.fifo_remaining_frame == 1200);
    assert(syna_cdev_ioctl_check_frame(&t,data,32,16) == 16);
    assert(data[0] == 0xb0 && data[1] == 4 && !data[2] && !data[3]);
    pop(4); assert(!data[0]);
    for (unsigned i = 1200; i < 1204; ++i) report(i,1);
    assert(live == 1200 && dropped == 3 && high_water == 1);
    for (unsigned i = 4; i < 1204; ++i) { pop(4); assert(data[0] == (i & 255)); }
    assert(!live);
    for (unsigned i = 0; i < 1200; ++i) report(i,1);
    assert(high_water == 2 && dropped == 3);
    clean(); clean();
}
static int request(bool get, unsigned ms, int action) {
    unsigned size = UINT_MAX;
    wait_calls = 0; wait_action = action;
    for (unsigned i = 0; i < 4; ++i) data[i] = ms >> (8*i);
    int ret = get ? syna_cdev_ioctl_get_frame(&t,data,sizeof(data),&size)
                  : syna_cdev_ioctl_check_frame(&t,data,sizeof(data),4);
    assert(!locked && (!get || size == (ret < 0 ? 0U : 4U)));
    return ret;
}
static void waiting(void) {
    for (int get = 0; get < 2; ++get) {
        assert(request(get,0,TIMEOUT) == -ETIMEDOUT && !wait_calls);
        assert(request(get,500,TIMEOUT) == -ETIMEDOUT && wait_calls == 1 && wait_budget[0] == 500);
        t.use_short_frame_waiting = 1;
        assert(request(get,500,TIMEOUT) == -ETIMEDOUT && wait_budget[0] == 10);
        t.use_short_frame_waiting = 0;
        assert(request(get,12,SIGNAL) == -ERESTARTSYS && data[0] == 12 && !t.fifo_remaining_frame);
        assert(request(get,UINT_MAX,READY) == 4 && data[0] == (get ? 0x41 : 1));
        assert(wait_budget[0] == UINT_MAX);
        clean();
        jiffies = ULONG_MAX - 2;
        assert(request(get,19,DRAIN) == 4 && data[0] == (get ? 0x42 : 1));
        assert(wait_calls == 2 && wait_budget[0] == 19 && wait_budget[1] == 16);
        clean();
        assert(request(get,3,DRAIN) == -ETIMEDOUT && wait_calls == 1);
        for (int action = STOP; action <= STOP_READY; action += STOP_READY - STOP) {
            assert(request(get,10,action) == -ENODEV && wait_calls == 1);
            assert(request(get,10,READY) == -ENODEV && !wait_calls);
            assert(t.fifo_remaining_frame == (action == STOP_READY));
            syna_cdev_stopping = false;
            clean();
        }
    }
}
static void *produce(void *arg) {
    for (unsigned i = 0; i < 4000; ++i) {
        report(0x75, 8);
        if (!(i % 16)) sched_yield();
    }
    return NULL;
}
static void *consume(void *arg) {
    for (unsigned i = 0; i < 6000; ++i) {
        unsigned char out[11] = {};
        unsigned length;
        int ret = syna_cdev_ioctl_get_frame(&t,out,sizeof(out),&length);
        if (ret != -ETIMEDOUT) {
            assert(ret == 11 && length == 11 && out[0] == 0x75 && out[1] == 8 && !out[2]);
            assert(!memcmp(out+3,payload,8));
        }
        if (!(i % 16)) sched_yield();
    }
    return NULL;
}
static void race(void) {
    pthread_t a,b,c,d;
    unsigned wakes = t.wait_frame;
    assert(!pthread_create(&a,NULL,produce,NULL) && !pthread_create(&b,NULL,produce,NULL));
    assert(!pthread_create(&c,NULL,consume,NULL) && !pthread_create(&d,NULL,consume,NULL));
    for (unsigned i = 0; i < 500; ++i) { syna_cdev_clean_queue(&t); sched_yield(); }
    assert(!pthread_join(a,NULL) && !pthread_join(b,NULL) && !pthread_join(c,NULL) && !pthread_join(d,NULL));
    assert(t.wait_frame == wakes + 8000 && live == t.fifo_remaining_frame && live <= 1200);
    clean();
}
#endif
int main(void) {
    wire();
#if !LEGACY
    status(); failures(); capacity(); waiting(); race();
#endif
}
"""


def frames_source(source, legacy=False):
    constants = "\n".join(re.findall(
        r"(?m)^#define (?:FIFO_QUEUE_MAX_FRAMES|SEND_MESSAGE_HEADER_LENGTH|MINIMUM_WAITING_TIME|"
        r"TCM_MSG_CRC_LENGTH|TCM_EXTRA_RC_LENGTH)\s+.*", source + "\n" + CORE))
    power = re.search(r"(?m)^\s*REPORT_POWER_STATE_INFO\s*=\s*(\w+)", CORE)[1]
    parts = [f"#define LEGACY {int(legacy)}", STUBS, constants, f"#define REPORT_POWER_STATE_INFO {power}",
             declaration(HEADER, "enum power_state"), declaration(HEADER, "enum driver_req_mode"),
             declaration(CORE, "struct tcm_power_state_info"), declaration(CORE, "struct tcm_buffer"),
             declaration(source, "struct fifo_queue"), functions(RUNTIME, "syna_pal_le4_to_uint")]
    if legacy:
        parts.append(functions(RUNTIME, "syna_pal_mem_cpy"))
    else:
        parts.append(functions(source, "syna_cdev_lock_frame"))
    parts.append(functions(source, "syna_cdev_insert_fifo", "syna_cdev_clean_queue",
                           "syna_cdev_ioctl_check_frame", "syna_cdev_ioctl_get_frame",
                           "syna_cdev_update_report_queue"))
    if not legacy:
        parts.append(declaration(CORE, "struct tcm_driver_state_info"))
        parts.append(functions(source, "syna_cdev_power_state", "syna_cdev_ioctl_get_power_status",
                               "syna_cdev_ioctl_get_driver_status", "syna_cdev_queue_power_state"))
    parts.append(functions(source, "syna_cdev_update_power_state_report_queue",
                           "syna_cdev_update_doze_state_report_queue"))
    return "\n".join(parts + [TESTS])


class HbpFrameTests(unittest.TestCase):
    def test_frames(self):
        flags = ("-pthread", "-Wno-unused-parameter", "-Wno-sign-compare", "-ftrivial-auto-var-init=zero")
        if baseline := os.environ.get("HUMMER_HBP_SYSFS_BASELINE"):
            self.assertEqual(check(frames_source(Path(baseline).read_text(), True), *flags),
                             "touch=1024 power=144 alloc=4524 copies=3096")
        flags = (*flags[:-1], "-ftrivial-auto-var-init=pattern")
        self.assertEqual(check(frames_source(SYSFS.read_text()), *flags),
                         "touch=1024 power=144 alloc=1168 copies=912")
