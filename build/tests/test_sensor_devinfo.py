# SPDX-License-Identifier: GPL-2.0-only
"""Exercise Hummer sensor SMEM, calibration proc entries and platform lifetime."""
import re
import unittest

from test_charging import BASE, PRELUDE, check, declaration
from test_lpm import functions

SENSOR = BASE / "oplus/sensor/kernel/qcom/sensor"
DRIVER = (SENSOR / "oplus_sensor_devinfo.c").read_text()
PRESS = (SENSOR / "oplus_press_cali_info.c").read_text()
HEADER = (SENSOR / "oplus_sensor_devinfo.h").read_text()

STUBS = PRELUDE + r"""
#include <stdlib.h>
#include <pthread.h>
#include <sys/types.h>
#define KERNEL_VERSION(a,b,c) (10000*(a) + 100*(b) + (c))
#define EPROBE_DEFER 517
#define QCOM_SMEM_HOST_ANY UINT_MAX
#define GFP_KERNEL 0
#define __init
#define __exit
#define __user
#define IS_ERR(p) ((uintptr_t)(p) >= (uintptr_t)-4095)
#define ERR_PTR(e) ((void *)(intptr_t)(e))
#define PTR_ERR(p) ((long)(p))
#define pr_info(...) ((void)0)
#define pr_err(...) ((void)0)
#define printk(...) ((void)0)
#define SENSOR_DEVINFO_DEBUG(...) ((void)0)
static int dev_err_probe(void *dev, int error, const char *fmt, ...) { return error; }
#define DEFINE_MUTEX(m) pthread_mutex_t m = PTHREAD_MUTEX_INITIALIZER
#define mutex_lock(m) assert(!pthread_mutex_lock(m))
#define mutex_unlock(m) assert(!pthread_mutex_unlock(m))
#define copy_to_user(d,s,n) (memcpy(d,s,n),0)
#define platform_set_drvdata(p,v) ((p)->data = (v))
#define platform_get_drvdata(p) ((p)->data)
#define sensor_ldo_init(d) assert(0)
#define oplus_device_dir_redirect(chip) assert((chip) == &smem)
#define parse_physical_sensor_common_dts(hw,child) assert(!(hw))
#define parse_each_physical_sensor_dts(hw,child) assert(!(hw))
#define parse_each_virtual_sensor_dts parse_mag_fusion_sensor_dts
struct file { int dummy; };
struct device_node { struct device_node *child; };
struct device { struct device_node *of_node; };
struct platform_device { struct device dev; struct sensor_info *data; };
struct proc_dir_entry { const char *name; };
static struct device_node mag, root = { &mag };
#define for_each_child_of_node(n,c) for ((c)=(n)->child; (c); (c)=NULL)
static bool of_property_read_bool(struct device_node *node, const char *key) {
    return node == &mag && !strcmp(key,"is-virtual-sensor");
}
static int property(struct device_node *node, const char *key, void *dest) {
    if (node != &mag) return -EINVAL;
    int value;
    if (!strcmp(key,"sensor-type")) value = 6;
    else if (!strcmp(key,"drop_zero")) value = 1;
    else if (!strcmp(key,"fold-feature") || !strcmp(key,"fusion-type")) value = 0;
    else return -EINVAL;
    memcpy(dest,&value,sizeof(value));
    return 0;
}
#define of_property_read_u32 property
"""

MODEL = r"""
static struct sensor_info smem, *g_chip;
static struct oplus_als_cali_data *gdata;
static struct oplus_press_cali_data *pressure;
static struct proc_dir_entry *sensor_proc_dir;
static bool g_fold_dev_supt;
static unsigned g_ldo_enable;
static int alloc_rc, get_rc, register_rc, _driver, live, step, fault, registered;
static unsigned alloc_calls, get_calls, num_nodes, drains;
static size_t region_bytes = sizeof(smem);
static struct proc_dir_entry nodes[11];
static const char *names[] = { "sensor", "pressure_cali", "offset", "als_cali",
    "red_max_lux", "green_max_lux", "blue_max_lux", "white_max_lux", "cali_coe", "row_coe", "als_type" };
static int press_offset_fops, red_max_lux_fops, green_max_lux_fops, blue_max_lux_fops,
           white_max_lux_fops, cali_coe_fops, row_coe_fops, als_type_fops;
static int platform_driver_register(int *driver) {
    assert(driver == &_driver && !registered);
    if (register_rc) return register_rc;
    registered = 1; return 0;
}
static void platform_driver_unregister(int *driver) {
    assert(driver == &_driver && registered && !live && !num_nodes); registered = 0;
}
static int qcom_smem_alloc(unsigned host, unsigned item, size_t bytes) {
    assert(host == UINT_MAX && item == 130 && bytes == sizeof(smem));
    ++alloc_calls;
    return alloc_rc;
}
static void *qcom_smem_get(unsigned host, unsigned item, size_t *bytes) {
    assert(host == UINT_MAX && item == 130);
    ++get_calls;
    *bytes = region_bytes;
    return get_rc ? ERR_PTR(get_rc) : &smem;
}
static void *kzalloc(size_t n, int flags) {
    if (++step == fault) return NULL;
    ++live;
    return calloc(1,n);
}
static void kfree(void *p) {
    if (!p) return;
    if (p == gdata) assert(!num_nodes);
    assert(live > 0);
    --live; free(p);
}
static struct proc_dir_entry *proc_mkdir(const char *name, struct proc_dir_entry *parent) {
    assert(num_nodes < ARRAY_SIZE(nodes) && !strcmp(names[num_nodes],name));
    if (!num_nodes) assert(!parent);
    else if (num_nodes == 1 || num_nodes == 3) assert(parent == &nodes[0]);
    else assert(parent == &nodes[num_nodes == 2 ? 1 : 3]);
    if (++step == fault) return NULL;
    nodes[num_nodes].name = name;
    return &nodes[num_nodes++];
}
static struct proc_dir_entry *proc_create(const char *name, unsigned mode,
                                           struct proc_dir_entry *parent, int *ops) {
    assert(mode == 0666 && ops && parent);
    return proc_mkdir(name,parent);
}
static void proc_remove(struct proc_dir_entry *entry) {
    if (!entry) return;
    assert(entry == &nodes[0] && num_nodes && g_chip == &smem && gdata);
    if (num_nodes > 2) assert(pressure);
    if (num_nodes == ARRAY_SIZE(nodes)) {
        char value[8] = {};
        loff_t pos = 0;
        assert(als_type_read_proc(NULL,value,sizeof(value),&pos) == 1 && !strcmp(value,"0"));
        pos = 0;
        assert(row_coe_read_proc(NULL,value,sizeof(value),&pos) == 4 && !strcmp(value,"1000"));
        ++drains;
    }
    num_nodes = 0;
}
"""

CASES = r"""
static void empty(struct platform_device *pdev) {
    assert(!pdev->data && !gdata && !g_chip && !pressure && !sensor_proc_dir && !live && !num_nodes);
}
static void bind_ok(struct platform_device *pdev) {
    step = fault = 0;
    assert(!oplus_devinfo_probe(pdev));
    assert(step == 13 && live == 2 && num_nodes == ARRAY_SIZE(nodes) && pdev->data == &smem);
    assert(g_chip == pdev->data && gdata->row_coe == 1000 && !g_fold_dev_supt);
    assert(smem.a_vector[6].sensor_id == 6 && smem.a_vector[6].feature[2] == 1);
    assert(!smem.magic_num && !g_ldo_enable && !pressure->offset);
}
static void *bind_thread(void *arg) {
    return (void *)(intptr_t)oplus_devinfo_probe(arg);
}
int main(void) {
    struct platform_device a = {.dev = {&root}}, b = {.dev = {&root}};
    register_rc = -ENODEV;
    assert(oplus_devinfo_init() == -ENODEV && !registered);
    register_rc = 0;
    assert(!oplus_devinfo_init() && registered);

    smem.magic_num = 9876;
    alloc_rc = -EPROBE_DEFER;
    assert(oplus_devinfo_probe(&a) == -EPROBE_DEFER && !get_calls);
    alloc_rc = -ENOSPC;
    assert(oplus_devinfo_probe(&a) == -ENOSPC && !get_calls);
    alloc_rc = -EEXIST;
    get_rc = -EPROBE_DEFER;
    assert(oplus_devinfo_probe(&a) == -EPROBE_DEFER);
    get_rc = -ENOENT;
    assert(oplus_devinfo_probe(&a) == -ENOENT);
    get_rc = 0; --region_bytes;
    assert(oplus_devinfo_probe(&a) == -EINVAL && smem.magic_num == 9876 && !step);
    empty(&a); ++region_bytes;
    alloc_rc = 0;
    bind_ok(&a);
    unsigned before = alloc_calls;
    smem.magic_num = 1234;
    assert(oplus_devinfo_probe(&b) == -EBUSY && alloc_calls == before);
    assert(!b.data && smem.magic_num == 1234 && a.data == &smem);
    oplus_devinfo_remove(&a); empty(&a);

    alloc_rc = -EEXIST;
    for (int i = 1; i <= 13; ++i) {
        g_ldo_enable = 1; /* previous board, no LDO on Hummer */
        step = 0; fault = i;
        int rc = oplus_devinfo_probe(&a);
        assert(rc == (i == 1 || i == 3 ? -ENOMEM : -EFAULT) && step == i);
        empty(&a);
        bind_ok(&a);
        oplus_devinfo_remove(&a); empty(&a);
    }
    for (int i = 0; i < 64; ++i) {
        pthread_t x,y;
        void *rx,*ry;
        assert(!pthread_create(&x,NULL,bind_thread,&a));
        assert(!pthread_create(&y,NULL,bind_thread,&b));
        assert(!pthread_join(x,&rx) && !pthread_join(y,&ry));
        assert((!rx && ry == ERR_PTR(-EBUSY)) || (!ry && rx == ERR_PTR(-EBUSY)));
        oplus_devinfo_remove(rx ? &b : &a);
        empty(&a); empty(&b);
    }
    assert(drains == 78);
    oplus_devinfo_exit();
    assert(!registered);
    puts("sensor provider=5 create=13 rebind=13 contenders=64 drained=78");
}
"""


def sensor_source():
    constants = "\n".join(re.findall(
        r"(?m)^#define (?:ALIGN4|SMEM_SENSOR|REG_NUM|PARAMETER_NUM|FEATURE_NUM|SOURCE_NUM|"
        r"ALGO_PARAMETER_NUM|ALGO_FEATURE_NUM)\b.*", HEADER + "\n" + DRIVER))
    types = [declaration(HEADER, name) for name in (
        "enum sensor_id", "enum sensor_algo_id", "struct sensor_feature", "struct sensor_hw",
        "struct sensor_vector", "struct sensor_algorithm", "struct sensor_info", "struct oplus_als_cali_data")]
    readers = functions(DRIVER, "als_type_read_proc", "row_coe_read_proc")
    model = MODEL.replace("static void proc_remove(", readers + "\nstatic void proc_remove(")
    remove = DRIVER.index("#if (LINUX_VERSION_CODE >= KERNEL_VERSION(6, 12, 0))\nstatic void oplus_devinfo_remove")
    return "\n".join([
        STUBS, constants, *types, declaration(PRESS, "struct oplus_press_cali_data"), model,
        "#define gdata pressure", functions(PRESS, "oplus_press_cali_data_init", "oplus_press_cali_data_clean"),
        "#undef gdata", re.search(r"(?m)^static DEFINE_MUTEX\(oplus_devinfo_lock\);", DRIVER)[0],
        functions(DRIVER, "parse_mag_fusion_sensor_dts", "oplus_sensor_parse_dts", "oplus_als_cali_data_init",
                  "oplus_devinfo_cleanup", "oplus_devinfo_probe"),
        DRIVER[remove:DRIVER.index("static const struct of_device_id", remove)],
        functions(DRIVER, "oplus_devinfo_init", "oplus_devinfo_exit"), CASES])


class SensorDevinfoTests(unittest.TestCase):
    def test_probe_and_remove(self):
        for version in (60600, 70300):
            with self.subTest(version=version):
                self.assertEqual(check(sensor_source(), "-pthread", "-Wno-unused-parameter", "-Wno-sign-compare",
                                       f"-DLINUX_VERSION_CODE={version}"),
                                 "sensor provider=5 create=13 rebind=13 contenders=64 drained=78")
