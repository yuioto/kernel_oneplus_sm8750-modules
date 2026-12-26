# SPDX-License-Identifier: GPL-2.0-only
"""Exercise low-power driver startup, sysfs creation and probe failures."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from test_lpm import CLUSTER, CPU, GOV, functions

SYSFS = (GOV / "qcom-lpm-sysfs.c").read_text()

INIT = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#define __init
#define CPUHP_AP_ONLINE_DYN 12
#define for_each_possible_cpu(i) for (i=0;i<8;i++)
#define per_cpu(d,i) (d[i])
#define spin_lock_init(lockptr) (*(lockptr)=1)
static struct { int lock; } lpm_cpu_data[8];
static int fail_at;
static bool sysfs, cluster, governor, trace, hp, pm;
static int create_global_sysfs_nodes(void) {
    if (fail_at==1) return -EIO;
    sysfs=true; return 0;
}
static void remove_global_sysfs_nodes(void) {
    assert(sysfs && !cluster);
    sysfs=false;
}
static int qcom_cluster_lpm_governor_init(void) {
    if (fail_at==2) return -EIO;
    cluster=true; return 0;
}
static void qcom_cluster_lpm_governor_deinit(void) {
    assert(cluster); cluster=false;
}
static int lpm_governor, suspend_lpm_nb;
static int cpuidle_register_governor(int *ptr) {
    assert(!governor && ptr==&lpm_governor);
    if (fail_at==6) return -EIO;
    governor=true; return 0;
}
#define register_trace_suspend_resume(f,p) add_trace()
#define unregister_trace_suspend_resume(f,p) del_trace()
static int add_trace(void) {
    if (fail_at==3) return -EIO;
    trace=true; return 0;
}
static void del_trace(void) { assert(trace); trace=false; }
#define tracepoint_synchronize_unregister() ((void)0)
#define cpuhp_setup_state(n,s,a,b) add_hp()
static int add_hp(void) {
    if (fail_at==4) return -EIO;
    hp=true; return 72;
}
#define cpuhp_remove_state(n) do { assert((n)==72 && hp); hp=false; } while(0)
static int register_pm_notifier(int *p) {
    if (fail_at==5) return -EIO;
    pm=true; return 0;
}
#define unregister_pm_notifier(p) do { assert(pm); pm=false; } while(0)
"""
START = r"""
int main(void) {
    for (fail_at=1;fail_at<=6;fail_at++) {
        assert(qcom_lpm_governor_init()==-EIO);
        assert(!sysfs && !cluster && !governor && !trace && !hp && !pm);
    }
    fail_at=0;
    assert(!qcom_lpm_governor_init());
    assert(sysfs && cluster && governor && trace && hp && pm);
}
"""

FILES = r"""
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>
#define EPROBE_DEFER 517
#define PAGE_SIZE 4096
#define GFP_KERNEL 0
#define scnprintf snprintf
#define ARRAY_SIZE(x) (sizeof(x)/sizeof((x)[0]))
struct kobject { int live; };
struct device { struct kobject kobj; };
struct generic_pm_domain { const char *name; unsigned int state_count; };
struct qcom_cluster_node { struct kobject *kobj; struct lpm_cluster *cluster;
                           int state_idx; void *attr_group; };
struct lpm_cluster { struct kobject *dev_kobj; struct device *dev;
                     struct generic_pm_domain *genpd;
                     struct qcom_cluster_node *dev_node[4]; };
static struct device root;
static struct kobject *qcom_lpm_kobj;
static int cpu_subsys, lpm_gov_attr_group, refs, live, fail_at, call, count;
static struct kobject objects[8];
static struct qcom_cluster_node items[4];
#define KBUILD_MODNAME "qcom_lpm"
static struct device *bus_get_dev_root(void *p) { refs++; return &root; }
#define put_device(p) do { assert((p)==&root); refs--; } while(0)
static struct kobject *kobject_create_and_add(const char *name, struct kobject *parent) {
    if (++call==fail_at) return NULL;
    assert(parent && (parent==&root.kobj || parent->live));
    objects[live].live=1;
    return &objects[live++];
}
static void kobject_put(struct kobject *obj) {
    if (obj) {
        assert(obj->live && live>0);
        obj->live=0; live--;
    }
}
static int sysfs_create_group(struct kobject *o, void *group) {
    return ++call==fail_at ? -EIO : 0;
}
#define sysfs_remove_group(k,g) assert((k)->live)
static struct qcom_cluster_node *devm_kzalloc(struct device *dev, size_t s, int flags) {
    if (++call==fail_at) return NULL;
    assert(count<4);
    return &items[count++];
}
static int create_cluster_state_node(struct device *dev, struct qcom_cluster_node *node) {
    return ++call==fail_at ? -EIO : 0;
}
"""
FILES_MAIN = r"""
int main(void) {
    struct generic_pm_domain domain = {"cluster",4};
    for (fail_at=1;fail_at<=16;fail_at++) {
        struct lpm_cluster cluster = {.dev=&root, .genpd=&domain};
        call=count=0;
        if (!create_global_sysfs_nodes()) {
            int status=create_cluster_sysfs_nodes(&cluster);
            if (!status) {
                assert(live==6 && fail_at==16);
                remove_cluster_sysfs_nodes(&cluster);
            } else {
                assert(fail_at<16);
            }
            assert(live==1);
            remove_global_sysfs_nodes();
        }
        assert(!refs && !live);
    }
}
"""



DOMAIN = r"""
#include <assert.h>
#include <limits.h>
#include <stdbool.h>
#include <errno.h>
#include <stdint.h>
#include <string.h>
#include <stddef.h>
#define GENPD_FLAG_MIN_RESIDENCY 2
#define GENPD_FLAG_CPU_DOMAIN 4
#define GFP_KERNEL 0
#define PRED_PREMATURE_CNT 3
#define CLUST_SMPL_INVLD_TIME 40000
#define MAX_CLUSTER_STATES 4
#define KTIME_MAX INT64_MAX
#define EPROBE_DEFER 517
#define ARRAY_SIZE(x) (sizeof(x)/sizeof((x)[0]))
typedef int64_t ktime_t;
struct device_node { int unused; };
struct generic_pm_domain { int flags; unsigned int state_count; void *states; int cpus; };
struct device { struct device_node *of_node; struct generic_pm_domain *pm_domain; };
struct lpm_cluster {
    struct device *dev;
    struct generic_pm_domain *genpd;
    int lock, list, entry_idx, restrict_idx, histtimer;
    int pred_premature_cnt, samples_invalid_time;
    int64_t next_wakeup, pred_wakeup, pred_residency, *cpu_next_wakeup;
    bool state_allowed[4], use_bias_timer, predicted, initialized, added_min_residency;
    struct { int notifier_call, priority; } genpd_nb;
};
struct platform_device { struct device dev; struct lpm_cluster *bound; };
static int fail_at, runtime, groups, notifier, published, pending;
static struct lpm_cluster instance;
static ktime_t wakeups[8];
static struct lpm_cluster *to_cluster(struct generic_pm_domain *domain) {
    return published ? &instance : NULL;
}
#define pd_to_genpd(p) (p)
#define cpumask_available(m) ((m)!=0)
#define devm_kzalloc(d,n,g) (fail_at==1 ? NULL : memset(&instance,0,sizeof(instance)))
#define devm_alloc_percpu(d,t) (fail_at==2 ? NULL : wakeups)
#define of_property_read_u32(n,p,v) (-EINVAL)
#define of_property_read_bool(n,p) false
#define for_each_possible_cpu(i) for (i=0;i<8;i++)
#define per_cpu_ptr(p,i) (&(p)[i])
#define spin_lock_init(l) (*(l)=1)
#define hrtimer_setup(t,f,c,m) (*(t)=1)
#define hrtimer_cancel(t) do { assert(!notifier); pending=0; } while(0)
#define pm_runtime_enable(d) (++runtime)
#define pm_runtime_disable(d) (--runtime)
#define platform_set_drvdata(p,x) ((p)->bound=(x))
#define platform_get_drvdata(p) ((p)->bound)
#define cluster_power_cb 1
#define register_cluster_governor_ops(p) ((void)0)
#define dev_pm_genpd_add_notifier(d,n) (fail_at==3 ? -EIO : (++notifier,0))
#define dev_pm_genpd_remove_notifier(d) (--notifier)
#define create_cluster_sysfs_nodes(c) (fail_at==4 ? -ENOMEM : (++groups,0))
#define remove_cluster_sysfs_nodes(c) do { assert(groups==1); --groups; } while(0)
#define list_add_tail(p,h) (++published)
#define list_add_tail_rcu list_add_tail
#define list_del_rcu(p) (--published)
#define synchronize_rcu() assert(!published)
#define mutex_lock(l) ((void)0)
#define mutex_unlock(l) ((void)0)
#define WRITE_ONCE(x,v) ((x)=(v))
"""

DOMAIN_MAIN = r"""
int main(void) {
    struct generic_pm_domain pd = {.state_count=1, .cpus=1, .states=wakeups};
    struct platform_device p = { .dev.pm_domain =&pd };
    for (int preset=0; preset<=GENPD_FLAG_MIN_RESIDENCY; preset+=GENPD_FLAG_MIN_RESIDENCY) {
        int saved=GENPD_FLAG_CPU_DOMAIN|preset;
        pd.flags=saved;
        for (fail_at=4;fail_at>=0;fail_at--) {
            int result=lpm_cluster_gov_probe(&p);
            if (fail_at) {
                assert(result==(fail_at==3 ? -EIO : -ENOMEM));
            } else {
                assert(!result && notifier==1 && groups==1 && runtime==1 && published==1);
                assert(instance.state_allowed[0] && instance.entry_idx==INT_MIN);
                assert(pd.flags & GENPD_FLAG_MIN_RESIDENCY);
                pending=1;
                lpm_cluster_gov_remove(&p);
            }
            assert(!published && !notifier && !runtime && !groups && !pending);
            assert(pd.flags==saved);
        }
    }
    fail_at=0;
    pd.state_count=5;
    assert(lpm_cluster_gov_probe(&p)==-EINVAL);
    pd.state_count=0;
    assert(lpm_cluster_gov_probe(&p)==-EINVAL);
    pd.state_count=1;
    pd.cpus=0;
    assert(lpm_cluster_gov_probe(&p)==-EINVAL);
    pd.cpus=1;
    pd.flags=0;
    assert(lpm_cluster_gov_probe(&p)==-EINVAL);
    pd.flags=GENPD_FLAG_CPU_DOMAIN;
    pd.states=NULL;
    assert(lpm_cluster_gov_probe(&p)==-EINVAL);
    p.dev.pm_domain=NULL;
    assert(lpm_cluster_gov_probe(&p)<0);
    assert(!published && !notifier && !runtime && !groups && !pending);
}
"""


class LowPowerStartup(unittest.TestCase):
    def exercise(self, *parts):
        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder) / "startup"
            subprocess.run([os.environ.get("HOSTCC", "clang"), "-O1", "-g", "-Werror",
                            "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                            "-x", "c", "-", "-o", binary],
                           input="\n".join(parts), text=True, timeout=30, check=True)
            subprocess.run([binary], cwd=folder, timeout=10, check=True)

    def test_governor_commit_point(self):
        self.exercise(INIT, functions(CPU, "qcom_lpm_governor_init"), START)

    def test_cluster_lifetime(self):
        self.exercise(DOMAIN, functions(CLUSTER, "lpm_cluster_gov_probe",
                                        "lpm_cluster_gov_remove"), DOMAIN_MAIN)

    def test_sysfs_stages(self):
        self.exercise(FILES, functions(SYSFS, "remove_global_sysfs_nodes",
                                       "create_global_sysfs_nodes", "remove_cluster_sysfs_nodes",
                                       "create_cluster_sysfs_nodes"), FILES_MAIN)


if __name__ == "__main__":
    os.umask(0o022)
    unittest.main()
