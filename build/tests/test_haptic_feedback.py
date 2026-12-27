# SPDX-License-Identifier: GPL-2.0-only
"""Exercise feedback probe failure cleanup and stopping the real idle thread loop."""
import os
import unittest
from pathlib import Path

from test_charging import BASE, PRELUDE, check
from test_lpm import functions

ROOT = Path(os.environ.get("HUMMER_MODULES", BASE))
SOURCE = (ROOT / "oplus/kernel/vibrator/haptic_feedback/haptic_feedback.c").read_text()

STUBS = PRELUDE + r"""
#include <stdatomic.h>
#include <pthread.h>
#include <stdlib.h>
#define KERNEL_VERSION(a,b,c) ((a)*65536+(b)*256+(c))
#define LINUX_VERSION_CODE KERNEL_VERSION(7,3,0)
#define pr_info(...) ((void)0)
#define pr_err(...) ((void)0)
#define haptic_fb_info(...) ((void)0)
#define haptic_fb_err(...) ((void)0)
#define GFP_KERNEL 0
#define OPLUS_HSPTIC_TRIGGER_MSG_LEN 2048
#define OPLUS_HAPTIC_FB_RETRY_TIME 2
#define ERR_PTR(n) ((void *)(intptr_t)(n))
#define IS_ERR(p) ((uintptr_t)(p)>=(uintptr_t)-4095)
#define PTR_ERR(p) ((intptr_t)(p))
#define MKDEV(x,y) (x)
#define WRITE_ONCE(x,v) ((x)=(v))
#define READ_ONCE(x) (x)
#define mutex_lock(m) assert(!pthread_mutex_lock(m))
#define mutex_unlock(m) assert(!pthread_mutex_unlock(m))
#define mutex_destroy(m) assert(!pthread_mutex_destroy(m))
#define scoped_guard(t,m) for (int run=(!pthread_mutex_lock(m));run;run=pthread_mutex_unlock(m))
#define platform_set_drvdata(p,x) ((p)->data=(x))
#define platform_get_drvdata(p) ((p)->data)
#define INIT_DELAYED_WORK(w,fn) ((w)->ready=1)
#define kthread_should_stop() (stopping)
#define wait_event_interruptible(w,cond) ({ \
    mutex_lock(&event_lock); \
    while (!(cond)) { \
        sleeping=true; \
        assert(!pthread_cond_wait(&(w),&event_lock)); \
        sleeping=false; \
    } \
    mutex_unlock(&event_lock); \
    0; \
})
struct device { int kobj; };
struct class { int unused; };
struct platform_device { struct device dev; void *data; };
struct delayed_work { int ready; bool pending; };
struct workqueue_struct { int unused; };
struct task_struct { pthread_t id; };
struct oplus_haptic_track {
    struct device *dev;
    void *dcs_info;
    struct task_struct *track_upload_kthread;
    struct workqueue_struct *trigger_upload_wq;
    struct delayed_work upload_info_dwork;
    struct { struct delayed_work track_dev_err_load_trigger_work; } dev_track_event;
    struct { struct delayed_work track_fre_cail_load_trigger_work; } fre_cail_track_event;
    struct { struct delayed_work track_mem_alloc_err_load_trigger_work; } mem_alloc_track_event;
    struct { struct delayed_work track_uvlo_mode_load_trigger_work; } uvlo_mode_track_event;
    pthread_mutex_t upload_lock, trigger_data_lock, trigger_ack_lock, payload_lock;
    pthread_cond_t upload_wq;
    atomic_bool trigger_data_ok;
    int fb_retry_cnt;
};
static pthread_mutex_t haptic_track_lock=PTHREAD_MUTEX_INITIALIZER, event_lock=PTHREAD_MUTEX_INITIALIZER;
static struct oplus_haptic_track *g_haptic_track_chip;
static struct class *cls;
static int major, mytest_ops, haptic_fb_attributes_group;
static atomic_bool stopping, sleeping;
static atomic_int uploads;
static int fail, region, class_live, dev_live, group, queues, tasks, cancels, buffers;
static void *managed[2];
enum { OK, CHR, CLASS, DEV, SYSFS, ALLOC, DCS, QUEUE, THREAD };
static int register_chrdev(int n,const char *name,int *ops) {
    if (fail==CHR) return -EBUSY;
    assert(!region++);
    return 16;
}
static void unregister_chrdev(int n,const char *name) { assert(region--==1 && !class_live); }
static struct class *class_create(const char *name) {
    static struct class cl;
    if (fail==CLASS) return ERR_PTR(-EBUSY);
    assert(!class_live++);
    return &cl;
}
static void class_destroy(struct class *cl) { assert(class_live--==1 && !dev_live); }
static struct device *device_create(struct class *cl, int n, int dev, void *p, const char *name) {
    static struct device d;
    assert(!IS_ERR(cl));
    if (fail==DEV) return ERR_PTR(-EINVAL);
    assert(!dev_live++);
    return &d;
}
static void device_destroy(struct class *cl,int n) { assert(dev_live--==1); group=0; }
static int sysfs_create_group(int *obj, int *attr) {
    if (fail==SYSFS) return -EIO;
    assert(!group++);
    return 0;
}
static void sysfs_remove_group(int *obj, int *attr) { assert(group--==1); }
static void *devm_kzalloc(struct device *dev, size_t n, int flags) {
    if ((fail==ALLOC && !buffers) || (fail==DCS && buffers)) return NULL;
    assert(buffers<2);
    return managed[buffers++]=calloc(1,n);
}
static void devm_kfree(struct device *dev, void *obj) {
    assert(buffers && managed[--buffers]==obj);
    free(obj);
}
static struct workqueue_struct *create_workqueue(const char *name) {
    static struct workqueue_struct w;
    if (fail==QUEUE) return NULL;
    assert(!queues++);
    return &w;
}
static void destroy_workqueue(struct workqueue_struct *w) { assert(!tasks && queues--==1); }
static void queue_delayed_work(struct workqueue_struct *q, struct delayed_work *work, int delay) {
    assert(q && work->ready && queues && tasks);
    work->pending=true;
    ++uploads;
}
static void cancel_delayed_work_sync(struct delayed_work *w) {
    assert(!g_haptic_track_chip && w->ready && queues);
    if (cancels==4) assert(!tasks);
    w->pending=false;
    ++cancels;
}
static void oplus_haptic_track_init(struct oplus_haptic_track *t) {
    assert(!pthread_mutex_init(&t->upload_lock,NULL));
    assert(!pthread_mutex_init(&t->trigger_data_lock,NULL));
    assert(!pthread_mutex_init(&t->trigger_ack_lock,NULL));
    assert(!pthread_mutex_init(&t->payload_lock,NULL));
    assert(!pthread_cond_init(&t->upload_wq,NULL));
    t->dev_track_event.track_dev_err_load_trigger_work.ready=1;
    t->fre_cail_track_event.track_fre_cail_load_trigger_work.ready=1;
    t->mem_alloc_track_event.track_mem_alloc_err_load_trigger_work.ready=1;
    t->uvlo_mode_track_event.track_uvlo_mode_load_trigger_work.ready=1;
}
static struct oplus_haptic_track *owner;
static int (*callback)(void *);
static void *run_thread(void *arg) { assert(!callback(arg)); return NULL; }
static struct task_struct *kthread_run(int (*fn)(void *),struct oplus_haptic_track *arg,const char *name) {
    static struct task_struct task;
    assert(queues && arg->upload_info_dwork.ready && !g_haptic_track_chip);
    if (fail==THREAD) return ERR_PTR(-EAGAIN);
    assert(!tasks++);
    callback=fn;
    owner=arg;
    sleeping=stopping=false;
    assert(!pthread_create(&task.id,NULL,run_thread,arg));
    return &task;
}
static void kthread_stop(struct task_struct *task) {
    assert(tasks && cancels==4 && queues);
    mutex_lock(&event_lock);
    stopping=true;
    pthread_cond_broadcast(&owner->upload_wq);
    mutex_unlock(&event_lock);
    assert(!pthread_join(task->id,NULL));
    --tasks;
}
"""

TEST = r"""
static void clean(void) {
    assert(!region && !class_live && !dev_live && !group && !queues && !tasks && !g_haptic_track_chip);
}
int main(void) {
    struct platform_device p = {};
    int expected[]={0,-EBUSY,-EBUSY,-EINVAL,-EIO,-ENOMEM,-ENOMEM,-ENOMEM,-EAGAIN};
    for (fail=CHR; fail<=THREAD; ++fail) {
        assert(oplus_haptic_feedback_probe(&p)==expected[fail]);
        assert(!buffers);
        clean();
    }
    fail=OK;
    for (int i=0; i<100; ++i) {
        cancels=uploads=0;
        assert(!oplus_haptic_feedback_probe(&p) && tasks && g_haptic_track_chip==p.data);
        while (!sleeping) sched_yield();
        if (i&1) {
            mutex_lock(&event_lock);
            owner->trigger_data_ok=true;
            pthread_cond_broadcast(&owner->upload_wq);
            mutex_unlock(&event_lock);
            while (!uploads) sched_yield();
        }
        oplus_haptic_feedback_remove(&p);
        assert(cancels==5 && !owner->upload_info_dwork.pending && !sleeping);
        assert(!pthread_cond_destroy(&owner->upload_wq));
        while (buffers) devm_kfree(&p.dev,managed[buffers-1]);
        clean();
    }
    puts("feedback: 8 probe failures, 100 real-thread idle/queued teardown cycles passed");
}
"""


class FeedbackTests(unittest.TestCase):
    def test_feedback_snapshot_and_timeout(self):
        header = (ROOT / "oplus/kernel/vibrator/haptic_feedback/haptic_feedback.h").read_text()
        events = header[header.index("struct haptic_fb_detail {"):header.index("struct oplus_haptic_track {")]
        code = PRELUDE + r"""
#include <stddef.h>
#include <string.h>
#define MAX_DETAIL_INFO_LEN 512
#define MAX_FUN_NAME_LEN 64
#define MAX_FAIL_INFO_LEN 128
#define MAX_DEV_EVENT_QUEUE_LEN 3
#define MAX_MEM_ALLOC_EVENT_QUEUE_LEN 3
#define TRACK_CMD_ERROR_CHIP_NULL 1
#define TRACK_CMD_ERROR_QUEUE_FULL 2
#define TRACK_CMD_ERROR_TIME_OUT 3
#define TRACK_CMD_ACK_OK 0
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x,v) ((x)=(v))
#define haptic_fb_err(...) ((void)0)
#define haptic_fb_info(...) ((void)0)
#define pr_err(...) ((void)0)
#define wake_up(p) ((void)0)
#define reinit_completion(p) ((void)0)
#define mutex_lock(p) assert(!(*(p))++)
#define mutex_unlock(p) assert(!(--*(p)))
#define strscpy(d,s,n) snprintf(d,n,"%s",s)
#define scnprintf snprintf
#define container_of(p,t,m) ((t *)((char *)(p)-offsetof(t,m)))
#define to_delayed_work(p) container_of(p,struct delayed_work,work)
struct work_struct { int pending; };
struct delayed_work { struct work_struct work; };
static int haptic_track_lock;
static int *take(int *p) { mutex_lock(p); return p; }
static void release(int **p) { if (*p) mutex_unlock(*p); }
#define guard(t) int *lock __attribute__((cleanup(release)))=take
#define scoped_guard(t,p) for (guard(t)(p), *once=(p);once;once=NULL)
#define schedule_delayed_work(w,t) (assert(haptic_track_lock), (w)->work.pending=1)
#define oplus_haptic_event_queue_update() assert(haptic_track_lock)
""" + events + r"""
struct oplus_haptic_track {
    int trigger_ack_lock, payload_lock, trigger_data_lock;
    bool trigger_data_ok;
    struct haptic_dev_track_event dev_track_event;
    struct haptic_mem_alloc_track_event mem_alloc_track_event;
    struct haptic_uvlo_mode_track_event uvlo_mode_track_event;
    struct haptic_fre_cail_track_event fre_cail_track_event;
    struct delayed_work upload_info_dwork;
};
static struct oplus_haptic_track c,*g_haptic_track_chip=&c;
static unsigned calls;
static int timeout, cancelled;
static int oplus_haptic_event_payload_pack(struct haptic_fb_detail *info) {
    assert(!haptic_track_lock && c.trigger_data_lock && c.trigger_ack_lock && c.payload_lock);
    assert(!c.trigger_data_ok && !c.upload_info_dwork.work.pending);
    assert(info->track_type==++calls && strlen(info->detailData));
    return 0;
}
static int wait_ack(void) {
    assert(!c.trigger_data_lock && c.trigger_data_ok);
    if(timeout!=1) c.trigger_data_ok=false;
    c.upload_info_dwork.work.pending=timeout==2;
    return !timeout;
}
#define wait_for_completion_timeout(p,t) wait_ack()
static void cancel_delayed_work_sync(struct delayed_work *w) {
    assert(!c.trigger_data_lock && !c.trigger_data_ok && c.payload_lock);
    w->work.pending=0; cancelled++;
}
""" + functions(SOURCE, "oplus_haptic_track_upload_trigger_data",
                "oplus_haptic_track_dev_err", "oplus_haptic_track_mem_alloc_err",
                "oplus_haptic_track_fre_cail", "oplus_haptic_track_uvlo",
                "oplus_haptic_track_dev_err_load_trigger_work", "oplus_haptic_track_mem_alloc_load_trigger_work",
                "oplus_haptic_track_uvlo_mode_load_trigger_work", "oplus_haptic_track_fre_cail_load_trigger_work") + r"""
int main(void) {
    for(timeout=0;timeout<3;timeout++) {
        calls=0;
        memset(&c,0,sizeof(c));
        for(int i=1;i<=3;i++) {
            assert(!oplus_haptic_track_dev_err(i,i,i));
            assert(!oplus_haptic_track_mem_alloc_err(i+3,i,"test"));
        }
        assert(oplus_haptic_track_dev_err(4,0,0)==TRACK_CMD_ERROR_QUEUE_FULL);
        assert(oplus_haptic_track_mem_alloc_err(4,0,"x")==TRACK_CMD_ERROR_QUEUE_FULL);
        assert(!oplus_haptic_track_uvlo(7,99,"test"));
        assert(!oplus_haptic_track_fre_cail(8,1,2,"done"));
        for (int j=0;j<2;j++) {
            oplus_haptic_track_dev_err_load_trigger_work(&c.dev_track_event.track_dev_err_load_trigger_work.work);
            oplus_haptic_track_mem_alloc_load_trigger_work(&c.mem_alloc_track_event.track_mem_alloc_err_load_trigger_work.work);
        }
        oplus_haptic_track_uvlo_mode_load_trigger_work(&c.uvlo_mode_track_event.track_uvlo_mode_load_trigger_work.work);
        oplus_haptic_track_fre_cail_load_trigger_work(&c.fre_cail_track_event.track_fre_cail_load_trigger_work.work);
        assert(calls==8 && !c.trigger_data_ok && !haptic_track_lock && !c.trigger_ack_lock && !c.payload_lock);
        assert(!c.upload_info_dwork.work.pending && cancelled==8*timeout);
    }
    puts("feedback snapshots=24 timeouts=16");
}
"""
        self.assertIn("timeouts=16", check(code))

    def test_probe_remove(self):
        code = (STUBS + functions(SOURCE, "oplus_haptic_track_thread", "oplus_haptic_feedback_probe") + "\n" +
                SOURCE[SOURCE.index("#if (LINUX_VERSION_CODE >= KERNEL_VERSION(6, 12, 0))\nstatic void oplus_haptic_feedback_remove"):
                       SOURCE.index("static const struct of_device_id oplus_haptic_drv_match")] + TEST)
        self.assertIn("cycles passed", check(code, "-pthread", "-Wno-unused-parameter"))


if __name__ == "__main__":
    unittest.main()
