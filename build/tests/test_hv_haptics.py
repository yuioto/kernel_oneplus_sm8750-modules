# SPDX-License-Identifier: GPL-2.0-only
"""Host-side fault injection into the Hummer PMIC haptics driver."""
import os
import re
import unittest
from pathlib import Path

from test_charging import BASE, PRELUDE, check, declaration
from test_lpm import functions

ROOT = Path(os.environ.get("HUMMER_MODULES", BASE))
HAP = (ROOT / "qcom-soc/drivers/input/misc/qcom-hv-haptics.c").read_text()

SHARED = PRELUDE + r"""
#include <stdlib.h>
#include <stddef.h>
typedef uint8_t u8;
typedef int16_t s16;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef int64_t ktime_t;
#define __maybe_unused
#define BIT(n) (1U << (n))
#define GENMASK(h,l) ((BIT((h)+1)-1) & ~(BIT(l)-1))
#define div_u64(a,b) ((a)/(b))
#define dev_dbg(...) ((void)0)
#define mutex_lock(m) do { assert(!*(m)); *(m) = 1; } while(0)
#define mutex_unlock(m) do { assert(*(m)); *(m) = 0; } while(0)
#define spin_lock_irqsave(m,f) do { mutex_lock(m); f = 1; } while(0)
#define spin_unlock_irqrestore(m,f) do { assert(f); mutex_unlock(m); } while(0)
#define container_of(p,t,m) ((t *)((char *)(p)-offsetof(t,m)))
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x,y) ((x) = (y))
#define atomic_read(p) (*(p))
#define atomic_set(p,x) (*(p) = (x))
#define HAP525_HV 4
#define HAP530_HV 5
#define IGNORE_SWR_IN_SPMI_PLAY BIT(1)
#define VISENSE_RECOVERY_EN BIT(2)
#define RESTORE_VMAX_HDRM_1P5V BIT(3)
#define SW_CTRL_HBST BIT(4)
#define EN_RUNTIME_PM BIT(5)
#define QCOM_SSR_BEFORE_SHUTDOWN 1
#define QCOM_SSR_BEFORE_POWERUP 2
#define NOTIFY_DONE 0
#define FIFO 1
#define DIRECT_PLAY 2
#define PATTERN_MEM 3
#define SRC_INVALID 7
#define T_LRA 0
#define F_8KHZ 8
#define HAP_CFG_V1 1
#define MAJOR_REV(x) ((x) >> 8)
#define FF_CONSTANT 1
#define FF_PERIODIC 2
#define FF_CUSTOM 3
#define CUSTOM_DATA_LEN 3
#define CUSTOM_DATA_EFFECT_IDX 0
#define CUSTOM_DATA_TIMEOUT_SEC_IDX 1
#define CUSTOM_DATA_TIMEOUT_MSEC_IDX 2
#define USEC_PER_SEC 1000000
#define USEC_PER_MSEC 1000
#define TOGGLE_EN_TO_FLUSH_FIFO BIT(8)
#define __user
#define IS_ERR(p) ((uintptr_t)(p)>=(uintptr_t)-4095)
#define PTR_ERR(p) ((intptr_t)(p))
static int no_mem;
static void *vmemdup_user(const void *p, size_t n) {
    assert(n);
    if (no_mem || !p) return (void *)(intptr_t)(no_mem ? -ENOMEM : -EFAULT);
    return memcpy(malloc(n),p,n);
}
static int *take(int *p) { mutex_lock(p); return p; }
static void drop(int **p) { mutex_unlock(*p); }
#define guard(t) int *held __attribute__((cleanup(drop)))=take
#define lockdep_assert_held(p) assert(*(p))
#define copy_to_user(d,s,n) copy_from_user(d,s,n)
static int copy_from_user(void *dst,const void *src,size_t n) {
    if (!src || !dst) return 1;
    memcpy(dst,src,n);
    return 0;
}
#define VMAX_HDRM_MV_DEFAULT 1500
#define min_t(t,a,b) ((t)(a)<(t)(b)?(t)(a):(t)(b))
#define round_down(x,n) ((x) & ~((n)-1))
#define trace_qcom_haptics_fifo_prgm_status(...) ((void)0)
#define input_get_drvdata(d) ((d)->chip)
#define dev_get_drvdata(d) ((d)->chip)
#define pm_runtime_status_suspended(d) ((d)->suspended)
#define msecs_to_jiffies(n) (n)
#define ktime_get_boottime() (++now)
#define ktime_us_delta(a,b) ((a)-(b))
#define kvfree(p) free(p)
#define work_pending(w) ((w)->pending)
#define delayed_work_pending(w) ((w)->work.pending)
#define msleep(n) ((void)0)
#define haptics_detect_lra_frequency(c) (0)
#define haptics_measure_realtime_lra_impedance(c) (0)
#define haptics_detect_lra_impedance(c) (0)
#define haptics_start_auto_brake_calibration(c) (0)
struct device { struct haptics_chip *chip; int suspended; };
struct notifier_block { int unused; };
struct work_struct { int pending; };
struct delayed_work { struct work_struct work; unsigned delay; };
struct ff_device { int mutex; };
struct input_dev { struct haptics_chip *chip; int event_lock; struct ff_device *ff; };
struct ff_effect {
    int id, type;
    struct { unsigned length; } replay;
    union {
        struct { s16 level; } constant;
        struct { int waveform; u32 custom_len; s16 *custom_data; s16 magnitude; } periodic;
    } u;
};
struct custom_fifo_data { u32 idx, length, play_rate_hz; u8 *data; };
struct hv_clamp_cfg { int x,y,z,w; };
struct fifo_cfg { u32 num_s, period_per_s; u8 *samples; u32 play_length_us; };
struct fifo_play_status { int is_busy, written_done, cancelled; u32 samples_written; };
struct haptics_effect { struct fifo_cfg *fifo; u32 vmax_mv, t_lra_us; int id; bool auto_res_disable; };
struct haptics_play_info {
    int lock, pattern_src, gain, in_calibration;
    void *brake;
    u32 length_us;
    u32 vmax_mv;
    struct fifo_play_status fifo_status;
    struct haptics_effect *effect;
};
struct haptics_hw_config {
    u32 t_lra_us, lra_measured_mohms, fifo_empty_thresh, vmax_mv;
    int swr_brake;
    bool freq_det_in_play, measure_lra_impedance;
};
struct haptics_chip {
    struct input_dev *input_dev;
    struct device *dev;
    struct haptics_play_info play;
    struct haptics_hw_config config;
    struct haptics_effect *custom_effect, *effects, *primitives;
    u32 effects_count, primitives_count;
    struct notifier_block lpass_ssr_nb;
    struct work_struct playback_work, set_gain_work;
    struct delayed_work stop_work, hbst_off_work;
    bool play_requested, ff_blocked, visense_enabled, is_hv_haptics, clamp_at_5v;
    bool lpass_ssr_active, fifo_empty_irq_en, ff_updating, update_pending;
    int effect_id, vmax_lock, hw_type, fifo_empty_irq;
    u32 duration_ms, cfg_addr_base, ptn_addr_base, clamped_vmax_mv, wa_flags, cfg_revision;
    ktime_t pattern_start_time;
};
enum fault { OK, PM, LOAD, HPWR, WAIT, START, STOP, HDRM, FIFO_RATE, MANUAL, SPACE, WRITE,
             THRESHOLD, RESTORE, SSR_WRITE, HANDSHAKE, SUSPEND, RESUME, VI };
static void haptics_playback_work(struct work_struct *work);
static void event(int id, int val);
static int running, late_action;
static int fail, pm, playing, power, ignored, enabled, vi, auto_clk, rate, irq;
static int op, fail_at, swr, removals, gains, starts;
static ktime_t now = 1000;
static u8 regs[512];
static struct haptics_chip c;
static struct ff_device ff;
static struct input_dev in = {&c,0,&ff};
static struct device device = {&c,0};
static struct fifo_cfg fifo = {.num_s=512, .period_per_s=F_8KHZ};
static struct haptics_effect custom = {.fifo=&fifo, .vmax_mv=3500};
static struct haptics_effect effects[] = {{.id=5,.vmax_mv=1500}};
static struct haptics_effect primitives[] = {{.id=8,.vmax_mv=1400}};
static u8 samples[512];
static struct custom_fifo_data payload = {.length=512, .play_rate_hz=8000, .data=samples};
static s16 preset[3]={5,0,0};
static void reset(void) {
    assert(!pm && !irq && !fifo.samples);
    c = (struct haptics_chip) {
        .input_dev=&in, .dev=&device, .cfg_revision=0x501, .hw_type=HAP530_HV,
        .ptn_addr_base=256, .custom_effect=&custom,
        .effects=effects, .effects_count=1, .primitives=primitives, .primitives_count=1,
        .clamped_vmax_mv=11000, .effect_id=-1, .visense_enabled=true,
        .config={.t_lra_us=5882, .lra_measured_mohms=777, .fifo_empty_thresh=480,
                 .vmax_mv=1250,.measure_lra_impedance=true},
        .play={.pattern_src=SRC_INVALID},
        .wa_flags=IGNORE_SWR_IN_SPMI_PLAY|VISENSE_RECOVERY_EN|RESTORE_VMAX_HDRM_1P5V|EN_RUNTIME_PM,
    };
    memset(regs,0,sizeof(regs));
    fail_at = op = fail = power = playing = ignored = rate = device.suspended = 0;
    enabled = vi = auto_clk = 1;
}
static void assert_process(void) { assert(!in.event_lock); }
static int haptics_runtime_resume_get(struct haptics_chip *chip) {
    assert_process();
    if (fail == PM) return -EIO;
    ++pm;
    return 0;
}
static void haptics_runtime_autosuspend_put(struct haptics_chip *chip) {
    assert_process();
    assert(pm > 0);
    --pm;
}
static int haptics_write(struct haptics_chip *chip, u32 base, u32 reg, u8 *v, u32 n) {
    assert_process();
    if (++op == fail_at || fail == SSR_WRITE) return -EIO;
    memcpy(regs + base + reg,v,n);
    return 0;
}
static int haptics_read(struct haptics_chip *chip, u32 base, u32 reg, u8 *v, u32 n) {
    assert_process();
    if (++op == fail_at) return -EIO;
    memcpy(v,regs + base + reg,n);
    return 0;
}
static int haptics_masked_write(struct haptics_chip *chip, u32 base, u32 reg, u8 mask, u8 val) {
    assert_process();
    if (++op == fail_at) return -EIO;
    regs[base+reg] = (regs[base+reg]&~mask) | (val&mask);
    if (reg == HAP_CFG_CAL_EN_REG) auto_clk = 1;
    return 0;
}
static int haptics_clear_fault(struct haptics_chip *chip) { return ++op == fail_at ? -EIO : 0; }
static int __haptics_set_vmax_mv(struct haptics_chip *chip, u32 mv) {
    assert(!(regs[256+HAP_PTN_CL_VDRIVE_CTL_REG] & EN_CL_VDRIVE_BIT));
    assert(regs[HAP_CFG_ZX_SYNC_CFG]&EN_PDN_ZX_TO_FAULT_BIT);
    return ++op == fail_at ? -EIO : 0;
}
static int haptics_get_lra_nominal_impedance(struct haptics_chip *chip, u32 *ohm) {
    *ohm=8;
    return 0;
}
static int haptics_set_vmax_headroom_mv(struct haptics_chip *chip, u32 mv) {
    return fail == HDRM ? -EIO : 0;
}
static bool is_swr_play_enabled(struct haptics_chip *chip) { return swr; }
static int haptics_visense_handshake_enable(struct haptics_chip *chip, bool on) {
    return fail == HANDSHAKE ? -EIO : 0;
}
static void schedule_work(struct work_struct *w) { w->pending=1; }
static void schedule_delayed_work(struct delayed_work *w, unsigned d) {
    assert(!w->work.pending);
    w->delay=d;
    w->work.pending=1;
}
static bool cancel_work_sync(struct work_struct *w) {
    assert_process();
    assert(!c.play.lock);
    bool pending = w->pending;
    w->pending = 0;
    if (w == &c.playback_work && running) {
        running = 0;
        haptics_playback_work(w);
    }
    return pending;
}
static bool cancel_delayed_work_sync(struct delayed_work *w) { return cancel_work_sync(&w->work); }
static int haptics_enable_play(struct haptics_chip *chip, bool on) {
    assert_process();
    assert(c.play.lock);
    if (on) {
        assert(pm && power && ignored && enabled);
        if (fail == START) return -EIO;
        ++starts;
    } else {
        ignored=0;
        if (fail == STOP) return -EIO;
    }
    playing=on;
    return 0;
}
static int haptics_ignore_swr_play(struct haptics_chip *chip, bool on) {
    assert_process();
    ignored=on;
    return 0;
}
static int haptics_enable_hpwr_vreg(struct haptics_chip *chip, bool on) {
    if (on && fail == HPWR) return -EIO;
    power=on;
    return 0;
}
static int haptics_set_fifo_playrate(struct haptics_chip *chip, int x) {
    if (x && fail == FIFO_RATE) return -EIO;
    rate=x;
    return !x && fail == RESTORE ? -EIO : 0;
}
static int haptics_set_manual_rc_clk_cal(struct haptics_chip *chip) {
    auto_clk=0;
    return fail == MANUAL ? -EIO : 0;
}
static int get_max_fifo_samples(struct haptics_chip *chip) { return 512; }
static int haptics_get_available_fifo_memory(struct haptics_chip *chip) {
    return fail == SPACE ? -EIO : 512;
}
static int haptics_update_fifo_samples(struct haptics_chip *chip, u8 *p,u32 n,bool refill) {
    assert(p && n && n<=512);
    return fail == WRITE ? -EIO : 0;
}
static int haptics_set_fifo_empty_threshold(struct haptics_chip *chip, int threshold) {
    return fail == THRESHOLD ? -EIO : 0;
}
static void enable_irq(int id) { assert(!irq); irq=1; }
static void disable_irq_nosync(int id) { assert(irq); irq=0; }
static u8 get_direct_play_max_amplitude(struct haptics_chip *chip) { return 127; }
static int haptics_load_constant_effect(struct haptics_chip *chip, u8 amplitude) {
    if (late_action) {
        event(1, late_action == 1);
        late_action = 0;
    }
    if (fail == LOAD) return -EIO;
    assert(amplitude==127);
    chip->play.pattern_src=DIRECT_PLAY;
    return 0;
}
static int haptics_convert_sample_period(struct haptics_chip *chip, u32 hz) {
    return hz==8000 ? F_8KHZ : -EINVAL;
}
static int get_fifo_play_length_us(struct fifo_cfg *f,u32 t) { return (int)f->num_s * 125; }
static int haptics_toggle_module_enable(struct haptics_chip *chip) { return 0; }
static int haptics_enable_autores(struct haptics_chip *chip,bool en) { return 0; }
static int haptics_load_predefined_effect(struct haptics_chip *chip, struct haptics_effect *effect) {
    chip->play.effect=effect;
    chip->play.pattern_src=PATTERN_MEM;
    return 0;
}
static u32 get_play_length_us(struct haptics_play_info *play) { return 1234000; }
static int haptics_wait_hboost_ready(struct haptics_chip *chip) { return fail==WAIT ? -EIO : 0; }
static int haptics_get_closeloop_lra_period(struct haptics_chip *chip, bool x) { return 0; }
static void haptics_set_vmax_clamp(struct haptics_chip *chip, struct hv_clamp_cfg *clamp) {}
static int haptics_set_brake(struct haptics_chip *chip, int *brake) { return 0; }
static void haptics_set_direct_play(struct haptics_chip *chip, u8 amplitude) { assert(pm); ++gains; }
static int haptics_module_enable(struct haptics_chip *chip, bool on) {
    if ((on && fail == RESUME) || (!on && fail == SUSPEND)) return -EIO;
    enabled=on;
    return 0;
}
static int haptics_visense_enable(struct haptics_chip *chip, bool on) {
    if (on && fail == VI) return -EIO;
    vi=on;
    return 0;
}
static int haptics_boost_vreg_enable(struct haptics_chip *chip, bool en) { return 0; }
static void input_unregister_device(struct input_dev *input) { ++removals; }
"""

TEST = r"""
static void event(int id,int val) {
    mutex_lock(&in.event_lock);
    assert(!haptics_playback(&in,id,val));
    mutex_unlock(&in.event_lock);
}
static void work(void) {
    assert(c.playback_work.pending);
    c.playback_work.pending=0;
    haptics_playback_work(&c.playback_work);
}
static void timeout(void) {
    assert(c.stop_work.work.pending);
    c.stop_work.work.pending=0;
    haptics_stop_constant_effect_play(&c.stop_work.work);
}
static void idle(void) {
    assert(!c.playback_work.pending && !c.stop_work.work.pending && !c.set_gain_work.pending);
    assert(!pm && !power && !irq && !fifo.samples && !ignored && !c.play.fifo_status.is_busy);
    assert(!c.play.lock && !c.vmax_lock && !in.event_lock && !ff.mutex);
}
static void test_effects(void) {
    struct ff_effect e={.type=FF_CONSTANT,.id=1,.replay.length=50,.u.constant.level=32767};
    struct ff_effect f={.type=FF_PERIODIC,.id=2,.u.periodic={
        .waveform=FF_CUSTOM,.custom_len=sizeof(payload),.custom_data=(s16 *)&payload}};
    for (int error=PM; error<=WAIT; ++error) {
        reset();
        fail=error;
        assert(haptics_upload_effect(&in,&e,NULL) == -EIO);
        idle();
    }
    for (int error=FIFO_RATE; error<=THRESHOLD; ++error) {
        reset();
        fail=error;
        assert(haptics_upload_effect(&in,&f,NULL) == -EIO && auto_clk && !rate);
        idle();
        fail=OK;
        assert(!haptics_upload_effect(&in,&f,NULL) && irq && !auto_clk);
        assert(haptics_start_lra_calibrate(&c)==-EBUSY && c.play.pattern_src==FIFO && pm==1);
        event(2,1); work();
        assert(playing && !c.stop_work.work.pending);
        assert(!haptics_erase(&in,2));
        idle();
    }
    for (int i=0; i<5; ++i) {
        reset();
        fail=(int[]){HPWR, WAIT, STOP, RESTORE, HDRM}[i];
        if (i<2)
            assert(haptics_upload_effect(&in,&f,NULL) == -EIO);
        else {
            int erase_error=fail;
            fail=OK;
            assert(!haptics_upload_effect(&in,&f,NULL));
            fail=erase_error;
            assert(haptics_erase(&in,2) == -EIO);
            assert(!haptics_erase(&in,2));
        }
        idle();
    }
    reset();
    f.u.periodic.custom_len=1;
    assert(haptics_upload_effect(&in,&f,NULL) == -EINVAL);
    idle();
    for (int i=0; i<1000; ++i) {
        assert(!haptics_upload_effect(&in,&e,NULL));
        assert(pm == 1 && !c.stop_work.work.pending);
        event(1,1);
        assert(!playing && !c.stop_work.work.pending);
        work();
        assert(playing && c.stop_work.delay == 50);
        event(1,1); work();
        timeout();
        assert(!playing && !power && !ignored);
        event(1,1); work();
        event(1,0); work();
        assert(!playing && !c.stop_work.work.pending);
        event(1,1);
        assert(!haptics_upload_effect(&in,&e,&e) && pm == 1 && c.playback_work.pending);
        work();
        e.replay.length=65;
        assert(!haptics_upload_effect(&in,&e,&e) && pm==1);
        work();
        assert(c.stop_work.delay==65 && playing);
        e.replay.length=50;
        f.u.periodic.custom_len=sizeof(preset);
        f.u.periodic.custom_data=preset;
        assert(!haptics_upload_effect(&in,&f,NULL) && pm == 1 && !c.stop_work.work.pending);
        event(1,0);
        assert(!c.playback_work.pending && !haptics_erase(&in,1) && pm == 1);
        event(2,1); work();
        assert(playing && !c.stop_work.work.pending);
        event(2,0);
        assert(!haptics_erase(&in,2));
        idle();
    }
    assert(!haptics_upload_effect(&in,&e,NULL));
    fail=START;
    event(1,1); work();
    assert(!c.stop_work.work.pending && !playing && !power && !ignored);
    fail=OK;
    event(1,1); work();
    assert(!haptics_erase(&in,1));
    idle();
    haptics_set_gain(&in,32767);
    assert(c.set_gain_work.pending);
    c.set_gain_work.pending=0;
    haptics_set_gain_work(&c.set_gain_work);
    assert(gains == 1);
    idle();
}
static void test_updates(void) {
    struct ff_effect e={.type=FF_CONSTANT,.id=1,.replay.length=20,.u.constant.level=32767};
    struct ff_effect f={.type=FF_PERIODIC,.id=2,.u.periodic={
        .waveform=FF_CUSTOM,.custom_len=sizeof(payload),.custom_data=(s16 *)&payload}};
    int errors=0;
    for (int state=0; state<6; ++state) {
        for (int action=0; action<3; ++action) {
            reset();
            assert(!haptics_upload_effect(&in,&e,NULL));
            if (state) event(1,1);
            if (state==2) {
                /* process_one_work clears PENDING before invoking the callback. */
                c.playback_work.pending=0;
                running=1;
            }
            if (state>=3) work();
            if (state==4) timeout();
            if (state==5) event(1,0);
            late_action=action;
            assert(!haptics_upload_effect(&in,&e,&e));
            assert(!running && !late_action && pm==1);
            bool resume=action ? action==1 : (state>=1 && state<=3);
            if (!!c.playback_work.pending!=resume) {
                fprintf(stderr,"update mismatch: state=%d action=%d pending=%d expected=%d\n",
                        state,action,c.playback_work.pending,resume);
                ++errors;
            }
            if (c.playback_work.pending) work();
            assert(!c.ff_updating && !c.update_pending);
            event(1,0); /* ff-core erase_effect first calls playback(id, 0). */
            assert(!haptics_erase(&in,1));
            idle();
        }
    }
    reset();
    assert(!haptics_upload_effect(&in,&f,NULL));
    event(2,1);
    assert(!haptics_upload_effect(&in,&f,&f));
    if (!c.playback_work.pending) {
        fprintf(stderr,"queued FIFO start was discarded by same-ID update\n");
        ++errors;
    } else {
        work();
        assert(playing && pm==1 && irq && fifo.samples);
    }
    event(2,0);
    assert(!haptics_erase(&in,2));
    idle();
    assert(!errors);
    reset();
    assert(!haptics_upload_effect(&in,&e,NULL));
    event(1,1);
    fail=LOAD;
    late_action=1;
    assert(haptics_upload_effect(&in,&e,&e)==-EIO);
    assert(c.effect_id==-1 && !c.ff_updating && !c.update_pending);
    idle();
    fail=OK;
    assert(!haptics_upload_effect(&in,&e,NULL));
    assert(!c.playback_work.pending);
    event(1,1);
    event(1,0);
    assert(!haptics_erase(&in,1));
    idle();
    puts("18 same-ID interleavings, pending FIFO, failed update and ordered erase passed");
}
static void test_dispatched(void) {
    struct ff_effect e={.type=FF_CONSTANT,.id=1,.replay.length=20,.u.constant.level=32767};
    struct ff_effect f={.type=FF_PERIODIC,.id=2,.u.periodic={
        .waveform=FF_CUSTOM,.custom_len=sizeof(payload),.custom_data=(s16 *)&payload}};
    int errors=0;
    for (int op=0; op<5; ++op) {
        reset();
        assert(!haptics_upload_effect(&in,&f,NULL));
        event(2,1);
        c.playback_work.pending=0;
        running=1;
        int before=starts;
        switch (op) {
        case 0: assert(!haptics_upload_effect(&in,&f,&f)); break;
        case 1: assert(!haptics_upload_effect(&in,&e,NULL)); break;
        case 2: assert(!haptics_suspend(&device)); break;
        case 3: haptics_unregister_input(&c); break;
        case 4: event(2,0); assert(!haptics_erase(&in,2)); break;
        }
        if (starts!=before || !!c.playback_work.pending!=(op==0)) {
            fprintf(stderr,"dispatched op=%d stale starts=%d pending=%d\n",
                    op,starts-before,c.playback_work.pending);
            ++errors;
        }
        assert(!running);
        if (op==2) assert(!haptics_resume(&device));
        if (c.effect_id>=0) {
            if (c.playback_work.pending) work();
            event(c.effect_id,0);
            assert(!haptics_erase(&in,c.effect_id));
        }
        idle();
    }
    for (int state=0; state<4; ++state) {
        reset();
        assert(!haptics_upload_effect(&in,&f,NULL));
        if (state) { event(2,1); work(); }
        if (state==2) { event(2,0); work(); }
        if (state==3) { /* simulate natural FIFO completion in the threaded IRQ */
            mutex_lock(&c.play.lock);
            assert(!haptics_stop_fifo_play(&c));
            mutex_unlock(&c.play.lock);
        }
        assert(!haptics_upload_effect(&in,&f,&f) && pm==1);
        if (!!c.playback_work.pending!=(state==1)) {
            fprintf(stderr,"FIFO state=%d pending=%d\n",state,c.playback_work.pending);
            ++errors;
        }
        if (c.playback_work.pending) work();
        event(2,0);
        assert(!haptics_erase(&in,2));
        idle();
    }
    assert(!errors);
    puts("dequeued starts vs. update, replacement, suspend, remove and erase, plus 4 FIFO states passed");
}
static void test_invalid_upload(void) {
    int errors=0;
    for (int same=0;same<=1;++same) {
        for (int kind=0;kind<9;++kind) {
            struct ff_effect f={.type=FF_PERIODIC,.id=2,.u.periodic={
                .waveform=FF_CUSTOM,.custom_len=sizeof(payload),.custom_data=(s16 *)&payload}};
            struct ff_effect bad=f;
            struct custom_fifo_data data=payload;
            s16 unknown[]={kind==1 ? (s16)0x801a : 26,0,0};
            reset();
            assert(!haptics_upload_effect(&in,&f,NULL));
            event(2,1); work();
            int expected=-EINVAL;
            bad.id=same ? 2 : 3;
            if (kind<=2) {
                bad.u.periodic.custom_len=sizeof(unknown);
                bad.u.periodic.custom_data=kind==2 ? NULL : unknown;
            } else {
                if (kind==3) data.play_rate_hz=1;
                if (kind==5) data.length=0;
                if (kind==6) { data.data=NULL; expected=-EFAULT; }
                if (kind==7) { no_mem=1; expected=-ENOMEM; }
                if (kind==8) { fail=PM; expected=-EIO; }
                bad.u.periodic.custom_data=kind==4 ? NULL : (s16 *)&data;
            }
            if (kind==2 || kind==4) expected=-EFAULT;
            u8 *old=fifo.samples;
            assert(haptics_upload_effect(&in,&bad,same ? &f : NULL)==expected);
            assert(old==fifo.samples);
            no_mem=0; fail=OK;
            if (pm!=1 || c.effect_id!=2 || !playing || !irq || !fifo.samples) {
                fprintf(stderr,"invalid periodic upload erased active FIFO same=%d kind=%d\n",same,kind);
                ++errors;
            }
            event(2,0);
            assert(!haptics_erase(&in,2));
            idle();
        }
    }
    for (int primitive=0;primitive<=1;++primitive) {
        s16 data[]={primitive ? (s16)0x8008 : 5,0,0};
        struct ff_effect f={.type=FF_PERIODIC,.id=2,.u.periodic={
            .waveform=FF_CUSTOM,.custom_len=sizeof(data),.custom_data=data}};
        reset();
        assert(!haptics_upload_effect(&in,&f,NULL));
        assert(c.play.effect==(primitive ? primitives : effects));
        assert(data[1]==1 && data[2]==234);
        assert(!haptics_upload_effect(&in,&f,&f) && !c.playback_work.pending);
        event(2,1); work();
        assert(!haptics_upload_effect(&in,&f,&f) && c.playback_work.pending);
        work(); now+=c.play.length_us;
        assert(!haptics_upload_effect(&in,&f,&f) && !c.playback_work.pending);
        event(2,0);
        assert(!haptics_erase(&in,2));
        idle();
    }
    assert(!errors);
    puts("18 rejected uploads preserved the active slot, preset and primitive durations passed");
}
static void test_pm(void) {
    struct ff_effect e={.type=FF_CONSTANT,.id=1,.replay.length=35,.u.constant.level=32767};
    reset();
    assert(!haptics_upload_effect(&in,&e,NULL));
    event(1,1); work();
    haptics_set_gain(&in,500);
    assert(!haptics_suspend(&device));
    assert(!enabled && !vi && !playing && !c.set_gain_work.pending && !c.stop_work.work.pending);
    event(1,1);
    haptics_set_gain(&in,500);
    assert(!c.playback_work.pending && !c.set_gain_work.pending);
    assert(haptics_upload_effect(&in,&e,NULL)==-EBUSY);
    assert(!haptics_resume(&device) && enabled && vi && pm==1);
    event(1,1); work();
    fail=SUSPEND;
    assert(haptics_suspend(&device)==-EIO && enabled && vi && !c.ff_blocked);
    fail=OK;
    assert(!haptics_suspend(&device));
    fail=VI;
    assert(haptics_resume(&device)==-EIO && !enabled && c.ff_blocked);
    fail=OK;
    assert(!haptics_resume(&device));
    assert(!haptics_erase(&in,1));
    idle();
    device.suspended=1; vi=enabled=0;
    c.wa_flags|=SW_CTRL_HBST;
    c.hbst_off_work.work.pending=1;
    in.ff=NULL;
    assert(haptics_suspend_config(&device)==-ENODEV && haptics_resume_config(&device)==-ENODEV);
    in.ff=&ff;
    assert(!haptics_suspend(&device) && !haptics_resume(&device));
    assert(!vi && !enabled && !c.ff_blocked && !c.hbst_off_work.work.pending);
    reset();
    assert(!haptics_upload_effect(&in,&e,NULL));
    event(1,1); work(); event(1,1);
    haptics_set_gain(&in,500);
    c.hbst_off_work.work.pending=1;
    haptics_unregister_input(&c);
    assert(removals==1 && !c.hbst_off_work.work.pending);
    idle();
}
static void test_registers(void) {
    for (int i=0; i<=7; ++i) {
        reset();
        fail_at=i;
        regs[256+HAP_PTN_CL_VDRIVE_CTL_REG]=0xa1;
        assert(haptics_set_vmax_mv(&c,1250) == (i ? -EIO : 0));
        if (i!=6) assert(!regs[HAP_CFG_ZX_SYNC_CFG]);
        if (i!=7) assert(regs[256+HAP_PTN_CL_VDRIVE_CTL_REG]==0xa1);
        idle();
    }
    reset();
    for (unsigned i=0; i<5; ++i) {
        regs[HAP_CFG_ISENSE_PEAK_LSB_REG]=i;
        assert(haptics_measure_visense_lra_impedance(&c, 1)==-ENODATA);
        assert(c.config.lra_measured_mohms==777);
    }
    regs[HAP_CFG_ISENSE_PEAK_LSB_REG]=128;
    regs[HAP_CFG_VSENSE_PEAK_LSB_REG]=64;
    assert(!haptics_measure_visense_lra_impedance(&c,1));
    assert(c.config.lra_measured_mohms==50000/31);
    regs[HAP_CFG_ICOMP_AVG_CTL2_REG]=32;
    assert(haptics_measure_visense_lra_impedance(&c,INT64_C(3600000000))==-EINVAL);
    regs[HAP_CFG_ICOMP_AVG_CTL2_REG]=0;
    regs[HAP_CFG_VMAX_REG]=5;
    regs[HAP_CFG_RSENSE_MEAS_LSB_REG]=4;
    assert(!haptics_measure_visense_lra_impedance(&c,INT64_C(3600000000)));
    assert(c.config.lra_measured_mohms==100);
}
static int ssr(unsigned event) { return haptics_lpass_ssr_notifier(&c.lpass_ssr_nb,event,NULL); }
static void test_ssr(void) {
    for (int i=0; i<5; ++i) {
        reset();
        swr=1;
        fail=(int[]){PM, SSR_WRITE, HANDSHAKE, OK, OK}[i];
        if (i<3) {
            assert(ssr(QCOM_SSR_BEFORE_SHUTDOWN)==NOTIFY_DONE);
        } else {
            assert(!ssr(QCOM_SSR_BEFORE_SHUTDOWN) && pm==1);
            assert(!ssr(QCOM_SSR_BEFORE_SHUTDOWN) && pm==1);
            swr=0;
            if (i==3) fail=SSR_WRITE;
            assert(ssr(QCOM_SSR_BEFORE_POWERUP)==NOTIFY_DONE);
            if (i==4) assert(regs[HAP_CFG_SWR_ACCESS_REG] == 0xe0);
        }
        assert(!ssr(QCOM_SSR_BEFORE_POWERUP) && !c.lpass_ssr_active);
        idle();
    }
}
int main(void) {
    test_effects();
    test_updates();
    test_pm();
    test_dispatched();
    test_invalid_upload();
    test_registers();
    test_ssr();
    printf("haptics starts=%d, FIFO/VMAX/SSR failure paths, suspend/erase and PM checks passed\n",starts);
}
"""


class HapticsTests(unittest.TestCase):
    def test_vibrator_type(self):
        self.assertIn("#else\nstatic CLASS_ATTR_RO(vibrator_type);\n#endif", HAP)
        read = re.search(r'of_property_read_variable_u32_array\(node, "qcom,vibrator-type",[^;]*;', HAP)
        self.assertIsNotNone(read)
        groups = HAP[HAP.index("static struct attribute *hap_type_attrs[]"):].split("#endif", 1)[0]
        probe = functions(HAP, "haptics_probe")
        config = probe[probe.index("chip->hap_class.name ="):probe.index("rc = class_register(")]
        code = PRELUDE + r"""
#include <stddef.h>
#include <sys/types.h>
#define container_of(p,t,m) ((t *)((char *)(p) - offsetof(t,m)))
#define PAGE_SIZE 4096
#define scnprintf snprintf
typedef uint32_t u32;
struct attribute { int dummy; };
struct class_attribute { struct attribute attr; };
struct attribute_group { struct attribute **attrs; };
struct class { const char *name; const struct attribute_group **class_groups; };
struct haptics_hw_config { u32 vibrator_type; };
struct haptics_chip { struct haptics_hw_config config; struct class hap_class; };
static struct class_attribute class_attr_vibrator_type;
static const struct attribute_group hap_class_group;
static const struct attribute_group *hap_class_groups[] = {&hap_class_group, NULL};
struct device_node { int cells; u32 value; };
static int of_property_read_variable_u32_array(struct device_node *np, const char *name,
                                              u32 *dst, int min, int max)
{
    assert(!strcmp(name, "qcom,vibrator-type") && min==1 && max==1);
    if (np->cells != 1) return -EINVAL;
    *dst = np->value;
    return 1;
}
""" + groups + functions(HAP, "vibrator_type_show") + r"""
static void test(int cells, u32 type, const char *expect)
{
    char buf[PAGE_SIZE];
    struct device_node dt={cells, type}, *node=&dt;
    struct haptics_chip c={}, *chip=&c;
    struct haptics_hw_config *config=&chip->config;
""" + read[0] + "\n" + config + r"""
    const struct attribute_group **groups=chip->hap_class.class_groups;
    assert(!strcmp(chip->hap_class.name, "qcom-haptics") && groups[0]==&hap_class_group);
    if (!expect) {
        assert(!groups[1]);
        return;
    }
    assert(groups[1] && !groups[2]);
    assert(groups[1]->attrs[0]==&class_attr_vibrator_type.attr && !groups[1]->attrs[1]);
    assert(vibrator_type_show(&c.hap_class, &class_attr_vibrator_type, buf)==(ssize_t)strlen(expect));
    assert(!strcmp(buf,expect));
}
int main(void)
{
    test(0,809,NULL);
    test(2,809,NULL);
    test(1,0,NULL);
    test(1,809,"809\n");
    test(1,815,"815\n");
    test(1,9999,"9999\n");
    puts("DT vibrator type OK");
}
"""
        self.assertEqual(check(code, "-Wno-unused-parameter"), "DT vibrator type OK")

    def test_optional_richtap_buffers(self):
        code = PRELUDE + r"""
#include <stdlib.h>
#define RICHTAP_MMAP_BUF_SIZE 1000
#define RICHTAP_MMAP_BUF_SUM 4
#define RICHTAP_NAME "test"
#define MISC_DYNAMIC_MINOR 1
#define INIT_WORK(a,b) ((void)0)
#define atomic_set(p,v) (*(p)=v)
#define kmalloc(s,f) (fail==1 ? NULL : malloc(s))
#define __get_free_pages(f,o) (fail==2 ? NULL : calloc(4,4096))
#define kfree(p) free(p)
#define free_pages(addr,order) free((void *)(addr))
#define SetPageReserved(p) assert(!reserved++)
#define ClearPageReserved(p) assert(!--reserved)
#define misc_register(p) (fail==3 ? -EBUSY : 0)
static int reserved,fail,fops;
struct page { struct page *kernel_next; };
struct haptics_chip {
    void *rtp_ptr;
    struct page *start_buf;
    int richtap_mode, direct_richtap_status;
    struct { int minor; const char *name; int *fops; } richtap_misc;
};
""" + functions(HAP, "richtap_free_buffers", "richtap_register") + r"""
int main(void) {
    for (fail=0;fail<4;fail++) {
        struct haptics_chip c={};
        int rc=richtap_register(&c);
        assert(rc==(fail==3 ? -EBUSY : fail ? -ENOMEM : 0));
        if (!rc) {
            struct page *p=c.start_buf;
            for (int j=0;j<4;j++) p=p->kernel_next;
            assert(p==c.start_buf && reserved==1);
            richtap_free_buffers(&c);
        }
        assert(!reserved);
    }
    puts("RichTap rollback OK");
}
"""
        self.assertEqual(check(code), "RichTap rollback OK")

    def test_boost_replay(self):
        code = PRELUDE + r"""
#define container_of(p,t,m) ((t *)((char *)(p)-offsetof(t,m)))
#include <stddef.h>
typedef uint8_t u8;
#define dev_dbg(...) ((void)0)
#define SW_CTRL_HBST 1
#define IGNORE_SWR_IN_SPMI_PLAY 2
#define TOGGLE_MODULE_EN 4
#define PLAY_EN_BIT 128
#define BRAKE_EN_BIT 1
#define HAP525_HV 7
#define PATTERN_MEM 3
#define FIELD_PREP(...) 0
#define haptics_clear_fault(c) 0
#define haptics_open_loop_drive_config(c,e) 0
#define haptics_write(...) 0
#define haptics_read(...) ((void)0)
#define haptics_wait_brake_complete(c) ((void)0)
#define haptics_toggle_module_enable(c) 0
#define trace_qcom_haptics_play(e) ((void)0)
#define haptics_ignore_swr_play(c,e) ((void)0)
#define cancel_delayed_work_sync(w) ((w)->pending=0)
#define mod_delayed_work(q,w,d) ((w)->pending=1)
#define to_delayed_work(w) ((struct delayed_work *)(w))
struct work_struct { int ignored; };
struct delayed_work { struct work_struct work; int pending; };
struct haptics_play_info { int pattern_src; struct { int disabled; } *brake; };
struct haptics_chip { struct haptics_play_info play; int hw_type,wa_flags; struct delayed_work hbst_off_work; };
static bool boosted;
static int haptics_boost_vreg_enable(struct haptics_chip *chip,bool on) { boosted=on; return 0; }
""" + functions(HAP, "haptics_enable_play", "haptics_disable_hbst_work") + r"""
int main(void) {
    struct haptics_chip c={.wa_flags=SW_CTRL_HBST};
    for(int i=0;i<1024;i++) {
        assert(!haptics_enable_play(&c,true) && boosted && !c.hbst_off_work.pending);
        assert(!haptics_enable_play(&c,false) && c.hbst_off_work.pending);
        if (i%2) {
            c.hbst_off_work.pending=0;
            haptics_disable_hbst_work(&c.hbst_off_work.work);
            assert(!boosted);
        }
    }
    puts("boost replay OK");
}
"""
        self.assertEqual(check(code, "-Wno-unused-parameter", "-Wno-unused-but-set-variable"), "boost replay OK")

    def test_effect_lifecycle(self):
        names = ("HAP_CFG_ICOMP_AVG_CTL1_REG HAP_CFG_ICOMP_AVG_CTL2_REG ICOMP_THRESH_MASK "
                 "ICOMP_THRESH_STEP_NA VMAX_HV_STEP_MV VMAX_MV_STEP_MV HAP_CFG_VMAX_REG "
                 "HAP_CFG_RSENSE_MEAS_LSB_REG HAP_CFG_RSENSE_MEAS_MSB_MASK LRA_IMPEDANCE_VISENSE_MOHMS "
                 "HAP_CFG_VSENSE_PEAK_LSB_REG HAP_CFG_VSENSE_PEAK_MSB_MASK HAP_CFG_ISENSE_PEAK_LSB_REG "
                 "HAP_CFG_ISENSE_PEAK_MSB_MASK CLAMPED_VMAX_MV MAX_VMAX_MV HAP_CFG_ZX_SYNC_CFG "
                 "EN_PDN_ZX_TO_FAULT_BIT HAP_PTN_CL_VDRIVE_CTL_REG EN_CL_VDRIVE_BIT "
                 "PRIMITIVE_EFFECT_ID_BIT PRIMITIVE_EFFECT_ID_MASK "
                 "AVG_RSENSE_MEAS_PER_CYCLE SWR_PAT_INPUT_EN_BIT SWR_PAT_RES_N_BIT SWR_PAT_CFG_EN_BIT "
                 "HAP_CFG_SWR_ACCESS_REG FREQUENCY_DETECT_STABLE_US HAP_CFG_CAL_EN_REG CAL_RC_CLK_MASK "
                 "CAL_RC_CLK_SHIFT CAL_RC_CLK_AUTO_VAL FIFO_PRGM_INIT_SIZE HAP_PTN_FIFO_DIN_NUM")
        constants = "".join(re.search(rf"(?m)^#define {n}\b.*\n", HAP)[0] for n in names.split())
        driver = functions(
            HAP, "haptics_set_vmax_mv", "haptics_fifo_empty_irq_config",
            "haptics_restore_fifo_config", "haptics_set_fifo", "haptics_stop_fifo_play",
            "haptics_prepare_periodic", "haptics_load_custom_effect", "haptics_load_periodic_effect",
            "haptics_stop_constant_effect_play", "haptics_cancel_work", "haptics_block_ff",
            "haptics_set_effect_id", "is_haptics_runtime_pm_enabled", "haptics_measure_visense_lra_impedance",
            "haptics_release_effect", "haptics_erase", "haptics_upload_effect", "haptics_playback_work",
            "haptics_playback", "haptics_set_gain", "haptics_set_gain_work",
            "haptics_lpass_ssr_notifier", "haptics_unregister_input", "haptics_suspend_config",
            "haptics_start_lra_calibrate",
            "haptics_runtime_resume", "haptics_resume_config", "haptics_suspend", "haptics_resume",
        )
        upload = declaration(HAP, "struct haptics_periodic_upload") + "\n"
        self.assertIn("checks passed", check(constants + SHARED + upload + driver + TEST,
                                             "-Wno-unused-parameter"))


if __name__ == "__main__":
    unittest.main()
