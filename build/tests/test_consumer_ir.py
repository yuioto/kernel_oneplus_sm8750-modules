# SPDX-License-Identifier: GPL-2.0-only
"""Run Kookong's actual IR probe, send, conversion and removal code on a fake SPI bus."""
import unittest

from test_charging import BASE, PRELUDE, check

IR = BASE / "oplus/sensor/kernel/oplus_consumer_ir"
CORE = (IR / "oplus_ir_core.c").read_text()
SPI = (IR / "oplus_ir_spi.c").read_text()
HEADER = (BASE / "oplus/sensor/kernel/oplus_consumer_ir/oplus_ir_core.h").read_text()


def section(src, start, end):
    a = src.index(start)
    return src[a:src.index(end, a)]


STUBS = PRELUDE + r"""
#include <pthread.h>
#include <stddef.h>
#include <stdlib.h>
#include <stdatomic.h>
#include <sys/ioctl.h>
typedef uint32_t u32;
typedef uint64_t u64;
typedef uint8_t u8;
#define __user
#define U32_MAX UINT32_MAX
#define GFP_KERNEL 0
#define __GFP_ZERO 1
#define SPI_MODE_0 0
#define THIS_MODULE NULL
#define MISC_DYNAMIC_MINOR 255
#define EXPORT_SYMBOL(x)
#define EPROBE_DEFER 517
#define KERNEL_VERSION(a,b,c) ((a)*65536+(b)*256+(c))
#define LINUX_VERSION_CODE KERNEL_VERSION(7,3,0)
#define pr_err(...) ((void)0)
#define pr_info(...) ((void)0)
#define container_of(p,t,m) ((t *)((char *)(p)-offsetof(t,m)))
#define struct_size(p,m,n) (sizeof(*(p))+sizeof(*(p)->m)*(n))
#define DEFINE_MUTEX(m) pthread_mutex_t m = PTHREAD_MUTEX_INITIALIZER
#define mutex_lock(m) assert(!pthread_mutex_lock(m))
#define mutex_unlock(m) assert(!pthread_mutex_unlock(m))
#define IS_ERR(p) ((uintptr_t)(p) >= (uintptr_t)-4095)
#define PTR_ERR(p) ((long)(p))
#define kzalloc(n,f) calloc(1,n)
#define kfree(p) free(p)
#define vzalloc(n) calloc(1,n)
#define vfree(p) free(p)
#define of_get_named_gpio(...) (-ENOENT)
#define gpio_is_valid(g) ((g) >= 0)
#define gpio_request(...) (0)
#define gpio_direction_output(...) (0)
struct inode { int unused; };
struct file { void *private_data; };
struct file_operations {
    void *owner;
    int (*open)(struct inode *, struct file *);
    int (*release)(struct inode *, struct file *);
    long (*unlocked_ioctl)(struct file *, unsigned, unsigned long);
};
struct miscdevice { int minor; const char *name; const struct file_operations *fops; };
struct device_node { int unused; };
struct device { struct device_node *of_node; };
struct platform_device { struct device dev; void *data; };
struct spi_device { struct device dev; void *data; int mode; };
struct spi_transfer { unsigned len, speed_hz; u8 *tx_buf; };
struct spi_message { unsigned actual_length; struct spi_transfer *x; };
struct page { char unused; };
struct regulator { int refs; } rail;
struct kref { unsigned n; };
static void kref_init(struct kref *k) { k->n = 1; }
static void kref_get(struct kref *k) { assert(k->n); k->n++; }
static void kref_put(struct kref *k,void (*fn)(struct kref *)) {
    assert(k->n);
    if (!--k->n) fn(k);
}
#define platform_set_drvdata(p,v) ((p)->data = (v))
#define platform_get_drvdata(p) ((p)->data)
#define spi_set_drvdata platform_set_drvdata
#define spi_get_drvdata platform_get_drvdata
#define spi_message_init(m) memset(m,0,sizeof(*(m)))
#define spi_message_add_tail(t,m) ((m)->x = (t))
#define page_address(p) ((void *)(p))
enum faults { OK, GET, VOLTAGE, REGISTER, PAGES, ENABLE, SEND, PARTIAL, DISABLE, PATTERN_COPY };
static int fail, page_count, sent, enables, disables, registered;
static atomic_bool stall, transmitting, removal_started, removed;
static int of_property_read_u32(struct device_node *np, const char *key, u32 *v) {
    if (!strcmp(key,"vdd-min-vol") || !strcmp(key,"vdd-max-vol")) *v = 3056000;
    else if (!strcmp(key,"spi-max-frequency")) *v = 5000000;
    else if (!strcmp(key,"ir-spi-mode") || !strcmp(key,"vdd-type")) *v = 0;
    else return -ENOENT;
    return 0;
}
static struct regulator *devm_regulator_get(struct device *dev, const char *name) {
    assert(dev && !strcmp(name,"vdd"));
    return fail == GET ? (void *)(intptr_t)-EPROBE_DEFER : &rail;
}
static int regulator_set_voltage(struct regulator *r, int lo, int hi) {
    assert(r == &rail && lo == 3056000 && hi == lo);
    return fail == VOLTAGE ? -ERANGE : 0;
}
static int regulator_enable(struct regulator *r) {
    assert(!r->refs);
    if (fail == ENABLE) return -EIO;
    r->refs++;
    enables++;
    return 0;
}
static int regulator_disable(struct regulator *r) {
    assert(r->refs == 1);
    if (fail == DISABLE) return -EBUSY;
    r->refs--;
    disables++;
    return 0;
}
static int misc_register(struct miscdevice *m) {
    if (fail == REGISTER) return -EBUSY;
    assert(!registered && m->fops);
    registered = 1;
    return 0;
}
static void misc_deregister(struct miscdevice *m) { assert(registered); registered = 0; }
static u32 get_order(u32 bytes) {
    u32 bits = 0;
    while ((4096U << bits) < bytes) ++bits;
    return bits;
}
static struct page *alloc_pages(int flags, unsigned order) {
    if (fail == PAGES) return NULL;
    page_count++;
    size_t size = 4096U << order;
    return memset(malloc(size), (flags & __GFP_ZERO) ? 0 : 0xa5, size);
}
static void __free_pages(struct page *p, unsigned order) { assert(page_count-- > 0); free(p); }
static int copy_from_user(void *d, const void *s, size_t n) {
    if (fail == PATTERN_COPY && n > 8) return 1;
    memcpy(d,s,n);
    return 0;
}
#define copy_to_user(d,s,n) (memcpy(d,s,n), 0)
static int spi_sync(struct spi_device *dev, struct spi_message *m) {
    struct spi_transfer *x = m->x;
    assert(rail.refs == 1 && dev->mode == 0 && x->speed_hz == 5000000);
    assert(x->tx_buf && x->len >= 8 && x->tx_buf[0] == 255);
    ++sent;
    if (stall) {
        transmitting = true;
        while (stall) sched_yield();
    }
    for (unsigned i = x->len - 8; i < x->len; ++i) assert(!x->tx_buf[i]);
    m->actual_length = x->len - (fail == PARTIAL);
    return fail == SEND ? -ETIMEDOUT : 0;
}
"""

TEST = r"""
static struct platform_device p;
static struct spi_device spi;
static struct file fd;
static struct { int32_t freq; uint32_t size, data[3]; } pattern = {38000,3,{9000,4500,562}};
static int send_pattern(void) {
    return ir_unlocked_ioctl(&fd,IR_SEND_PATTERN,(unsigned long)&pattern);
}
static void open_core(struct file *f) {
    f->private_data = &((struct ir_core *)p.data)->misc_dev;
    assert(!ir_file_open(NULL,f));
}
static void *transmit(void *arg) { assert(!send_pattern()); return NULL; }
static void *unbind(void *arg) {
    removal_started = true;
    oplus_ir_spi_remove(&spi);
    removed = true;
    return NULL;
}
int main(void) {
    enum ir_interface inf;
    assert(oplus_ir_spi_probe(&spi) == -EPROBE_DEFER && !page_count);
    fail = GET;
    assert(ir_core_probe(&p) == -EPROBE_DEFER && !registered);
    fail = VOLTAGE;
    assert(ir_core_probe(&p) == -ERANGE && !registered);
    fail = REGISTER;
    assert(ir_core_probe(&p) == -EBUSY && !registered);
    fail = OK;
    assert(!ir_core_probe(&p));
    open_core(&fd);
    assert(send_pattern() == -ENODEV);
    fail = PAGES;
    assert(oplus_ir_spi_probe(&spi) == -ENOMEM && !page_count);
    assert(send_pattern() == -ENODEV);
    fail = OK;
    assert(!oplus_ir_spi_probe(&spi));
    struct spi_device duplicate = {};
    assert(oplus_ir_spi_probe(&duplicate) == -EBUSY && page_count == 1);
    assert(!ir_unlocked_ioctl(&fd,IR_GET_INF,(unsigned long)&inf) && inf == IR_HW_SPI);
    pattern.freq = 19999;
    assert(send_pattern() == -EFAULT);
    pattern.freq = 60001;
    assert(send_pattern() == -EFAULT);
    pattern.freq = 38000;
    pattern.size = 0;
    assert(send_pattern() == -EINVAL);
    pattern.size = 3;
    fail = PATTERN_COPY;
    assert(send_pattern() == -EFAULT);
    fail = ENABLE;
    assert(send_pattern() == -EIO && !enables && !sent && !disables);
    fail = SEND;
    assert(send_pattern() == -ETIMEDOUT && !rail.refs);
    fail = PARTIAL;
    assert(send_pattern() == -EIO && !rail.refs);
    fail = DISABLE;
    assert(send_pattern() == -EBUSY && rail.refs == 1);
    fail = OK;
    assert(!send_pattern() && !rail.refs && enables == disables);
    pattern.data[0] = 800000;
    fail = PAGES;
    assert(send_pattern() == -ENOMEM && !rail.refs);
    fail = OK;
    assert(!send_pattern() && page_count == 1);
    pattern.data[0] = UINT32_MAX;
    assert(send_pattern() == -ELNRNG && !rail.refs);
    pattern.data[0] = 8000000;
    assert(send_pattern() == -ELNRNG && !rail.refs);
    pattern.data[0] = 9000;
    for (int i = 0; i < 250; ++i) {
        pattern.freq = i & 1 ? 20000 : 60000;
        assert(!send_pattern() && !rail.refs && enables == disables);
    }
    fail = DISABLE;
    assert(send_pattern() == -EBUSY);
    fail = OK;
    ir_core_remove(&p);
    assert(!rail.refs && send_pattern() == -ENODEV);
    assert(!ir_core_probe(&p) && send_pattern() == -ENODEV);
    ir_file_close(NULL,&fd);
    open_core(&fd);
    assert(!send_pattern());
    pthread_t tx, rm;
    stall = true;
    assert(!pthread_create(&tx,NULL,transmit,NULL));
    while (!transmitting) sched_yield();
    assert(!pthread_create(&rm,NULL,unbind,NULL));
    while (!removal_started) sched_yield();
    assert(pthread_mutex_trylock(&ir_lock) == EBUSY && !removed && page_count == 1);
    stall = false;
    assert(!pthread_join(tx,NULL) && !pthread_join(rm,NULL) && removed);
    assert(!page_count && !rail.refs && enables == disables && send_pattern() == -ENODEV);
    assert(!oplus_ir_spi_probe(&spi) && !send_pattern());
    oplus_ir_spi_remove(&spi);
    ir_file_close(NULL,&fd);
    ir_core_remove(&p);
    assert(!registered && !page_count && !rail.refs && enables == disables);
    printf("IR transfers=%d balanced power votes=%d, failure and rebind checks passed\n",sent,enables);
}
"""


class ConsumerIrTests(unittest.TestCase):
    def test_spi(self):
        code = (STUBS + section(HEADER, "#define IR_CALCUL_WAVE_GAIN", "#ifdef assert") +
                section(HEADER, "enum ir_interface {", "int oplus_ir_to_hw_data(") +
                section(CORE, "#define IR_BYTE_POS_INDEX", "static struct of_device_id") +
                section(SPI, "#define SPI_IR_MAX_SIZE", "static const struct spi_device_id") + TEST)
        self.assertIn("checks passed", check(code, "-pthread", "-Wno-unused-parameter", "-Wno-pointer-sign"))


if __name__ == "__main__":
    unittest.main()
