# SPDX-License-Identifier: GPL-2.0-only
"""Host checks for the Sun thermal actuator callbacks."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_lpm import functions

BASE = Path(__file__).resolve().parents[2] / "qcom-soc/drivers/thermal/qcom"
PRELUDE = r"""
#include <assert.h>
#include <errno.h>
#include <limits.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef uint32_t u32;
typedef uint8_t u8;
#define BIT(n) (1UL<<(n))
#define READ_ONCE(v) (v)
#define WRITE_ONCE(v,n) ((v)=(n))
#define ARRAY_SIZE(a) (sizeof(a)/sizeof((a)[0]))
#define IS_ERR(p) ((uintptr_t)(p)>(uintptr_t)-4096)
#define PTR_ERR(p) ((int)(intptr_t)(p))
#define dev_err_probe(d,r,...) (r)
#define GFP_KERNEL 0
struct thermal_cooling_device { void *devdata; };
"""


CPU = r"""
#include <stddef.h>
#define NR_CPUS 8
typedef unsigned int cpumask_t;
#define CPU_MASK_NONE 0
#define cpumask_empty(p) (!*(p))
#define cpumask_clear_cpu(i,p) (*(p)&=~(1U<<(i)))
#define cpumask_set_cpu(i,p) (*(p)|=1U<<(i))
#define cpumask_test_cpu(i,p) (!!(*(p)&(1U<<(i))))
#define cpumask_first(p) __builtin_ctz(*(p))
#define cpumask_test_and_set_cpu(i,p) (__extension__({ \
    bool v=cpumask_test_cpu(i,p); cpumask_set_cpu(i,p); v; }))
#define cpumask_test_and_clear_cpu(i,p) (__extension__({ \
    bool v=cpumask_test_cpu(i,p); cpumask_clear_cpu(i,p); v; }))
#define for_each_cpu(i,p) for ((i)=0;(i)<NR_CPUS;(i)++) if (cpumask_test_cpu(i,p))
#define for_each_possible_cpu(i) for ((i)=0;(i)<NR_CPUS;(i)++)
#define for_each_online_cpu(i) for_each_cpu(i,cpu_online_mask)
#define cpu_online(i) cpumask_test_cpu(i,cpu_online_mask)
#define container_of(p,t,m) ((t *)((char *)(p) - offsetof(t,m)))
#define hlist_entry container_of
#define msecs_to_jiffies(t) (t)
#define to_delayed_work(w) container_of(w,struct delayed_work,work)
struct device { int dummy; };
struct hlist_node { int dummy; };
struct work_struct { int dummy; };
struct delayed_work { struct work_struct work; };
struct workqueue_struct { int dummy; };
static cpumask_t online;
#define cpu_online_mask (&online)
#define num_online_cpus() __builtin_popcount(online)
#define dev_err_ratelimited(...) ((void)0)
#define dev_err(...) ((void)0)
"""


def exercise(*parts):
    with tempfile.TemporaryDirectory() as folder:
        binary = Path(folder) / "actuator"
        subprocess.run([os.environ.get("HOSTCC", "clang"), "-O1", "-g", "-Werror",
                        "-pthread", "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                        "-x", "c", "-", "-o", binary],
                       input="\n".join((PRELUDE, *parts)), text=True, timeout=30, check=True)
        subprocess.run([binary], cwd=folder, timeout=15, check=True)


class CoolingTests(unittest.TestCase):
    def test_display(self):
        code = (BASE / "qti_userspace_cdev.c").read_text()
        exercise(code[code.index("struct userspace_cdev {"):code.index("static const struct")],
                      r"""
struct device_node { const char *name; int index, limit; };
struct device { struct device_node *of_node; };
struct platform_device { struct device dev; };
static int fail, count, registered, failure_index;
static struct userspace_cdev storage[4];
static struct thermal_cooling_device devices[4];
static struct device_node nodes[4];
#define for_each_available_child_of_node_scoped(root,var) \
    for (struct device_node *var=nodes; var<nodes+count; var++)
#define devm_kzalloc(dev,size,flags) \
    ((fail==1 && child->index==failure_index) ? NULL : &storage[child->index])
#define of_property_read_u32(n,k,p) (fail==2 && (n)->index==failure_index ? -ENOENT : \
    (*(p)=(fail==3 && (n)->index==failure_index ? 0 : (n)->limit),0))
#define devm_thermal_of_child_cooling_device_register(d,ch,name,arg,ops) add_cdev(ch,arg)
static struct thermal_cooling_device *add_cdev(struct device_node *node,void *p) {
    if (fail==4 && node->index==failure_index) return (void *)(intptr_t)-517;
    assert(node->index==registered && p==&storage[registered]);
    devices[registered].devdata=p;
    return &devices[registered++];
}
""", functions(code, "userspace_device_probe"), r"""
int main(void) {
    struct platform_device p={0};
    int errors[]={0,-ENOMEM,-ENOENT,-EINVAL,-517};
    assert(userspace_device_probe(&p)==-ENODEV);
    for (count=1;count<=4;count++)
        for (fail=0;fail<5;fail++)
            for (failure_index=0;failure_index<count;failure_index++) {
                registered=0;
                for (int i=0;i<count;i++)
                    nodes[i]=(struct device_node){"display-fps",i,16*(i+1)};
                assert(userspace_device_probe(&p)==errors[fail]);
                assert(registered==(fail ? failure_index : count));
                for (int i=0;i<registered;i++) {
                    unsigned long max, cur;
                    assert(!userspace_get_max_state(&devices[i],&max));
                    assert(max==nodes[i].limit);
                    for (unsigned long level=0;level<=max;level++) {
                        assert(!userspace_set_cur_state(&devices[i],level));
                        assert(userspace_set_cur_state(&devices[i],max+1)==-EINVAL);
                        assert(userspace_set_cur_state(&devices[i],ULONG_MAX)==-EINVAL);
                        assert(!userspace_get_cur_state(&devices[i],&cur) && cur==level);
                    }
                }
            }
    return 0;
}
""")

    def test_hotplug(self):
        code = (BASE / "cpu_hotplug.c").read_text()
        exercise(CPU, code[code.index("#define HOTPLUG_RETRIES"):code.index("static int cpu_hot_get_max_state")],
                      r"""
static int fail, tries, queued, counter, cpuhp_tasks_frozen, ordering;
static cpumask_t race, changed_during_call;
static struct cpu_hot_controller ctrl;
static struct cpu_hot_cdev data[NR_CPUS];
static struct thermal_cooling_device devices[NR_CPUS];
#define mod_delayed_work(q,w,t) (queued=1+(t))
#define queue_delayed_work(q,w,t) do {if (!queued) queued=1+(t);} while (0)
#define cancel_delayed_work_sync(w) do {assert(ordering++==2); queued=0;} while (0)
#define cpuhp_state_remove_instance_nocalls(s,n) assert(ordering++==0)
#define cpuhp_remove_multi_state(s) assert(ordering++==1)
static int remove_cpu(int cpu);
static int add_cpu(int cpu);
""", functions(code, "cpu_hot_get_max_state", "cpu_hot_get_cur_state", "cpu_hot_set_cur_state",
               "cpu_hot_prepare", "cpu_hot_apply", "cpu_hot_work", "cpu_hot_release"), r"""
static void vote(int cpu,unsigned long value) {
    unsigned long level;
    assert(!cpu_hot_set_cur_state(&devices[cpu],value));
    assert(!cpu_hot_get_cur_state(&devices[cpu],&level) && value==level);
}
static int remove_cpu(int cpu) {
    tries++;
    if (fail) return fail;
    if (race&BIT(cpu)) {online&=~BIT(cpu); return 1;}
    if (num_online_cpus()==1) return -EBUSY;
    if (changed_during_call&BIT(cpu)) vote(cpu,0);
    assert(online&BIT(cpu));
    online&=~BIT(cpu);
    return 0;
}
static int add_cpu(int cpu) {
    tries++;
    if (fail) return fail;
    if (ordering!=3 && cpu_hot_prepare(cpu,&ctrl.node)) return -EBUSY;
    if (online&BIT(cpu)) return 1;
    online|=BIT(cpu);
    return 0;
}
static void drain(void) {
    int loops=0;
    while (queued) {
        assert(++loops<=HOTPLUG_RETRIES+2);
        queued=0;
        cpu_hot_work(&ctrl.work.work);
    }
}
int main(void) {
    for (int cpu=0;cpu<NR_CPUS;cpu++) {
        unsigned long max;
        data[cpu]=(struct cpu_hot_cdev){&ctrl,cpu};
        devices[cpu].devdata=&data[cpu];
        assert(!cpu_hot_get_max_state(&devices[cpu],&max) && max==1);
        assert(cpu_hot_set_cur_state(&devices[cpu],ULONG_MAX)==-EINVAL && !queued);
    }
    for (int original=1;original<256;original++)
        for (int requested=0;requested<256;requested++) {
            online=original;
            for (int i=0;i<8;i++) vote(i,!!(requested&BIT(i)));
            drain();
            unsigned int left=(original&~requested);
            if (!left) left=BIT(31-__builtin_clz(original));
            assert(online==left && ctrl.owned==(original^left));
            for (int i=0;i<8;i++) {
                assert(cpu_hot_prepare(i,&ctrl.node)==((requested&BIT(i)) ? -EBUSY : 0));
                vote(i,0);
            }
            drain();
            assert(online==original && !ctrl.owned && !ctrl.requested);
        }
    online=3; race=2; vote(1,1); drain(); vote(1,0); drain();
    assert(online==1 && !ctrl.owned);
    race=0; online=3; changed_during_call=2; vote(1,1); drain();
    assert(online==3 && !ctrl.owned && !ctrl.requested);
    changed_during_call=0; fail=-EAGAIN; tries=0; vote(1,1); drain();
    assert(tries==HOTPLUG_RETRIES+1 && !ctrl.owned);
    vote(1,0); fail=-EOPNOTSUPP; tries=0; vote(1,1); drain();
    assert(tries==1 && !ctrl.owned);
    fail=0; vote(1,0); vote(1,1); drain(); assert(online==1);
    cpuhp_tasks_frozen=1; assert(!cpu_hot_prepare(1,&ctrl.node));
    cpuhp_tasks_frozen=0; vote(0,1); vote(1,0); drain();
    assert(online==2 && ctrl.owned==1);
    vote(1,1); drain(); assert(online==2);
    assert(!add_cpu(2)); drain(); assert(online==4 && ctrl.owned==3);
    vote(1,0); cpu_hot_release(&ctrl); assert(online==7 && !queued && ordering==3);
    return 0;
}
""")

    def test_pause(self):
        code = (BASE / "thermal_pause.c").read_text()
        exercise(CPU, code[code.index("struct pause_cpu {"):code.index("static int pause_get_max_state")],
                      r"""
struct idle_inject_device { int cpu; bool active, registered; };
struct device_node { int count, list[8]; };
static struct idle_inject_device devices[NR_CPUS];
static int fail_start=-1, fail_init=-1, count, queues;
#define __free(x)
#define of_count_phandle_with_args(c,k,p) ((c)->count)
#define of_parse_phandle(c,k,i) ((struct device_node *)(intptr_t)((c)->list[i]+2))
#define of_cpu_node_to_id(p) ((int)(intptr_t)(p)-2)
#define get_cpu_device(i) ((i)<NR_CPUS)
#define DIV_ROUND_UP(n,d) (((n)+(d)-1)/(d))
#define TICK_USEC 4000
#define queue_work(q,w) (queues++)
static struct idle_inject_device *idle_inject_register(cpumask_t *mask) {
    int cpu=cpumask_first(mask);
    assert(*mask==BIT(cpu) && !devices[cpu].registered);
    if (cpu==fail_init) return NULL;
    devices[cpu]=(struct idle_inject_device){cpu,false,true};
    count++;
    return &devices[cpu];
}
static void idle_inject_set_duration(struct idle_inject_device *data,int run,int idle) {
    assert(data->registered && !data->active && run==445 && idle==4000);
}
static void idle_inject_unregister(struct idle_inject_device *data) {
    assert(data->registered); data->registered=false; data->active=false; count--;
}
static int idle_inject_start(struct idle_inject_device *data) {
    assert(data->registered && !data->active);
    if (data->cpu==fail_start) return -EINVAL;
    data->active=true; return 0;
}
static void idle_inject_stop(struct idle_inject_device *data) {
    assert(data->registered && data->active); data->active=false;
}
""", functions(code, "pause_get_max_state", "pause_get_cur_state", "pause_set_cur_state",
               "pause_put_cpu", "pause_apply", "pause_release", "pause_init_cpus"), r"""
static struct pause_controller *ctrl;
static struct pause_group groups[18];
static void request(int i,int on,int expect) {
    struct thermal_cooling_device cdev={&groups[i]};
    unsigned long state;
    assert(!pause_get_max_state(&cdev,&state) && state==1);
    assert(pause_set_cur_state(&cdev,2)==-EINVAL);
    assert(!pause_set_cur_state(&cdev,!on));
    assert(!pause_set_cur_state(&cdev,on));
    pause_apply(&groups[i].work);
    pause_apply(&groups[i].work);
    assert(!pause_get_cur_state(&cdev,&state) && state==expect);
}
static void check(unsigned int set) {
    for (int i=0;i<8;i++) {
        int expected=!!(set&BIT(i))+!!(set&BIT(i+10));
        if (i>=2) expected+=!!(set&BIT(i<6 ? 8 : 9));
        assert(ctrl->cpu[i].votes==expected);
        assert(devices[i].active==!!expected);
    }
}
int main(void) {
    size_t size=sizeof(*ctrl)+NR_CPUS*sizeof(struct pause_cpu);
    ctrl=calloc(1,size); assert(ctrl);
    struct device_node bad[]={{0},{1,{-1}},{1,{-2}},{1,{12}},{2,{0,0}},{3,{1,2,3}}};
    int errors[]={-EINVAL,-ENODEV,-EINVAL,-ENODEV,-EINVAL,-EBUSY};
    for (int i=0;i<6;i++) {
        struct pause_group group={.ctrl=ctrl};
        fail_init=3;
        assert(pause_init_cpus(&group,&bad[i])==errors[i]);
        pause_release(ctrl); assert(count==0); memset(ctrl,0,size);
    }
    fail_init=-1;
    for (int i=0;i<18;i++) {
        struct device_node group={1,{i<8 ? i : i-10}};
        if (i==8) group=(struct device_node){4,{2,3,4,5}};
        if (i==9) group=(struct device_node){2,{6,7}};
        groups[i].ctrl=ctrl;
        assert(!pause_init_cpus(&groups[i],&group));
    }
    assert(count==8);
    request(2,1,1); fail_start=4; request(8,1,0);
    check(BIT(2)); fail_start=-1; request(2,0,0);
    for (unsigned int n=1;n<=BIT(18);n++) {
        unsigned int next=n==BIT(18) ? 0 : (n^(n>>1));
        int i=n==BIT(18) ? 17 : __builtin_ctz(n);
        request(i,!!(next&BIT(i)),!!(next&BIT(i)));
        check(next);
    }
    request(8,1,1); request(9,1,1);
    pause_release(ctrl); assert(!count); free(ctrl); return 0;
}
""")

    def test_ddr(self):
        code = (BASE / "ddr_cdev.c").read_text()
        exercise(r"""
struct device_node {int count; u32 rates[16];};
struct device {struct device_node *of_node;};
struct platform_device {struct device dev;};
struct icc_path {int calls; u32 peak;};
struct icc_path path;
struct device_node dst, src, *of_root;
static int fail, sun;
static void *allocation;
static struct thermal_cooling_device cdev;
static struct thermal_cooling_device *ddr_registered=&cdev;
#define __free(x)
#define of_find_node_by_phandle(id) ((id)==854 ? &dst : NULL)
#define of_device_is_compatible(n,k) (sun)
#define of_device_is_available(n) (fail!=1)
#define of_property_count_u32_elems(n,k) ((n)->count)
#define check_mul_overflow __builtin_mul_overflow
#define struct_size(p,a,n) (sizeof(*(p))+(n)*sizeof((p)->a[0]))
#define devm_kzalloc(dev,s,f) (fail==2 ? NULL : (allocation=calloc(1,s)))
#define IS_ERR_OR_NULL(x) (!(x)||IS_ERR(x))
#define devm_of_icc_get(dev,s) (fail==4 ? NULL : fail==5 ? (void *)(intptr_t)-517 : &path)
#define devm_thermal_of_cooling_device_register(dev,id,k,p,ops) \
    (fail==6 ? (void *)(intptr_t)-ENODEV : (ddr_registered->devdata=(p), ddr_registered))
static u32 width;
static int of_property_read_u32(struct device_node *n,const char *key,u32 *out) {
    if (!strcmp(key,"qcom,bus-width")) {*out=width;return 0;}
    assert(!strcmp(key,"qcom,freq-table"));
    if (n->count<=0) return -ENOENT;
    *out=n->rates[0];return 0;
}
static int of_property_read_u32_array(struct device_node *n,const char *key,u32 *out,int count) {
    assert(!strcmp(key,n==&dst ? "qcom,freq-tbl" : "qcom,freq-table"));
    assert(count==n->count);
    if (fail==3) return -EIO;
    memcpy(out,n->rates,count*sizeof(*out));
    return 0;
}
static int icc_set_bw(struct icc_path *p,u32 avg,u32 peak) {
    assert(p==&path && avg==0);
    if (fail==7) return -EIO;
    p->calls++;p->peak=peak;return 0;
}
""", code[code.index("struct ddr_cdev {"):code.index("static const struct thermal_cooling")],
                      functions(code, "ddr_cdev_probe"), r"""
static void exercise(int error,struct device_node *table) {
    struct platform_device p={{&src}};
    allocation=NULL; path=(struct icc_path){0};
    assert(ddr_cdev_probe(&p)==error);
    if (!error) {
        unsigned long state;
        assert(!ddr_get_max_state(&cdev,&state) && state==table->count);
        assert(!ddr_get_cur_state(&cdev,&state) && !state);
        assert(path.calls==1 && !path.peak);
        for (int i=1;i<=table->count;i++) {
            fail=7; assert(ddr_set_cur_state(&cdev,i)==-EIO); fail=0;
            assert(!ddr_get_cur_state(&cdev,&state) && state==i-1);
            assert(!ddr_set_cur_state(&cdev,i));
            assert(!ddr_set_cur_state(&cdev,i));
            assert(path.calls==i+1 && path.peak==width*table->rates[i-1]);
            if (sun && width==4 && table->rates[i-1]==2092800) assert(path.peak==8371200);
        }
        assert(ddr_set_cur_state(&cdev,table->count+1)==-EINVAL);
        assert(ddr_set_cur_state(&cdev,ULONG_MAX)==-EINVAL);
        assert(!ddr_set_cur_state(&cdev,0) && !path.peak);
    }
    free(allocation);
}
int main(void) {
    sun=1; width=4;
    src=(struct device_node){1,{854}};
    dst=(struct device_node){1,{2092800}};
    int errors[]={0,-EINVAL,-ENOMEM,-EIO,-ENODEV,-517,-ENODEV,-EIO};
    for (fail=0;fail<8;fail++) exercise(errors[fail],&dst);
    fail=0;
    src.count=2; exercise(-EINVAL,&dst); src.count=1;
    dst.count=-EINVAL; exercise(-EINVAL,&dst); dst.count=1;
    dst.rates[0]=UINT_MAX; exercise(-ERANGE,&dst);
    dst.rates[0]=0; exercise(-ERANGE,&dst);
    src.rates[0]=777; exercise(-EINVAL,&dst);
    width=0; exercise(-EINVAL,&src);
    sun=0;
    for (int i=0;i<16;i++) src.rates[i]=547200+i*100000;
    for (width=1;width<=32;width++)
        for (src.count=1;src.count<=16;src.count++) exercise(0,&src);
    return 0;
}
""")

    def test_qos_state(self):
        cpu = (BASE / "qti_cpufreq_cdev.c").read_text()
        gpu = (BASE / "qti_devfreq_cdev.c").read_text()
        exercise(r"""
#define pr_debug(...)
#define dev_dbg(...)
#define pr_err(...)
#define dev_err(...)
#define freq_qos_request_active(p) (*(p))
#define freq_qos_update_request(p,freq) vote(freq)
#define dev_pm_qos_update_request(p,freq) vote(freq)
static int error,calls;
static unsigned long last;
static int vote(unsigned long freq) {
    calls++;
    if (error<0) return error;
    last=freq;
    return error;
}
struct cpufreq_cdev_device {
    unsigned int *freq_table;
    unsigned long cur_state, max_state;
    bool qos_max_freq_req;
};
struct devfreq_cdev_device {
    unsigned long *freq_table;
    int cur_state,max_state;
};
""", functions(cpu, "state_to_cpufreq", "cpufreq_cdev_set_state",
              "cpufreq_cdev_get_state", "cpufreq_cdev_get_max_state"),
                 functions(gpu, "devfreq_cdev_set_state", "devfreq_cdev_get_state",
                           "devfreq_cdev_get_max_state"), r"""
typedef int (*setter)(struct thermal_cooling_device *,unsigned long);
typedef int (*getter)(struct thermal_cooling_device *,unsigned long *);
static void check(struct thermal_cooling_device *c, setter set, getter get, getter max) {
    unsigned long state,limit;
    assert(!max(c,&limit) && limit==2);
    assert(!get(c,&state) && !state);
    int before=calls;
    assert(!set(c,0) && set(c,3)==-EINVAL && set(c,ULONG_MAX)==-EINVAL && calls==before);
    for (int i=1;i<4097;i++) {
        error=-EIO;
        assert(set(c,i%3)==-EIO);
        assert(!get(c,&state) && state==(i-1)%3);
        error=i%2;
        assert(!set(c,i%3) && last==3000000-(i%3)*1000000);
        assert(!get(c,&state) && state==i%3);
        assert(!set(c,state) && calls==before+i*2);
    }
}
int main(void) {
    unsigned int cf[]={3000000,2000000,1000000};
    unsigned long df[]={3000000,2000000,1000000};
    struct cpufreq_cdev_device cpu={.freq_table=cf,.max_state=2};
    struct devfreq_cdev_device gpu={.freq_table=df,.max_state=2};
    struct thermal_cooling_device c={.devdata=&cpu};
    assert(cpufreq_cdev_set_state(&c,1)==-ENODEV && !calls);
    cpu.qos_max_freq_req=true;
    check(&c,cpufreq_cdev_set_state,cpufreq_cdev_get_state,cpufreq_cdev_get_max_state);
    c.devdata=&gpu;
    check(&c,devfreq_cdev_set_state,devfreq_cdev_get_state,devfreq_cdev_get_max_state);
}
""")


if __name__ == "__main__":
    unittest.main()
