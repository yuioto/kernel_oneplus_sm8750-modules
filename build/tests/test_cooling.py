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


class CoolingTests(unittest.TestCase):
    def exercise(self, *parts):
        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder) / "actuator"
            subprocess.run([os.environ.get("HOSTCC", "clang"), "-O1", "-g", "-Werror",
                            "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                            "-x", "c", "-", "-o", binary],
                           input="\n".join((PRELUDE, *parts)), text=True, timeout=30, check=True)
            subprocess.run([binary], cwd=folder, timeout=15, check=True)

    def test_display(self):
        code = (BASE / "qti_userspace_cdev.c").read_text()
        self.exercise(code[code.index("struct userspace_cdev {"):code.index("static const struct")],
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
        self.exercise(CPU, code[code.index("#define HOTPLUG_RETRIES"):code.index("static int cpu_hot_get_max_state")],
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


if __name__ == "__main__":
    unittest.main()
