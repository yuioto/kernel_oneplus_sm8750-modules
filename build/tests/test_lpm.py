# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the Qualcomm low-power governor's C callbacks without a running phone."""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

GOV = Path(__file__).resolve().parents[2] / "qcom-soc/drivers/cpuidle/governors"
CPU = (GOV / "qcom-lpm.c").read_text()
CLUSTER = (GOV / "qcom-cluster-lpm.c").read_text()
HEADER = (GOV / "qcom-lpm.h").read_text()


def functions(source, *names):
    result = []
    for name in names:
        match = re.search(rf"(?m)^\w[\w *]+\b{name}\([^;{{]*\)\s*\{{", source)
        if not match:
            raise ValueError(name)
        result.append(source[match.start():source.index("\n}", match.end()) + 2])
    return "\n".join(result)


PRELUDE = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <limits.h>
#include <math.h>
typedef int64_t ktime_t, s64;
typedef uint64_t u64;
typedef uint32_t u32;
typedef int spinlock_t;
struct notifier_block { int unused; };
struct work_struct { int unused; };
struct hrtimer { int unused; };
struct kobj_attribute { int unused; };
struct cpumask { unsigned int bits; };
struct cpuidle_device {
    ktime_t last_residency_ns;
    unsigned int cpu;
    struct { int disable; } states_usage[4];
};
struct cpuidle_state { unsigned int target_residency, exit_latency; s64 target_residency_ns; };
struct cpuidle_driver { int state_count; struct cpuidle_state states[4]; };
struct generic_pm_domain {
    int state_idx, state_count;
    struct { s64 residency_ns; } states[4];
    struct cpumask *cpus;
};
#define __percpu
#define ktime_to_us(x) ((x)/1000LL)
#define ktime_sub(a,b) ((a)-(b))
#define ktime_add_us(a,b) ((a)+(b)*1000LL)
#define NSEC_PER_USEC 1000L
#define KTIME_MAX LLONG_MAX
#define U32_MAX UINT32_MAX
#define do_div(x,n) ((x)/=(n))
#define int_sqrt(x) ((uint64_t)sqrt((double)(x)))
#define per_cpu_ptr(p,c) (&(*(p))[c])
#define per_cpu(p,c) ((p)[c])
#define for_each_cpu(i,m) for (i=0;i<8;i++) if ((m)->bits & (1U<<i))
#define spin_lock_irqsave(l,f) do { (f)=0; assert(!*(l)); *(l)=1; } while(0)
#define spin_unlock_irqrestore(l,f) do { assert(!(f) && *(l)); *(l)=0; } while(0)
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x,v) ((x)=(v))
#define LPM_PRED_RESET 0
#define LPM_PRED_RESIDENCY_PATTERN 1
#define LPM_PRED_PREMATURE_EXITS 2
#define LPM_PRED_IPI_PATTERN 3
#define trace_gov_pred_hist(...) ((void)tmr)
#define trace_cluster_pred_hist(...) ((void)tmr)
#define num_possible_cpus() 8
#define cpumask_weight(mask) (2)
#define rcu_read_lock() ((void)0)
#define rcu_read_unlock() ((void)0)
#define list_for_each_entry(entry,head,member) for (entry=NULL; entry; )
#define list_for_each_entry_rcu list_for_each_entry
struct list_head { int unused; };
static bool suspend_in_progress;
bool prediction_disabled, sleep_disabled;
static ktime_t now;
static ktime_t ktime_get(void) { return now; }
static int current_cpu;
static int raw_smp_processor_id(void) { return current_cpu; }
#define this_cpu_ptr(p) per_cpu_ptr(p,current_cpu)
#define cpu_active(cpu) true
#define IS_ENABLED(opt) 0
#define BIT(n) (1UL << (n))
#define tick_nohz_get_sleep_length(delta) 10000000LL
#define get_cpus_qos(mask) 1000000000LL
#define biastimer_start(value) abort()
#define trace_lpm_gov_select(...) ((void)0)
#define trace_gov_pred_select(...) ((void)0)
static unsigned int timer_us;
#define histtimer_start(value) (timer_us=(value))
#define hrtimer_try_to_cancel(timer) (timer_us=0)
"""

CASES = r"""
int main(int argc, char **argv)
{
    struct cpumask targets;
    struct generic_pm_domain domain = { .state_count=3, .state_idx=2 };
    struct lpm_cluster c = { .genpd=&domain, .nsamp=MAXSAMPLES, .restrict_idx=-1,
                             .pred_premature_cnt=2, .samples_invalid_time=40000 };
    struct cpuidle_driver drv = { .state_count=3 };
    struct cpuidle_device dev = { .last_residency_ns=50000 };
    struct lpm_cpu *p = &lpm_cpu_data[0];
    p->dev=&dev;
    p->drv=&drv;
    p->now=9000123456LL;
    drv.states[1].target_residency=200;
    drv.states[2].target_residency=5000;
    domain.states[0].residency_ns=100000;
    domain.states[1].residency_ns=300000;
    domain.states[2].residency_ns=600000;
    assert(argc==2);
    if (!strcmp(argv[1],"ipi")) {
        for (unsigned int mask=0;mask<256;mask++)
            for (unsigned int active=0;active<256;active++) {
                targets.bits=mask;
                now+=100000;
                for (int i=0;i<8;i++) lpm_cpu_data[i].enable=!!(active & (1U<<i));
                ipi_raise(NULL,&targets,NULL);
                for (current_cpu=0;current_cpu<8;current_cpu++) {
                    struct lpm_cpu *item = &lpm_cpu_data[current_cpu];
                    assert(item->ipi_pending==!!(mask & active & (1U<<current_cpu)));
                    ipi_entry(NULL,NULL);
                    assert(!item->ipi_pending && !item->lock);
                }
            }
    } else if (!strcmp(argv[1],"deadline")) {
        for(int i=0;i<MAXSAMPLES;i++) p->lpm_history.resi[i]=120;
        p->lpm_history.nsamp=MAXSAMPLES;
        cpu_predict(p,5000000);
        assert(p->predicted==120 && p->next_pred_time==p->now+120000);
    } else if (!strcmp(argv[1],"premature")) {
        for(int i=0;i<MAXSAMPLES;i++) {
            p->lpm_history.resi[i]=i<3 ? 90 : 500 + i*1000;
            p->lpm_history.mode[i]=1;
        }
        p->lpm_history.nsamp=MAXSAMPLES;
        cpu_predict(p,5000000);
        assert(p->pred_type==LPM_PRED_PREMATURE_EXITS);
        assert(p->predicted==90 && p->next_pred_time==p->now+90000);
    } else if (!strcmp(argv[1],"resume")) {
        p->enable=1;
        targets.bits=1;
        ipi_raise(NULL,&targets,NULL);
        assert(p->ipi_pending);
        suspend_in_progress=true;
        ipi_entry(NULL,NULL);
        assert(!p->ipi_pending);
        ipi_raise(NULL,&targets,NULL);
        assert(!p->ipi_pending);
    } else if (!strcmp(argv[1],"expired")) {
        c.restrict_idx=1;
        c.now=50000000;
        cluster_predict(&c);
        assert(!c.predicted && c.restrict_idx==-1);
    } else if (!strcmp(argv[1],"modes")) {
        c.history[0]=(struct cluster_history){.mode=0,.residency=90};
        c.history[1]=(struct cluster_history){.mode=1,.residency=160};
        c.history[2]=(struct cluster_history){.mode=1,.residency=200};
        c.history[3].mode=c.history[4].mode=-1;
        cluster_predict(&c);
        assert(c.predicted && c.restrict_idx==1 && c.pred_residency==180);
    } else if (!strcmp(argv[1],"cluster_wake")) {
        c.nsamp=2; c.samples_idx=2;
        c.history[1].residency=70; c.history[1].entry_time=20;
        c.history[2].entry_time=31;
        c.entry_idx=2; c.entry_time=100000; c.now=130000; c.htmr_wkup=true;
        update_cluster_history(&c);
        assert(c.history[1].residency==100 && c.history[1].entry_time==20);
        assert(c.history[2].entry_time==31 && c.nsamp==2 && c.samples_idx==2);
    } else if (!strcmp(argv[1],"rejected") || !strcmp(argv[1],"timer_abort")) {
        bool stop_tick=true, interrupted=!strcmp(argv[1],"timer_abort");
        struct history_lpm *history=&p->lpm_history;
        p->last_idx=-1;
        drv.state_count=2;
        drv.states[0].exit_latency=1;
        drv.states[1].exit_latency=222;
        drv.states[1].target_residency=560;
        drv.states[1].target_residency_ns=560000;
        for (int i=0; i<MAXSAMPLES; i++) {
            assert(lpm_select(&drv,&dev,&stop_tick)==1);
            dev.last_residency_ns=interrupted ? 317000 : 882000;
            lpm_reflect(&dev,1);
        }
        assert(lpm_select(&drv,&dev,&stop_tick)==!interrupted);
        if (interrupted) {
            assert(timer_us==195);
            timer_us=0;
            dev.last_residency_ns=195000;
            lpm_reflect(&dev,0);
            p->history_invalid=true;
            assert(lpm_select(&drv,&dev,&stop_tick)==1 && p->htmr_wkup);
        }
        struct history_lpm saved=*history;
        /* ACK skips ->reflect() on both rescheduling and driver rejection. */
        dev.last_residency_ns=0;
        assert(lpm_select(&drv,&dev,&stop_tick)==!interrupted);
        assert(!memcmp(&saved,history,sizeof(saved)) && !p->htmr_wkup);
        assert(timer_us==(interrupted ? 214 : 0));
        timer_us=0;
        dev.last_residency_ns=80000;
        lpm_reflect(&dev,0);
        lpm_select(&drv,&dev,&stop_tick);
        assert(history->mode[saved.samples_idx]==0 && history->resi[saved.samples_idx]==79);
        assert(history->samples_idx==saved.samples_idx+1);
        if (!interrupted)
            return 0;
        /* Cancel an outstanding prediction before the next tick query. */
        assert(timer_us);
        dev.last_residency_ns=0;
        prediction_disabled=true;
        lpm_select(&drv,&dev,&stop_tick);
        assert(!timer_us);
        p->history_invalid=true;
        prediction_disabled=false;
        lpm_select(&drv,&dev,&stop_tick);
        assert(!p->history_invalid && !p->htmr_wkup);
    } else if (!strcmp(argv[1],"cpu_wake")) {
        p->last_idx=1; p->htmr_wkup=true;
        p->lpm_history.samples_idx=p->lpm_history.nsamp=1;
        p->lpm_history.resi[0]=40;
        update_cpu_history(p);
        assert(p->lpm_history.resi[0]==90);
        assert(p->lpm_history.nsamp==1 && p->lpm_history.samples_idx==1);
    } else {
        abort();
    }
    return 0;
}
"""


class GovernorTests(unittest.TestCase):
    def test_idle(self):
        data = HEADER[HEADER.index("#define MAX_LPM_CPUS"):HEADER.index("DECLARE_PER_CPU")]
        harness = "\n".join((
            PRELUDE, data, "static struct lpm_cpu lpm_cpu_data[8];",
            "static void clear_cpu_predict_history(void) {}",
            "static struct cluster_governor *cluster_gov_ops;",
            CPU[CPU.index("#define LPM_SELECT_STATE_DISABLED"):CPU.index("bool prediction_disabled;")],
            functions(CPU, "find_deviation", "cpu_predict", "update_cpu_history",
                      "update_ipi_history", "ipi_raise", "ipi_entry",
                      "check_cpu_isactive", "lpm_disallowed", "start_prediction_timer",
                      "lpm_select", "lpm_reflect"),
            functions(CLUSTER, "cluster_predict", "clear_cluster_history", "update_cluster_history"),
            CASES,
        ))
        with tempfile.TemporaryDirectory() as dirname:
            path = Path(dirname) / "governor"
            subprocess.run([os.environ.get("HOSTCC", "clang"), "-O1", "-g", "-Werror",
                            "-fsanitize=address,undefined",
                            "-fno-sanitize-recover=all", "-x", "c", "-", "-lm", "-o", path],
                           input=harness, text=True, timeout=30, check=True)
            for scenario in ("ipi", "resume", "deadline", "premature", "expired", "modes",
                             "cpu_wake", "cluster_wake", "rejected", "timer_abort"):
                with self.subTest(scenario=scenario):
                    subprocess.run([path, scenario], cwd=dirname, timeout=10, check=True)


if __name__ == "__main__":
    os.umask(0o022)
    unittest.main()
