# SPDX-License-Identifier: GPL-2.0-only
"""Test the HBP cdev implementation with host VFS and waitqueue stubs."""
import re
import unittest

from test_charging import check, declaration
from test_hbp import HBP, LOCKS
from test_lpm import functions

SOURCE = (HBP / "syna_tcm2_sysfs.c").read_text()
RUNTIME = (HBP / "syna_tcm2_runtime.h").read_text()

STUBS = LOCKS + r"""
#include <sched.h>
#include <unistd.h>
#define __user
#define USE_UNLOCKED_IOCTL
#define USE_COMPAT_IOCTL
#define ENABLE_EXTERNAL_FRAME_PROCESS
#define HAS_TESTING_FEATURE
#define KERNEL_VERSION(a,b,c) (((a)<<16) + ((b)<<8) + (c))
#define LINUX_VERSION_CODE KERNEL_VERSION(7,3,2)
#define IS_REMOVE 9
#define REPORT_TYPES 256
#define PAGE_SIZE 4096
#define THIS_MODULE ((void *)1)
#define PLATFORM_DRIVER_NAME "synaptics_tcm_hbp"
#define CHAR_DEVICE_NAME "tcm_hbp"
#define MINOR(x) ((x) & 0xff)
#define _IOC_NR(c) ((c) & 0xff)
#define compat_ptr(x) ((void *)(uintptr_t)(x))
#define DEFINE_MUTEX(name) pthread_mutex_t name = PTHREAD_MUTEX_INITIALIZER
#define DECLARE_RWSEM(name) pthread_rwlock_t name = PTHREAD_RWLOCK_INITIALIZER
#define up_read(m) assert(!pthread_rwlock_unlock(m))
#define down_write(m) assert(!pthread_rwlock_wrlock(m))
#define up_write(m) assert(!pthread_rwlock_unlock(m))
#define INIT_LIST_HEAD(p) (*(p)=0)
#define list_empty(p) (!*(p))
#define cpu_to_le32(x) (x)
#define jiffies (100UL)
static _Thread_local unsigned requested_ms;
#define msecs_to_jiffies(m) (requested_ms = (m))
#define kmalloc(n,flags) malloc(n)
#define kfree free
#define syna_pal_mem_set memset
#define syna_pal_mem_free free
#undef READ_ONCE
#undef WRITE_ONCE
#define READ_ONCE(x) __atomic_load_n(&(x),__ATOMIC_ACQUIRE)
#define WRITE_ONCE(x,y) __atomic_store_n(&(x),(y),__ATOMIC_RELEASE)
typedef uint32_t compat_uptr_t;
typedef uint32_t __le32;
typedef pthread_mutex_t syna_pal_mutex_t;
struct file { void *private_data; };
struct kobject { unsigned refs, dynamic; };
struct cdev { struct kobject kobj; const void *ops; void *owner; bool added; };
struct inode { struct cdev *i_cdev; };
struct class { void (*devnode)(void); };
struct device { struct kobject kobj; };
struct platform_device { struct device dev; };
struct kobj_attribute { int dummy; };
struct tcm_buffer { unsigned char *buf; size_t len; };
struct syna_tcm {
    struct platform_device *pdev;
    struct class *device_class;
    struct device *device;
    struct kobject *sysfs_dir;
    dev_t char_dev_num;
    int driver_current_state, char_dev_ref_count;
    unsigned use_short_frame_waiting, waiting_frame, wait_frame;
    unsigned frame_fifo_queue, fifo_remaining_frame;
    unsigned char report_to_queue[REPORT_TYPES];
    bool is_connected, is_attn_redirecting, hbp_enabled;
    syna_pal_mutex_t extif_mutex, mutex;
    void *userspace_app_info;
    int (*dev_resume)(struct device *);
    int (*dev_suspend)(struct device *);
    pid_t pid;
};

static struct tcm_buffer g_cdev_cbuf;
static pthread_mutex_t g_fifo_queue_mutex;
static unsigned g_sysfs_io_polling_interval;
static int g_sysfs_extra_bytes_read;
static const int device_fops, attr_group;
static int fail_at, regions, classes, nodes, cdevs, dirs, groups, tests, devices;
static int buffers, locks, disabled, cleanups, pid_calls, copied, copy_error, alloc_error;
static struct cdev *current;
static struct class only_class;
static struct device only_device;
static struct platform_device platform;
static struct syna_tcm *target;
static atomic_int waiters, reads, held, proceed, stopped, woke, blocked;
static pthread_cond_t wait_cond = PTHREAD_COND_INITIALIZER;
static pthread_mutex_t wait_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_t opener;
static bool race_publish;
static void on_publish(struct cdev *);
static void check_publish_lock(void);
static void syna_cdev_devnode(void) { }
static void down_read(pthread_rwlock_t *sem) {
    atomic_fetch_add(&reads, 1);
    assert(!pthread_rwlock_rdlock(sem));
}
static void await(atomic_int *value, int count) {
    while (atomic_load(value) < count) sched_yield();
}
static int alloc_chrdev_region(dev_t *v, int first, int n, const char *name) {
    assert(!regions && !first && n == 1 && !strcmp(name,PLATFORM_DRIVER_NAME));
    if (fail_at == 1) return -ENOSPC;
    *v = 256; ++regions;
    return 0;
}
static void unregister_chrdev_region(dev_t v, int n) {
    assert(v == 256 && n == 1 && regions == 1 && !devices && !nodes);
    --regions;
}
static struct class *class_create(const char *name) {
    assert(!classes && regions);
    if (fail_at == 2) return ERR_PTR(-EAGAIN);
    ++classes;
    return &only_class;
}
static void class_destroy(struct class *p) {
    assert(p == &only_class && classes == 1 && !devices);
    --classes;
}
static struct cdev *cdev_alloc(void) {
    if (fail_at == 3) return NULL;
    struct cdev *c = calloc(1, sizeof(*c));
    assert(c);
    c->kobj.refs = c->kobj.dynamic = 1;
    ++cdevs;
    return c;
}
static void kobject_put(struct kobject *k) {
    assert(k && k->refs);
    if (!--k->refs) {
        if (k->dynamic) { assert(cdevs && !((struct cdev *)k)->added); --cdevs; }
        else { assert(!groups && !tests && dirs); --dirs; }
        free(k);
    }
}
static int cdev_add(struct cdev *node, dev_t dev, int n) {
    check_publish_lock();
    assert(!nodes && groups == 1 && tests == 1);
    assert(node->ops == &device_fops && node->owner == THIS_MODULE);
    assert(target->wait_frame == 0xcafe && target->pdev && buffers && locks == 2);
    if (fail_at == 7) return -EBUSY;
    node->added = true;
    current = node;
    ++nodes;
    if (race_publish) on_publish(current);
    return 0;
}
static void cdev_del(struct cdev *node) {
    assert(nodes == 1 && current == node && node->added);
    current = NULL; node->added = false;
    --nodes;
    kobject_put(&node->kobj);
}
static struct device *device_create(struct class *cls, void *parent, dev_t nr, void *data,
                                    const char *fmt, int minor) {
    check_publish_lock();
    assert(nodes && !devices && cls->devnode == syna_cdev_devnode);
    assert(!minor && nr == 256 && !strcmp(fmt,"tcm_hbp%d"));
    if (fail_at == 8) return ERR_PTR(-ERANGE);
    ++devices;
    return &only_device;
}
static void device_destroy(struct class *cls, dev_t nr) {
    assert(devices == 1 && cls == &only_class && nr == 256);
    --devices;
}
static struct kobject *kobject_create_and_add(const char *name, struct kobject *parent) {
    assert(!dirs && !strcmp(name,"sysfs") && parent == &platform.dev.kobj);
    if (fail_at == 4) return NULL;
    struct kobject *k = calloc(1,sizeof(*k));
    assert(k); k->refs = 1; ++dirs;
    return k;
}
static int sysfs_create_group(struct kobject *k, const int *group) {
    assert(group == &attr_group && k == target->sysfs_dir && !groups && dirs == 1);
    if (fail_at == 5) return -EIO;
    ++groups; return 0;
}
static void sysfs_remove_group(struct kobject *k, const int *group) {
    assert(k == target->sysfs_dir && !tests && groups == 1);
    --groups;
}
static int syna_testing_create_dir(struct syna_tcm *t, struct kobject *k) {
    assert(groups && !tests && k == t->sysfs_dir);
    if (fail_at == 6) return -ENXIO;
    ++tests; return 0;
}
static void syna_testing_remove_dir(void) { assert(tests == 1); --tests; }
"""

WAIT = r"""
static void syna_pal_mutex_alloc(syna_pal_mutex_t *m) {
    assert(!pthread_mutex_init(m,NULL)); ++locks;
}
static void syna_pal_mutex_free(syna_pal_mutex_t *m) {
    assert(!pthread_mutex_destroy(m)); --locks;
}
static void syna_tcm_buf_init(struct tcm_buffer *b) {
    assert(!buffers); *b = (struct tcm_buffer){0}; ++buffers;
}
static void syna_tcm_buf_release(struct tcm_buffer *b) {
    assert(buffers == 1); free(b->buf); --buffers;
}
static bool buf_locked;
#define syna_tcm_buf_lock(b) do { assert(!buf_locked); buf_locked = true; } while (0)
#define syna_tcm_buf_unlock(b) do { assert(buf_locked); buf_locked = false; } while (0)
static int syna_tcm_buf_alloc(struct tcm_buffer *b, unsigned n) {
    assert(buf_locked && buffers);
    if (alloc_error) return -ENOMEM;
    b->buf = realloc(b->buf, n); b->len = n;
    assert(b->buf); return 0;
}
static int user_copy(void *dst, const void *src, size_t n) {
    if (copy_error && --copy_error == 0) return 1;
    assert(dst && src);
    if (dst == g_cdev_cbuf.buf) assert(n <= g_cdev_cbuf.len);
    memcpy(dst,src,n); ++copied; return 0;
}
#define copy_from_user user_copy
#define copy_to_user user_copy
static void syna_cdev_clean_queue(struct syna_tcm *t) {
    mutex_lock(&g_fifo_queue_mutex);
    t->frame_fifo_queue = 0;
    WRITE_ONCE(t->fifo_remaining_frame,0);
    ++cleanups;
    mutex_unlock(&g_fifo_queue_mutex);
}
static int syna_set_signal_pid(struct syna_tcm *t, pid_t nr) {
    ++pid_calls;
    if (nr == 99) return -ESRCH;
    t->pid = nr;
    return 0;
}
static void pause_io(void);
static int syna_dev_disable_hbp_mode(struct syna_tcm *t) {
    pause_io();
    assert(pthread_mutex_trylock(&t->mutex)==EBUSY);
    assert(pthread_mutex_trylock(&t->extif_mutex)==EBUSY);
    ++disabled; t->hbp_enabled = false;
    return 0;
}
#define init_waitqueue_head(p) (*(p) = 0xcafe)
#define wait_event_interruptible_timeout(q,condition,delay) ({ \
    assert((q)==0xcafe && (delay)>0); \
    mutex_lock(&wait_lock); ++waiters; \
    while (!(condition)) assert(!pthread_cond_wait(&wait_cond,&wait_lock)); \
    --waiters; mutex_unlock(&wait_lock); 1L; })
static void wake_up_interruptible_all(unsigned *q) {
    assert(*q==0xcafe);
    mutex_lock(&wait_lock);
    ++woke;
    assert(!pthread_cond_broadcast(&wait_cond));
    mutex_unlock(&wait_lock);
}
static void syna_cdev_update_doze_state_report_queue(struct syna_tcm *t) {
    assert(READ_ONCE(t->use_short_frame_waiting));
    mutex_lock(&g_fifo_queue_mutex);
    t->frame_fifo_queue = 1; WRITE_ONCE(t->fifo_remaining_frame,1);
    mutex_unlock(&g_fifo_queue_mutex);
    wake_up_interruptible_all(&t->wait_frame);
}
static void pause_io(void) {
    if (atomic_load(&held)) {
        ++blocked;
        await(&proceed,1);
    }
}
static int syna_cdev_ioctl_raw_read(struct syna_tcm *t, const unsigned char *buf,
                                    unsigned size, unsigned n) {
    assert(t == target && size == n); pause_io(); return n;
}
static int syna_cdev_ioctl_raw_write(struct syna_tcm *t, const unsigned char *buf,
                                     unsigned size, unsigned n) {
    assert(t == target && size == n); pause_io(); return n;
}
static int syna_cdev_ioctl_old_dispatch(struct syna_tcm *t, unsigned cmd, unsigned long arg) {
    assert(t == target && cmd < STD_IOCTL_BEGIN); return 17;
}
static int power(struct device *dev) {
    assert(dev == &platform.dev); pause_io(); return 0;
}
"""
DISPATCH = r"""
static int syna_cdev_ioctl_dispatch(struct syna_tcm *t, unsigned cmd, const unsigned char *ptr,
                                    unsigned size, unsigned *length) {
    assert(t == target);
    if (cmd == STD_CHECK_FRAMES_ID) {
        assert(t->waiting_frame);
        return syna_cdev_ioctl_check_frame(t,ptr,size,*length);
    }
    if (cmd == STD_SET_PID_ID)
        return syna_cdev_ioctl_store_pid(t,ptr,size,*length);
    if (cmd == CUS_SET_DRIVER_STATUS_ID)
        return syna_cdev_ioctl_set_driver_status(t,ptr,size,*length);
    return -EINVAL;
}
"""

TESTS = r"""
static void check_publish_lock(void) {
    assert(!pthread_rwlock_trywrlock(&syna_cdev_users));
    assert(!pthread_rwlock_unlock(&syna_cdev_users));
}
static atomic_int starting;
static struct inode pending_inode;
static struct file pending_file;
static int pending_rc;
static uint32_t payload;
static struct syna_ioctl_data native = {4,4,(unsigned char *)&payload};
static struct syna_tcm_ioctl_data_compat compat;
static void *early_open(void *arg) {
    atomic_fetch_add(&starting, 1);
    pending_rc = syna_cdev_open(&pending_inode,&pending_file);
    return NULL;
}
static void on_publish(struct cdev *c) {
    int start = starting;
    pending_inode.i_cdev = c; ++c->kobj.refs;
    pending_file.private_data = NULL;
    assert(!pthread_create(&opener,NULL,early_open,NULL));
    await(&starting,start+1);
}
static void prepare(struct syna_tcm *t) {
    *t = (struct syna_tcm){ .is_connected=true, .pdev=&platform,
                            .dev_suspend=power,.dev_resume=power };
    target = t;
    assert(!pthread_mutex_init(&t->mutex,NULL));
    assert(!syna_cdev_prepare(t));
    assert(syna_cdev_prepare(t)==-EBUSY);
    assert(!t->fifo_remaining_frame && !t->char_dev_num && !t->char_dev_ref_count);
    assert(!READ_ONCE(syna_cdev_stopping));
}
static void publish(struct syna_tcm *t) {
    prepare(t);
    assert(!syna_cdev_create_sysfs(t,&platform));
    assert(current && current==syna_cdev_node);
    assert(syna_cdev_create_sysfs(t,&platform)==-EBUSY);
    assert(t->device && t->device_class && t->sysfs_dir);
}
static void unpublished(struct syna_tcm *t) {
    assert(!current && !nodes && !groups && !tests && !dirs && !classes && !regions && !devices);
    assert(!t->sysfs_dir && !t->device && !t->device_class && !t->char_dev_num);
}
static void finish(struct syna_tcm *t) {
    syna_cdev_remove_sysfs(t);
    syna_cdev_remove_sysfs(t);
    syna_cdev_stop(t);
    unpublished(t);
    assert(!syna_cdev_owner && !syna_cdev_node && syna_cdev_stopping);
    assert(!t->userspace_app_info && !g_cdev_cbuf.buf && !locks && !buffers && !buf_locked);
    assert(!pthread_mutex_destroy(&t->mutex));
}
static void faults(void) {
    int errors[]={0,-ENOSPC,-EAGAIN,-ENOMEM,-ENOMEM,-EIO,-ENXIO,-EBUSY,-ERANGE};
    struct syna_tcm t, other={0};
    assert(syna_cdev_prepare(NULL)==-EINVAL);
    syna_cdev_stop(NULL); syna_cdev_remove_sysfs(NULL);
    assert(syna_cdev_create_sysfs(&other,&platform)==-ENODEV);
    for (fail_at=1; fail_at<=8; ++fail_at) {
        prepare(&t);
        assert(syna_cdev_prepare(&other)==-EBUSY);
        syna_cdev_stop(&other); syna_cdev_remove_sysfs(&other);
        assert(syna_cdev_owner==&t && !syna_cdev_stopping);
        race_publish = fail_at == 8;
        assert(syna_cdev_create_sysfs(&t,&platform)==errors[fail_at]);
        if (race_publish) {
            assert(!pthread_join(opener,NULL)); assert(pending_rc==-ENODEV);
            assert(!pending_file.private_data); kobject_put(&pending_inode.i_cdev->kobj);
        }
        unpublished(&t); assert(!cdevs); finish(&t);
    }
    fail_at=0;
    race_publish=true;
    publish(&t);
    assert(!pthread_join(opener,NULL)); assert(!pending_rc);
    assert(pending_file.private_data==current && current->kobj.refs==2);
    assert(!syna_cdev_release(&pending_inode,&pending_file));
    kobject_put(&pending_inode.i_cdev->kobj);
    finish(&t); assert(!cdevs);
    race_publish=false;
}
static void pin(struct file *fp, struct inode *ino) {
    ino->i_cdev=current; ++current->kobj.refs;
    assert(!syna_cdev_open(ino,fp) && fp->private_data==current);
    assert(target->char_dev_ref_count==1 && !target->pid);
    assert(!g_sysfs_io_polling_interval && !g_sysfs_extra_bytes_read);
}
static void drop(struct file *fp, struct inode *ino) {
    assert(!syna_cdev_release(ino,fp) && !fp->private_data);
    kobject_put(&ino->i_cdev->kobj);
}
static long invoke(struct file *fp, unsigned cmd, bool compat_call) {
    if (compat_call) return syna_cdev_compat_ioctls(fp,cmd,(unsigned long)&compat);
    return syna_cdev_ioctls(fp,cmd,(unsigned long)&native);
}
static long set_short(struct file *fp, bool compat_call) {
    static hbp_driver_info_t info = { .short_frame_waiting = 1 };
    struct syna_ioctl_data arg = {sizeof(info),sizeof(info),(unsigned char *)&info};
    struct syna_tcm_ioctl_data_compat arg32 = {sizeof(info),sizeof(info),(compat_uptr_t)(uintptr_t)&info};
    assert((uintptr_t)&info <= UINT32_MAX);
    if (compat_call)
        return syna_cdev_compat_ioctls(fp,CUS_SET_DRIVER_STATUS_ID,(unsigned long)&arg32);
    return syna_cdev_ioctls(fp,CUS_SET_DRIVER_STATUS_ID,(unsigned long)&arg);
}
static void restart(bool abi) {
    struct syna_tcm t;
    struct file fp={0},busy={0};
    struct inode ino;
    publish(&t); pin(&fp,&ino);
    assert(!set_short(&fp,abi));
    assert(syna_cdev_open(&ino,&busy)==-EBUSY);
    payload=60000;
    assert(!invoke(&fp,STD_CHECK_FRAMES_ID,abi) && requested_ms==MINIMUM_WAITING_TIME);
    drop(&fp,&ino);
    pin(&fp,&ino);
    t.frame_fifo_queue=1;
    WRITE_ONCE(t.fifo_remaining_frame,1);
    payload=60000;
    assert(!invoke(&fp,STD_CHECK_FRAMES_ID,abi));
    assert(requested_ms==60000);
    drop(&fp,&ino); finish(&t); assert(!cdevs);
}
static void normal(void) {
    struct syna_tcm t;
    struct file fp={0},other={0};
    struct inode ino;
    struct kobject wrong={0};
    char buf[8]={0};
    publish(&t); pin(&fp,&ino);
    assert(syna_cdev_open(&ino,&other)==-EBUSY);
    assert(syna_cdev_read(&fp,buf,8,NULL)==8 && syna_cdev_write(&fp,buf,8,NULL)==8);
    assert(!syna_cdev_read(&fp,buf,0,NULL) && !syna_cdev_write(&fp,buf,0,NULL));
    assert(syna_sysfs_pwr_store(&wrong,NULL,"resume",6)==-ENODEV);
    assert(syna_sysfs_pwr_store(t.sysfs_dir,NULL,"resume",6)==6);
    assert(syna_sysfs_pwr_store(t.sysfs_dir,NULL,"bad",3)==-EINVAL);
    t.is_connected=false;
    assert(syna_sysfs_pwr_store(t.sysfs_dir,NULL,"suspend",7)==7);
    t.is_connected=true;
    for (int api=0;api<=1;++api) {
        assert(invoke(&fp,1,api)==17);
        assert(invoke(&fp,STD_IOCTL_BEGIN,api)==1);
        payload=67+api;
        assert(!invoke(&fp,STD_SET_PID_ID,api) && t.pid==(pid_t)payload);
        payload=99;
        assert(invoke(&fp,STD_SET_PID_ID,api)==-ESRCH);
        alloc_error=1;
        assert(invoke(&fp,STD_SET_PID_ID,api)==-ENOMEM);
        alloc_error=0;
        native.data_length=compat.data_length=5;
        assert(invoke(&fp,STD_SET_PID_ID,api)==-EINVAL);
        native.data_length=compat.data_length=4;
        payload=70+api;
        for (int i=1;i<=3;++i) {
            copy_error=i;
            assert(invoke(&fp,STD_SET_PID_ID,api)==-EBADE);
            assert(!buf_locked && !copy_error);
        }
        copy_error=1;
        assert(invoke(&fp,STD_CHECK_FRAMES_ID,api)==-EBADE && !t.waiting_frame);
    }
    WRITE_ONCE(t.driver_current_state, IS_REMOVE);
    assert(syna_cdev_open(&ino,&other)==-ENODEV);
    assert(syna_cdev_read(&fp,buf,8,NULL)==-ENODEV);
    assert(syna_cdev_write(&fp,buf,8,NULL)==-ENODEV);
    assert(syna_sysfs_pwr_store(t.sysfs_dir,NULL,"resume",6)==-ENODEV);
    assert(invoke(&fp,STD_IOCTL_BEGIN,false)==-ENODEV && invoke(&fp,STD_IOCTL_BEGIN,true)==-ENODEV);
    WRITE_ONCE(t.driver_current_state,0);
    int prev=disabled;
    t.hbp_enabled=true; t.userspace_app_info=malloc(8);
    drop(&fp,&ino);
    assert(!t.pid && !t.char_dev_ref_count && disabled==prev+1);
    finish(&t); assert(!cdevs);
}
static void rebind(void) {
    struct syna_tcm t;
    struct inode old,now;
    struct file prev={0},fp={0},delayed={0};
    publish(&t); pin(&prev,&old);
    payload=42; assert(!invoke(&prev,STD_SET_PID_ID,false));
    t.frame_fifo_queue=1; t.fifo_remaining_frame=1;
    syna_cdev_stop(&t); syna_cdev_stop(&t);
    unpublished(&t);
    assert(!t.pid && !t.char_dev_ref_count && t.fifo_remaining_frame==1);
    assert(cdevs==1 && locks==2 && buffers==1);
    assert(syna_cdev_create_sysfs(&t,&platform)==-ENODEV);
    assert(syna_cdev_read(&prev,NULL,0,NULL)==-ENODEV);
    finish(&t);
    assert(!t.fifo_remaining_frame && cdevs==1);
    publish(&t); pin(&fp,&now);
    assert(old.i_cdev!=now.i_cdev);
    payload=56; assert(!invoke(&fp,STD_SET_PID_ID,false));
    int nr=pid_calls, nclean=cleanups, nocopy=copied;
    assert(syna_cdev_open(&old,&delayed)==-ENODEV);
    assert(syna_cdev_read(&prev,NULL,4,NULL)==-ENODEV);
    assert(syna_cdev_write(&prev,NULL,0,NULL)==-ENODEV);
    assert(invoke(&prev,CUS_SET_DRIVER_STATUS_ID,true)==-ENODEV);
    assert(invoke(&prev,STD_SET_PID_ID,false)==-ENODEV);
    drop(&prev,&old);
    assert(!t.use_short_frame_waiting && t.pid==56 && t.char_dev_ref_count==1);
    assert(nr==pid_calls && nclean==cleanups && nocopy==copied && cdevs==1);
    drop(&fp,&now); finish(&t); assert(!cdevs);
}
static struct file active;
static bool compat_wait;
static long wait_rc, blocked_rc, queued_rc;
static void *wait_frame(void *arg) {
    wait_rc=invoke(&active,STD_CHECK_FRAMES_ID,compat_wait);
    return NULL;
}
static void *hold_io(void *arg) {
    if ((uintptr_t)arg == 1)
        blocked_rc=syna_sysfs_pwr_store(target->sysfs_dir,NULL,"resume",6);
    else
        blocked_rc=syna_cdev_read(&active,NULL,7,NULL);
    return NULL;
}
static void *queue_io(void *arg) {
    queued_rc=syna_cdev_write(&active,NULL,2,NULL);
    return NULL;
}
static void *disconnect(void *arg) {
    syna_cdev_stop(target);
    ++stopped;
    return NULL;
}
static void wait_race(bool use_compat, bool stop) {
    struct syna_tcm t;
    struct inode ino;
    pthread_t reader;
    publish(&t); pin(&active,&ino);
    compat_wait=use_compat;
    payload=60000;
    int before=woke;
    assert(!pthread_create(&reader,NULL,wait_frame,NULL));
    await(&waiters,1);
    if (stop)
        syna_cdev_stop(&t);
    else
        assert(!set_short(&active,!use_compat));
    assert(!pthread_join(reader,NULL));
    assert(wait_rc==(stop ? -ENODEV : 0));
    assert(!waiters && (woke==before+1) && !t.waiting_frame);
    if (!stop) assert(payload==1 && t.use_short_frame_waiting);
    drop(&active,&ino); finish(&t); assert(!cdevs);
}
static void drain(bool sysfs) {
    struct syna_tcm t;
    struct inode ino;
    pthread_t reader,queued,unbind;
    publish(&t); pin(&active,&ino);
    proceed=0; held=1; blocked=0; stopped=0;
    assert(!pthread_create(&reader,NULL,hold_io,(void *)(uintptr_t)sysfs));
    await(&blocked,1);
    int before=reads;
    assert(!pthread_create(&queued,NULL,queue_io,NULL));
    await(&reads,before+1);
    assert(!pthread_create(&unbind,NULL,disconnect,NULL));
    while (!READ_ONCE(syna_cdev_stopping)) sched_yield();
    assert(!stopped && buffers && locks && devices && groups);
    proceed=1;
    assert(!pthread_join(reader,NULL));
    assert(!pthread_join(queued,NULL));
    assert(!pthread_join(unbind,NULL));
    assert(blocked_rc==(sysfs ? 6 : 7) && queued_rc==-ENODEV && stopped==1);
    held=0;
    drop(&active,&ino); finish(&t); assert(!cdevs);
}
static void *close_active(void *data) {
    assert(!syna_cdev_release(data,&active));
    return NULL;
}
static void close_race(void) {
    struct syna_tcm t;
    struct inode ino;
    pthread_t closer,unbind;
    publish(&t); pin(&active,&ino);
    t.hbp_enabled=true;
    int prev=disabled;
    held=1; blocked=0; proceed=0; stopped=0;
    assert(!pthread_create(&closer,NULL,close_active,&ino));
    await(&blocked,1);
    assert(!pthread_create(&unbind,NULL,disconnect,NULL));
    while (!READ_ONCE(syna_cdev_stopping)) sched_yield();
    assert(!stopped && devices && dirs && locks==2 && buffers);
    proceed=1;
    assert(!pthread_join(closer,NULL));
    assert(!pthread_join(unbind,NULL));
    assert(disabled==prev+1 && stopped && !active.private_data);
    assert(cdevs==1 && ino.i_cdev->kobj.refs==1);
    kobject_put(&ino.i_cdev->kobj);
    held=0;
    finish(&t); assert(!cdevs);
}
int main(void) {
    _Static_assert(sizeof(compat)==12,"32-bit ioctl data");
    _Static_assert(sizeof(native)==16,"64-bit ioctl data");
    assert((uintptr_t)&payload<=UINT32_MAX);
    compat=(struct syna_tcm_ioctl_data_compat){4,4,(compat_uptr_t)(uintptr_t)&payload};
    faults(); normal(); restart(false); restart(true);
    for (int n=0;n<32;++n) {
        rebind();
        wait_race(n&1,true);
        wait_race(n&1,false);
        drain(n&1);
        close_race();
    }
    assert(!cdevs && !locks && !buffers && !current);
    printf("cdev errors=8 publish=2 restart=2 rebind=32 waits=64 drain=32 close=32 refs=0\n");
}
"""


def cdev_source():
    constants = "\n".join(re.findall(
        r"(?m)^#define (?:STD_IOCTL_BEGIN|STD_CHECK_FRAMES_ID|STD_SET_PID_ID|"
        r"CUS_SET_DRIVER_STATUS_ID|MINIMUM_WAITING_TIME)\s+.*", SOURCE))
    globals_ = SOURCE[SOURCE.index("static DEFINE_MUTEX(syna_cdev_admin)"):
                      SOURCE.index("static bool syna_cdev_stopping = true;") + len("static bool syna_cdev_stopping = true;")]
    native = SOURCE[SOURCE.index("#ifdef USE_UNLOCKED_IOCTL\nstatic long syna_cdev_ioctls"):
                    SOURCE.index("#ifdef USE_COMPAT_IOCTL\n/**\n * syna_cdev_compat_ioctls")]
    info = SOURCE[SOURCE.index("typedef struct hbp_driver_info_s {"):
                  SOURCE.index("} hbp_driver_info_t;") + len("} hbp_driver_info_t;")]
    return "\n".join([STUBS, constants, globals_, info, declaration(SOURCE, "struct syna_ioctl_data"),
                      declaration(SOURCE, "struct syna_tcm_ioctl_data_compat"), WAIT,
                      functions(RUNTIME, "syna_pal_le4_to_uint"),
                      functions(SOURCE, "syna_cdev_begin", "syna_cdev_end", "syna_sysfs_pwr_store",
                                "syna_sysfs_create_dir", "syna_sysfs_remove_dir", "syna_cdev_lock_frame",
                                "syna_cdev_ioctl_check_frame", "syna_cdev_ioctl_store_pid",
                                "syna_cdev_ioctl_set_driver_status"),
                      DISPATCH, native,
                      functions(SOURCE, "syna_cdev_compat_ioctls", "syna_cdev_read", "syna_cdev_write",
                                "syna_cdev_open", "syna_cdev_release", "syna_cdev_prepare",
                                "syna_cdev_create_sysfs", "syna_cdev_stop_locked", "syna_cdev_stop",
                                "syna_cdev_remove_sysfs"), TESTS])


class HbpCdevTests(unittest.TestCase):
    def test_lifetime(self):
        self.assertEqual(check(cdev_source(), "-pthread", "-Wno-unused-parameter"),
                         "cdev errors=8 publish=2 restart=2 rebind=32 waits=64 drain=32 close=32 refs=0")

    def test_sysfs_callbacks(self):
        callbacks = re.findall(r"(?m)^static ssize_t (syna_sysfs_\w+)\(", SOURCE)
        self.assertEqual(len(callbacks), 6)
        for name in callbacks:
            body = functions(SOURCE, name)
            self.assertIn("syna_cdev_begin(NULL, kobj, false)", body)
            self.assertIn("syna_cdev_end(tcm)", body)
            self.assertNotIn("g_sysfs_dir", body)
