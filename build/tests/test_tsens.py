# SPDX-License-Identifier: GPL-2.0-only
"""Run the TSENS C callbacks against a scripted register bank."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_lpm import functions

BASE = Path(__file__).resolve().parents[2] / "qcom-soc/drivers/thermal/qcom"
CODE = (BASE / "tsens.c").read_text()
HEADER = (BASE / "tsens.h").read_text()


def declaration(name):
    start = HEADER.index(name + " {")
    return HEADER[start:HEADER.index("\n};", start) + 3]


REGISTERS = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <limits.h>
#include <string.h>
typedef uint32_t u32;
#define BIT(n) (1U << (n))
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define TSENS_DBG(...)
#define TSENS_DBG_1(...)
#define dev_dbg(...)
#define dev_err(...)
#define dev_err_ratelimited(...)
#define SLOPE_FACTOR 1000
static int sign_extend32(u32 data, unsigned bit) {
    u32 sign=BIT(bit);
    assert(bit==11 || bit==15);
    return (int)(data^sign)-(int)sign;
}
""" + "\n".join(declaration(key) for key in (
    "enum tsens_ver", "enum tsens_irq_type", "enum regfield_ids",
    "struct tsens_features", "struct tsens_irq_data",
)) + r"""
struct regmap_field { int id; };
struct tsens_sensor {
    struct tsens_priv *priv;
    int hw_id, slope, offset;
    void *tzd;
    struct tsens_irq_data irq_d;
};
struct tsens_priv {
    struct device *dev;
    int ul_lock, ul_irq_cnt;
    void *ipc_log1;
    bool persist_max_min, has_watchdog;
    struct tsens_features *feat;
    struct regmap_field *rf[MAX_REGFIELDS];
    struct tsens_sensor sensor[16];
    int num_sensors;
};
static struct tsens_priv ctrl;
static struct regmap_field fields[MAX_REGFIELDS];
static struct tsens_features v2 = {.ver_major=VER_2_X, .valid_bit=BIT(21),
    .last_temp_mask=0xfff, .last_temp_resolution=11, .crit_int=1};
static u32 samples[3], values[MAX_REGFIELDS];
static int calls, fault, fail_idx=-1, reads;
static int regmap_field_read(struct regmap_field *f, u32 *value) {
    assert(f && f->id>=0 && f->id<MAX_REGFIELDS);
    reads++;
    if (f->id==fail_idx) return -EIO;
    if (f->id>=LAST_TEMP_0 && f->id<=LAST_TEMP_15) {
        assert(calls>=0 && calls<3);
        if (++calls==fault) return -EIO;
        *value=samples[calls-1];
    } else {
        *value=values[f->id];
    }
    return 0;
}
static void setup(void) {
    ctrl.feat=&v2;
    for (int i=0;i<MAX_REGFIELDS;i++) {
        fields[i].id=i;
        ctrl.rf[i]=&fields[i];
    }
    ctrl.num_sensors=16;
    for (int i=0;i<16;i++) {
        ctrl.sensor[i].hw_id=i;
        ctrl.sensor[i].priv=&ctrl;
        ctrl.sensor[i].tzd=&ctrl.sensor[i];
    }
}
"""

READINGS = r"""
static void sample(int i, int at, u32 a, u32 b, u32 c, int err, int expected, int n) {
    int temp=0x112233;
    samples[0]=a; samples[1]=b; samples[2]=c;
    fault=at; calls=0;
    assert(get_temp_tsens_valid(&ctrl.sensor[i],&temp)==err);
    assert(temp==(err ? 0x112233 : expected));
    assert(calls==n);
}
int main(void) {
    setup();
    u32 valid=BIT(21);
    for (int i=0;i<16;i++) {
        for (int t=-2048;t<=2047;t++) {
            u32 raw=t & 4095;
            sample(i,0,valid|raw|BIT(19),0,0,0,t*100,1);
            sample(i,0,1,valid|raw,0,0,t*100,2);
            sample(i,0,2,2,valid|raw,0,t*100,3);
            sample(i,0,raw,raw,raw^1,0,t*100,3);
            sample(i,0,raw^1,raw,raw,0,t*100,3);
        }
        for (int f=1;f<=3;f++) sample(i,f,101,102,103,-EIO,0,f);
        sample(i,0,101,102,103,-EAGAIN,0,3);
        sample(i,0,102,103,102,-EAGAIN,0,3);
        sample(i,0,0,0,0,0,0,3);
    }
    struct tsens_features adc={.ver_major=VER_1_X, .adc=1, .valid_bit=BIT(14),
        .last_temp_mask=0x3ff, .last_temp_resolution=9};
    ctrl.feat=&adc;
    ctrl.sensor[0].slope=1000;
    ctrl.sensor[0].offset=200000;
    for (int t=0;t<1024;t++) sample(0,0,BIT(14)|t|BIT(11),0,0,0,(t-200)*1000,1);
    return 0;
}
"""


PARENT = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
struct device {
    struct device *parent;
    int of_node;
    void (*cleanup)(void *);
    void *arg;
};
struct platform_device { struct device dev; };
static int fail, grouped, closed, calls, held;
static void *devres_open_group(struct device *parent,struct device *dev,int flags) {
    assert(parent==dev->parent && !grouped);
    if (fail==1) return NULL;
    grouped=1; return dev;
}
#define GFP_KERNEL 0
static void devres_release_group(struct device *parent,struct device *dev) {
    assert(parent==dev->parent && grouped && (closed || fail==2));
    grouped=closed=held=0;
}
static int devm_add_action_or_reset(struct device *dev,void (*cleanup)(void*),void *arg) {
    if (fail==2) { cleanup(arg); return -ENOMEM; }
    dev->cleanup=cleanup; dev->arg=arg; return 0;
}
static void devres_close_group(struct device *parent,struct device *dev) {
    assert(parent==dev->parent && grouped && !closed);
    closed=1;
}
static int tsens_probe_common(struct platform_device *p) {
    calls++;
    assert(grouped==!p->dev.of_node);
    held=grouped; return fail==3 ? -517 : 0;
}
"""

PARENT_MAIN = r"""
int main(void) {
    struct device gcc={0};
    struct platform_device missing={0};
    assert(tsens_probe(&missing)==-ENODEV);
    for (int i=0;i<1000;i++)
        for (int dt=0;dt<=1;dt++)
            for (fail=0;fail<4;fail++) {
                struct platform_device p={.dev={.of_node=dt,.parent=&gcc}};
                calls=0;
                bool allocated=dt || (fail!=1 && fail!=2);
                int rc=tsens_probe(&p);
                assert(rc==(!allocated ? -ENOMEM : fail==3 ? -517 : 0));
                assert(calls==allocated && held==(!dt && allocated));
                if (p.dev.cleanup) p.dev.cleanup(p.dev.arg);
                assert(!grouped && !closed && !held);
            }
    return 0;
}
"""


PROBE = r"""
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>
#include <string.h>
typedef uint32_t u32;
struct device_node { int count; };
struct device { struct device_node *of_node; struct device *parent; };
struct platform_device { struct device dev; struct tsens_priv *data; };
struct tsens_ops {
    int (*suspend)(struct tsens_priv *p);
    int (*resume)(struct tsens_priv *p);
    int (*init)(struct tsens_priv *p);
    int (*calibrate)(struct tsens_priv *p);
    int (*get_temp)(struct tsens_priv *p);
    void (*disable)(struct tsens_priv *p);
};
struct tsens_features { unsigned max_sensors; };
struct tsens_plat_data {
    unsigned num_sensors, *hw_ids;
    struct tsens_features *feat;
    const struct tsens_ops *ops;
    void *fields;
};
""" + declaration("struct tsens_wake_irq") + r"""
struct tsens_priv {
    struct tsens_wake_irq wake[2];
    struct device *dev;
    int num_sensors;
    const struct tsens_ops *ops;
    struct { int hw_id; } sensor[16];
    struct tsens_features *feat;
    void *fields;
};
static struct tsens_priv bank;
static int allocs, fail, enabled, disabled, ready;
static int start(struct tsens_priv *p) {
    assert(p==&bank && !enabled);
    if (fail==2) return -EIO;
    enabled=1;
    return 0;
}
static int calibrate(struct tsens_priv *p) {
    assert(enabled);
    return fail==3 ? -517 : 0;
}
static void stop(struct tsens_priv *p) { assert(!enabled && !disabled); disabled++; }
static void tsens_disable_irq(struct tsens_priv *p) { assert(enabled); enabled=0; }
static const struct tsens_ops ops={NULL,NULL,start,calibrate,start,stop};
#define ARRAY_SIZE(a) (sizeof(a)/sizeof((a)[0]))
#define dev_warn_ratelimited(...)
#define device_can_wakeup(dev) false
#define devm_device_init_wakeup(dev) (fail==5 ? -ENOMEM : 0)
#define __maybe_unused
#define dev_get_drvdata(dev) (&bank)
static bool allowed;
#define device_may_wakeup(dev) allowed
static int depth[3], calls, fault;
static int irq_set_irq_wake(int irq,bool on) {
    assert(irq>0 && irq<=2);
    calls++;
    if (fault==irq) return -EIO;
    depth[irq]+=on ? 1 : -1;
    assert(depth[irq]>=0 && depth[irq]<=1);
    return 0;
}
static struct tsens_features feat={16};
static struct tsens_plat_data data_8960={.num_sensors=11,.feat=&feat,.ops=&ops};
static struct of_device_id { struct tsens_plat_data *data; } match={&data_8960};
#define of_match_node(tab,np) (&match)
#define of_property_read_u32(np,key,out) do { if ((np)->count>=0) *(out)=(np)->count; } while (0)
#define devm_kzalloc(dev,size,flag) (allocs++,fail==1 ? NULL : &bank)
#define platform_set_drvdata(p,d) ((p)->data=d)
#define dev_err(...)
#define dev_err_probe(d,rc,...) ((void)(rc))
static int tsens_register(struct tsens_priv *p) {
    p->wake[0].irq=1; p->wake[1].irq=2;
    return fail==4 ? -EIO : 0;
}
static void tsens_log_init(struct platform_device *p) { assert(enabled); }
static void tsens_debug_init(struct platform_device *p) { assert(enabled); ready=1; }
"""

PROBE_MAIN = r"""
int main(void) {
    unsigned ids[]={0,1,2,4,5};
    struct device_node np;
    struct platform_device p={.dev={.of_node=&np}};
    for (int sparse=0;sparse<=1;sparse++) {
        data_8960.hw_ids=sparse ? ids : NULL;
        data_8960.num_sensors=sparse ? 5 : 11;
        for (int n=-1;n<=128;n++) {
            np.count=n;
            int limit=sparse ? 5 : 16;
            int expected=n<0 ? data_8960.num_sensors : n;
            allocs=enabled=ready=disabled=0;
            int rc=tsens_probe_common(&p);
            if (!expected || expected>limit) {
                assert(rc==-EINVAL && !allocs && !enabled && !ready);
            } else {
                assert(!rc && allocs==1 && enabled && ready);
                assert(p.data->num_sensors==expected);
                for (int i=0;i<expected;i++)
                    assert(p.data->sensor[i].hw_id==(sparse ? ids[i] : i));
            }
        }
    }
    data_8960.hw_ids=NULL;
    for (int rep=0;rep<128;rep++) {
        for (int n=1;n<=16;n++) {
            np.count=n;
            for (fail=0;fail<=5;fail++) {
                enabled=disabled=ready=allocs=0;
                int rc=tsens_probe_common(&p);
                int errors[]={0,-ENOMEM,-EIO,-517,-EIO,-ENOMEM};
                assert(rc==errors[fail]);
                assert(ready==!fail && enabled==!fail && disabled==(fail>=3));
                if (!fail) tsens_disable(p.data);
                assert(!enabled && disabled==(fail==0 || fail>=3));
            }
        }
    }
    return 0;
}
"""


WINDOW = r"""
#define clamp_val(v,lo,hi) ((v)<(lo) ? (lo) : (v)>(hi) ? (hi) : (v))
#define spin_lock_irqsave(l,f) do { assert(!*(l)); (f)=0; *(l)=1; } while (0)
#define spin_unlock_irqrestore(l,f) do { assert(*(l)==1 && !(f)); *(l)=0; } while (0)
#define thermal_zone_device_priv(tz) ((tz)->sensor)
struct thermal_zone_device { struct tsens_sensor *sensor; };
static int writes[MAX_REGFIELDS];
static int regmap_field_write(struct regmap_field *f, u32 value) {
    assert(f && f->id>=0 && f->id<MAX_REGFIELDS);
    writes[f->id]++;
    values[f->id]=value;
    return 0;
}
static u32 degc_to_code(int x, const struct tsens_sensor *s) { return x; }
"""

WINDOW_MAIN = r"""
int main(void) {
    setup();
    int bounds[]={-INT_MAX,-40001,-40000,-39900,-100,0,100,90000,95000,
                  108000,110000,115000,135000,203900,204000,204001,INT_MAX};
    v2.trip_min_temp=-40000;
    v2.trip_max_temp=204000;
    for (int i=0;i<16;i++) {
        struct thermal_zone_device tz={.sensor=&ctrl.sensor[i]};
        for (int a=0;a<ARRAY_SIZE(bounds);a++) {
            for (int b=a+1;b<ARRAY_SIZE(bounds);b++) {
                memset(writes,0,sizeof(writes));
                int low=bounds[a],high=bounds[b];
                assert(!tsens_set_trips(&tz,low,high) && !ctrl.ul_lock);
                int l=clamp_val(low,-40000,204000);
                int h=clamp_val(high,-40000,204000);
                assert((int)values[LOW_THRESH_0+i]==l/100);
                assert((int)values[UP_THRESH_0+i]==h/100);
                assert(values[LOW_INT_MASK_0+i]==(l!=low));
                assert(values[UP_INT_MASK_0+i]==(h!=high));
                assert(writes[LOW_INT_CLEAR_0+i]==2*(l!=low));
                assert(writes[UP_INT_CLEAR_0+i]==2*(h!=high));
                for (int j=0;j<16;j++) {
                    assert(writes[LOW_INT_MASK_0+j]==(i==j));
                    assert(writes[UP_INT_MASK_0+j]==(i==j));
                    assert(!writes[CRIT_INT_MASK_0+j] && !writes[CRIT_THRESH_0+j]);
                }
            }
        }
    }
    assert(!reads);
    ctrl.ipc_log1=&ctrl;
    struct thermal_zone_device tz={.sensor=&ctrl.sensor[0]};
    for (int i=0;i<MAX_REGFIELDS;i++) {
        fail_idx=i;
        assert(!tsens_set_trips(&tz,-INT_MAX,95000));
        assert(values[LOW_INT_MASK_0]==1 && values[UP_INT_MASK_0]==0);
    }
    assert(reads>0);
    return 0;
}
"""


PM_MAIN = r"""
static int suspend(struct tsens_priv *p) { return fail==1 ? -EIO : 0; }
static int resume(struct tsens_priv *p) { return fail==2 ? -EIO : 0; }
int main(void) {
    struct device dev={0};
    struct tsens_ops callbacks={.suspend=suspend,.resume=resume};
    bank.ops=&callbacks;
    for (int rep=0;rep<64;rep++)
        for (int mask=0;mask<4;mask++)
            for (int pm=0;pm<2;pm++)
                for (fail=0;fail<3;fail++)
                    for (int a=0;a<=2;a++)
                        for (int b=0;b<=2;b++) {
                            allowed=pm;
                            fault=a;
                            bank.wake[0].irq=mask&1;
                            bank.wake[1].irq=mask&2;
                            calls=0;
                            assert(tsens_suspend(&dev)==(fail==1 ? -EIO : 0));
                            assert(calls==((pm && fail!=1) ? __builtin_popcount(mask) : 0));
                            for (int i=1;i<=2;i++)
                                assert(depth[i]==(pm && fail!=1 && (mask&i) && a!=i));
                            if (fail!=1) {
                                allowed=!allowed;
                                fault=b;
                                assert(tsens_resume(&dev)==(fail==2 ? -EIO : 0));
                                for (int i=1;i<=2;i++)
                                    assert(depth[i]==(pm && (mask&i) && a!=i && b==i));
                            }
                            fault=0;
                            enabled=1; disabled=0;
                            tsens_disable(&bank);
                            assert(!depth[1] && !depth[2]);
                            assert(!bank.wake[0].armed && !bank.wake[1].armed);
                        }
    return 0;
}
"""


IRQ = r"""
typedef int irqreturn_t;
#define IRQ_HANDLED 1
#define THERMAL_EVENT_UNSPECIFIED 0
#define tsens_dump_persist_data(p,s) ((void)0)
static int updates[16];
static void thermal_zone_device_update(struct tsens_sensor *s,int event) {
    assert(!event && s);
    updates[s->hw_id]++;
}
"""

IRQ_MAIN = r"""
int main(void) {
    setup();
    ctrl.has_watchdog=true;
    for (int i=0;i<16;i++)
        for (int wdog=0;wdog<=1;wdog++)
            for (int mask=0;mask<=1;mask++)
                for (int linked=0;linked<=1;linked++)
                    for (int flags=0;flags<8;flags++)
                        for (int f=0;f<7;f++) {
                            memset(values,0,sizeof(values));
                            memset(writes,0,sizeof(writes));
                            memset(updates,0,sizeof(updates));
                            ctrl.sensor[i].tzd=linked ? &ctrl.sensor[i] : NULL;
                            values[WDOG_BARK_STATUS]=wdog;
                            values[CRIT_INT_MASK_0+i]=mask;
                            values[UPPER_STATUS_0+i]=flags&1;
                            values[LOWER_STATUS_0+i]=!!(flags&2);
                            values[CRITICAL_STATUS_0+i]=!!(flags&4);
                            int options[]={-1,WDOG_BARK_STATUS,WDOG_BARK_COUNT,UPPER_STATUS_0+i,
                                LOWER_STATUS_0+i,CRITICAL_STATUS_0+i,CRIT_INT_MASK_0+i};
                            fail_idx=options[f];
                            assert(tsens_combined_irq_thread(1,&ctrl)==IRQ_HANDLED);
                            for (int k=0;k<16;k++) {
                                int crit=k==i && linked && (flags&4) && !mask && f!=5 && f!=6;
                                assert(writes[CRIT_INT_MASK_0+k]==crit);
                                assert(writes[CRIT_INT_CLEAR_0+k]==crit*2);
                                assert(updates[k]==(k==i && linked && flags && (f<3 || f>5)));
                            }
                            assert(writes[WDOG_BARK_CLEAR]==2*(wdog && f!=1));
                            ctrl.sensor[i].tzd=&ctrl.sensor[i];
                        }
    return 0;
}
"""


PERSIST = r"""
#define IS_ERR(field) ((field)==NULL)
#define devm_regmap_field_alloc(dev,map,desc) (fail_idx==i ? NULL : &fields[i])
"""

PERSIST_MAIN = r"""
int main(void) {
    setup();
    for (int major=0;major<5;major++)
        for (int minor=0;minor<6;minor++)
            for (int fail=TEMP_PERSIST_CTRL-1;fail<=TEMP_PERSIST_MIN_VALID;fail++) {
                struct tsens_priv a={.feat=&v2}, b={.feat=&v2};
                fail_idx=-1;
                tsens_check_persist_data_feature(&a,3,1);
                assert(a.persist_max_min);
                fail_idx=fail;
                tsens_check_persist_data_feature(&b,major,minor);
                assert(b.persist_max_min==(major>2 && minor>0 && fail<TEMP_PERSIST_CTRL));
                assert(a.persist_max_min);
                for (int i=TEMP_PERSIST_CTRL;i<=TEMP_PERSIST_MIN_VALID;i++) {
                    assert(a.rf[i]);
                    if (b.persist_max_min) assert(b.rf[i]);
                }
            }
    return 0;
}
"""


ZONES = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#define dev_err_probe(dev,ret,...) (ret)
#define IS_ERR(p) ((intptr_t)(p)<0)
#define PTR_ERR(p) ((int)(intptr_t)(p))
#define TSENS_ELEVATE_CPU_DELTA 5000
#define TSENS_ELEVATE_DELTA 10000
#define THERMAL_TRIP_CHANGED 3
#define THERMAL_TEMP_INVALID (-274000)
#define THERMAL_TRIP_CRITICAL 3
#define VER_0_1 1
#define tsens_version(p) 3
#define regmap_field_write(...) ((void)0)
#define thermal_zone_device_type(tz) ((tz)->type)
#define strnstr(s,key,n) strstr(s,key)
#define tsens_is_nvmem_trip_update_needed(p) (adjust)
struct thermal_trip { int type, temperature; };
struct thermal_zone_device {
    const char *type;
    int locked, updates;
    struct thermal_trip trips[4];
};
struct tsens_priv {
    bool need_trip_update;
    int num_sensors;
    struct { int hw_id; struct tsens_priv *priv; struct thermal_zone_device *tzd; } sensor[16];
    struct ops { int (*enable)(struct tsens_priv *, int); } *ops;
    struct feat { bool combo_int,crit_int; } *feat;
};
static int mode, at, adjust, irq, hwmon;
static struct thermal_zone_device zones[16];
static void thermal_zone_set_trip_temp(struct thermal_zone_device *t,
        struct thermal_trip *trip,int value) {
    assert(t->locked && !t->updates);
    trip->temperature=value;
}
static void thermal_zone_device_update(struct thermal_zone_device *t,int why) {
    assert(!t->locked && why==THERMAL_TRIP_CHANGED && !t->updates);
    ++t->updates;
}
static int thermal_zone_for_each_trip(struct thermal_zone_device *t,
        int (*cb)(struct thermal_trip *,void *),void *data) {
    assert(!t->locked && t==data);
    if (mode==5 && t==zones+at) return -EIO;
    t->locked=1;
    for (int i=0;i<4;i++) assert(!cb(&t->trips[i],data));
    t->locked=0;
    return 0;
}
static struct thermal_zone_device *zone(int idx) {
    if (mode==1 || (mode==2 && idx==at)) return (void *)(intptr_t)-ENODEV;
    if (mode==3 && idx==at) return (void *)(intptr_t)-517;
    return &zones[idx];
}
#define devm_thermal_of_zone_register(dev,id,s,o) zone(id)
#define devm_thermal_add_hwmon_sysfs(dev,t) (++hwmon)
#define tsens_register_irq(dev,n,fn,w) (++irq,0)
static int enable(struct tsens_priv *p,int i) { return mode==4 && i==at ? -EIO : 0; }
"""
ZONES_MAIN = r"""
int main(void) {
    struct ops ops={enable};
    struct feat feat={.crit_int=1};
    const char *names[]={"cpu-0-0-0","ddr","mdmss-0"};
    for (mode=0;mode<6;mode++)
        for (at=0;at<16;at++)
            for (adjust=0;adjust<=1;adjust++)
                for (int type=0;type<3;type++) {
                    struct tsens_priv p={.num_sensors=16,.ops=&ops,.feat=&feat};
                    irq=hwmon=0;
                    for (int i=0;i<16;i++) {
                        p.sensor[i].hw_id=i;
                        zones[i]=(struct thermal_zone_device){
                            .type=names[type],.trips={{0,90000},{1,95000},
                                {THERMAL_TRIP_CRITICAL,115000},{0,THERMAL_TEMP_INVALID}}};
                    }
                    int rc=tsens_register(&p);
                    bool apply=adjust && type!=2;
                    int errors[]={0,-ENODEV,0,-517,-EIO,apply ? -EIO : 0};
                    assert(rc==errors[mode] && irq==(rc ? 0 : 2));
                    if (rc) continue;
                    assert(hwmon==16-(mode==2));
                    for (int i=0;i<16;i++) {
                        bool used=mode!=2 || i!=at;
                        int delta=apply && used ? (type ? 10000 : 5000) : 0;
                        assert(zones[i].updates==(apply && used));
                        assert(zones[i].trips[0].temperature==90000+delta);
                        assert(zones[i].trips[1].temperature==95000+delta);
                        assert(zones[i].trips[2].temperature==115000);
                        assert(zones[i].trips[3].temperature==THERMAL_TEMP_INVALID);
                    }
                }
    return 0;
}
"""


DEBUG = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#define __init
#define __exit
#define IS_ERR_OR_NULL(d) (!(d))
#define IPC_LOGPAGES 10
#define platform_get_drvdata(p) (&(p)->priv)
#define dev_name(d) ((d)->name)
#define debugfs_create_file(n,m,p,d,f) (++(p)->files)
#define dev_warn(...)
struct dentry { int files; bool active; };
struct device { const char *name; void (*fn)(void *); void *arg; };
struct tsens_priv {
    struct device *dev;
    void *ipc_log, *ipc_log1;
    struct dentry *debug;
    bool persist_max_min;
};
struct platform_device { struct device dev; struct tsens_priv priv; };
static struct dentry dirs[5], *tsens_debug_root;
static bool logs[4][2], registered;
static int fail, tsens_driver;
static int platform_driver_register(int *p) { return fail==1 ? -1 : (registered=true,0); }
static void platform_driver_unregister(int *p) { assert(registered); registered=false; }
static struct dentry *debugfs_create_dir(const char *name,struct dentry *parent) {
    if (fail==2 && !parent) return NULL;
    if (fail==3 && parent) return NULL;
    if (parent) assert(parent==dirs && parent->active);
    int i=parent ? name[0]-'0'+1 : 0;
    assert(i>=0 && i<=4 && !dirs[i].active);
    dirs[i]=(struct dentry){.active=true}; return dirs+i;
}
static void debugfs_remove_recursive(struct dentry *d) {
    if (!d) return;
    assert(d->active && (d!=dirs || !registered));
    d->active=false;
}
static void *ipc_log_context_create(int pages, const char *name,int flags) {
    int idx=name[0]-'0', n=name[2]-'0';
    assert(idx>=0 && idx<4 && n>=0 && n<=1 && !logs[idx][n] && pages==10);
    if (fail==4+n || fail==6) return NULL;
    logs[idx][n]=true;
    return &logs[idx][n];
}
static void ipc_log_context_destroy(void *p) { assert(*(bool*)p); *(bool*)p=false; }
static int devm_add_action_or_reset(struct device *dev,void (*fn)(void *),void *arg) {
    assert(!dev->fn);
    if (fail==7) { fn(arg); return -1; }
    dev->fn=fn; dev->arg=arg; return 0;
}
static void tsens_disable(struct tsens_priv *p) {}
"""
DEBUG_MAIN = r"""
int main(void) {
    for (int rep=0;rep<64;rep++) {
        for (fail=0;fail<8;fail++) {
            struct platform_device p[4]={};
            char names[4][2]={"0","1","2","3"};
            int ret=tsens_driver_init();
            assert(!ret==(fail!=1));
            if (ret) { assert(!dirs[0].active); continue; }
            for (int i=0;i<4;i++) {
                p[i].dev.name=names[i];
                p[i].priv.dev=&p[i].dev;
                p[i].priv.persist_max_min=i%2;
                tsens_log_init(&p[i]);
                tsens_debug_init(&p[i]);
                if (fail!=2 && fail!=3) assert(dirs[i+1].files==2+i%2);
                assert(logs[i][0]==(fail!=4 && fail<6));
                assert(logs[i][1]==(fail!=5 && fail<6));
            }
            for (int i=0;i<4;i++) {
                tsens_remove(&p[i]);
                if (p[i].dev.fn) p[i].dev.fn(p[i].dev.arg);
                assert(!logs[i][0] && !logs[i][1] && !dirs[i+1].active);
                for (int j=i+1;j<4;j++)
                    assert(dirs[j+1].active==(fail!=2 && fail!=3));
            }
            tsens_driver_exit();
            assert(!registered && !dirs[0].active);
        }
    }
    return 0;
}
"""


class TsensTests(unittest.TestCase):
    def exercise(self, *parts):
        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder) / "tsens"
            subprocess.run([os.environ.get("HOSTCC", "clang"), "-O1", "-g", "-Werror",
                            "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                            "-x", "c", "-", "-o", binary],
                           input="\n".join(parts), text=True, timeout=30, check=True)
            subprocess.run([binary], cwd=folder, timeout=10, check=True)

    def test_window(self):
        self.exercise(REGISTERS, WINDOW, functions(
            CODE, "tsens_version", "code_to_degc", "tsens_hw_to_mC", "tsens_mC_to_hw",
            "tsens_set_interrupt_v1", "tsens_set_interrupt_v2", "tsens_set_interrupt",
            "tsens_threshold_violated", "tsens_read_irq_state", "tsens_set_trips"), WINDOW_MAIN)

    def test_registration(self):
        self.exercise(ZONES, functions(CODE, "tsens_thermal_zone_trip_update",
                                      "tsens_nvmem_trip_update", "tsens_register"), ZONES_MAIN)

    def test_controller_features(self):
        self.exercise(REGISTERS, PERSIST, functions(CODE, "tsens_check_persist_data_feature"),
                      PERSIST_MAIN)

    def test_irq(self):
        self.exercise(REGISTERS, WINDOW, IRQ, functions(
            CODE, "tsens_version", "tsens_set_interrupt_v1", "tsens_set_interrupt_v2",
            "tsens_set_interrupt", "tsens_threshold_violated", "tsens_check_watchdog",
            "tsens_critical_irq_thread", "tsens_irq_thread", "tsens_combined_irq_thread"), IRQ_MAIN)

    def test_debug_lifetime(self):
        self.exercise(DEBUG, functions(CODE, "tsens_log_destroy", "tsens_log_init",
                                       "tsens_debug_init", "tsens_remove",
                                       "tsens_driver_init", "tsens_driver_exit"), DEBUG_MAIN)

    def test_pm(self):
        self.exercise(PROBE, functions(CODE, "tsens_set_irq_wake", "tsens_suspend",
                                       "tsens_resume", "tsens_disable"), PM_MAIN)

    def test_probe(self):
        self.exercise(PROBE, functions(CODE, "tsens_set_irq_wake", "tsens_disable",
                                       "tsens_probe_common"), PROBE_MAIN)

    def test_parent_resources(self):
        self.exercise(PARENT, functions(CODE, "tsens_release_resources", "tsens_probe"),
                      PARENT_MAIN)

    def test_samples(self):
        self.exercise(REGISTERS, functions(CODE, "tsens_version", "code_to_degc",
                                          "tsens_hw_to_mC", "get_temp_tsens_valid"), READINGS)


if __name__ == "__main__":
    unittest.main()
