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


if __name__ == "__main__":
    unittest.main()
