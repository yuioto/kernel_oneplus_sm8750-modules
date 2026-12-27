# SPDX-License-Identifier: GPL-2.0-only
"""Exercise HBP procfs publication and rollback inside the parent probe."""
import re
import unittest

from test_charging import check
from test_hbp import PROC, TOUCH
from test_hbp_parent import PROBE
from test_lpm import functions

PROC_FS = r"""
#undef CONFIG_REMOVE_OPLUS_FUNCTION
#define TP_NAME_SIZE_MAX 64
#define register_devinfo(name, info) ((void)(name))
struct proc_ops { int id; };
typedef unsigned short umode_t;
struct proc_dir_entry {
    const char *name;
    struct proc_dir_entry *parent;
};
static struct proc_dir_entry nodes[64];
static int count, attempts, inject, expected, removed, optional;
static struct platform_device *active;
static struct proc_dir_entry *create_entry(const char *name, struct proc_dir_entry *parent, int error) {
    assert(count < (int)ARRAY_SIZE(nodes));
    for (int i = 0; i < count; ++i)
        assert(parent != nodes[i].parent || strcmp(nodes[i].name, name));
    if (++attempts == inject) {
        expected = error;
        return NULL;
    }
    nodes[count] = (struct proc_dir_entry){name, parent};
    return &nodes[count++];
}
static struct proc_dir_entry *proc_mkdir(const char *name, struct proc_dir_entry *parent) {
    struct syna_tcm *t = active->drv;
    assert(t && prepared && wake);
    if (parent) {
        assert(proc == 1 && parent == t->prEntry_tp && connected && notifier);
        assert(!strcmp(name, "debug_info"));
    } else {
        assert(!proc && !count && !strcmp(name, "touchpanel"));
        t->tp_data_record_support = t->snr_read_support = optional;
    }
    struct proc_dir_entry *node = create_entry(name, parent, -ENOMEM);
    if (node) ++proc;
    return node;
}
static struct proc_dir_entry *proc_create_data(const char *name, umode_t mode,
        struct proc_dir_entry *parent, const struct proc_ops *ops, struct syna_tcm *t) {
    assert(t == active->drv && proc && parent && mode && ops);
    assert(parent == (proc == 1 ? t->prEntry_tp : t->prEntry_debug_tp));
    return create_entry(name, parent, -ENODEV);
}
static void proc_remove(struct proc_dir_entry *root) {
    assert(stopped && count && root == &nodes[0] && active->drv->prEntry_tp == root);
    ++removed;
    count = proc = 0;
}
"""

PROC_TEST = r"""
static void probe(int fault) {
    stopped = attempts = removed = expected = 0;
    inject = fault;
    int ret = syna_dev_probe(active);
    assert(ret == expected);
    if (fault) {
        assert(expected < 0 && attempts >= fault && !active->drv && !proc && !count);
    } else {
        assert(!ret && cdev && connected && notifier && active->drv->probe_done);
        assert(proc == 2 && count == attempts && count == (optional ? 29 : 26));
        assert(init_probe_status_proc(active->drv) == -EALREADY);
    }
    syna_dev_remove(active);
    syna_dev_shutdown(active);
    if (panel_release) {
        panel_release(&test_panel);
        panel_release = NULL;
    }
    assert(!panel_refs);
    assert(removed == (fault != 1));
    assert(!instances && !active->drv && !wake && !monitor && !core && !prepared);
    assert(!notifier && !cdev && !queues && !proc && !connected && !irqs && !count);
    assert(!tests->report.buf_mutex && !tests->test_resp.buf_mutex && !tests->test_out.buf_mutex);
    free(tests);
    tests = NULL;
}
int main(void) {
    struct syna_hw_interface hw = {1};
    struct device parent = {};
    struct platform_device dev = {.dev = { &parent, &hw }};
    active = &dev;
    int total = 0;
    for (optional = 0; optional < 2; ++optional) {
        fail = optional ? OK : HEALTH;
        probe(0);
        int sites = attempts;
        for (int fault = 1; fault <= sites; ++fault) {
            probe(fault);
            probe(0);
            ++total;
        }
    }
    printf("HBP proc faults=%d rebinds=%d\n", total, total);
    return 0;
}
"""


def proc_source():
    stubs = PROBE.replace("void *chip_test_ops;", "void *chip_test_ops; int raw_cap_restriction;")
    stubs = stubs.replace("struct syna_tcm {", """struct syna_tcm {
    struct proc_dir_entry *prEntry_tp, *prEntry_debug_tp;
    bool tp_data_record_support, snr_read_support;
""")
    for name in ("init_probe_status_proc", "init_touchpanel_proc"):
        stubs = stubs.replace(functions(stubs, name), "")
    stubs = re.sub(r"(?m)^static void remove_touchpanel_proc\(.*$", "", stubs)
    end = PROC.index("} tp_proc_node;") + len("} tp_proc_node;")
    node = PROC[PROC.rindex("typedef struct {", 0, end):end]
    callbacks = functions(PROC, "init_probe_status_proc", "init_debug_info_proc",
                          "init_touchpanel_proc", "remove_touchpanel_proc")
    ops = sorted(set(re.findall(r"&(\w+),\s*tcm,\s*false", callbacks)))
    begin = TOUCH.rindex("#if ", 0, TOUCH.index("static void syna_dev_remove("))
    remove = TOUCH[begin:TOUCH.index("\n}", begin) + 2]
    return "\n".join([stubs, PROC_FS, "static const struct proc_ops " + ", ".join(ops) + ";",
                      node, callbacks, "#define CONFIG_REMOVE_OPLUS_FUNCTION",
                      functions(TOUCH, "syna_put_panel", "syna_register_panel_notifier",
                                "syna_unregister_panel_notifier",
                                "syna_dev_teardown", "syna_dev_probe"), remove,
                      functions(TOUCH, "syna_dev_shutdown"), PROC_TEST])


class HbpProc(unittest.TestCase):
    def test_partial_probe_and_rebind(self):
        self.assertEqual(check(proc_source(), "-pthread", "-Wno-unused-parameter", "-Wno-sign-compare"),
                         "HBP proc faults=55 rebinds=55")
