# SPDX-License-Identifier: GPL-2.0-only
"""Host tests for the shared Hummer sensor and EEPROM GPIO lifetime."""
from pathlib import Path
import re
import unittest

from test_trikey import check, functions

SENSOR = (Path(__file__).resolve().parents[2] /
          "qcom/opensource/camera-kernel/drivers/cam_sensor_module")
HEADER = (SENSOR / "cam_res_mgr/cam_res_mgr_private.h").read_text()
DRIVER = (SENSOR / "cam_res_mgr/cam_res_mgr.c").read_text()
UTIL = (SENSOR / "cam_sensor_utils/cam_sensor_util.c").read_text()

STUBS = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#define CAM_DBG(...) ((void)0)
#define CAM_ERR(...) ((void)0)
#define CAM_INFO(...) ((void)0)
#define ERR_PTR(e) ((void *)(intptr_t)(e))
#define PTR_ERR(p) ((int)(intptr_t)(p))
#define IS_ERR(p) ((intptr_t)(p) < 0)
#define IS_ERR_OR_NULL(p) (!(p) || IS_ERR(p))
#define GPIOF_IN 1
#define GPIOF_OUT_INIT_HIGH 2
#define EPROBE_DEFER 517
enum gpiod_flags { GPIOD_IN, GPIOD_OUT_HIGH, GPIOD_OUT_LOW };
struct list_head { struct list_head *next, *prev; };
static void INIT_LIST_HEAD(struct list_head *h) { h->next=h->prev=h; }
static bool list_empty(struct list_head *h) { return h->next==h; }
static void list_add_tail(struct list_head *n, struct list_head *h) {
    assert(list_empty(n));
    n->prev=h->prev; n->next=h; n->prev->next=n; h->prev=n;
}
static void list_del_init(struct list_head *n) {
    assert(n->prev->next==n && n->next->prev==n);
    n->prev->next=n->next; n->next->prev=n->prev; INIT_LIST_HEAD(n);
}
#define entry(p,t,m) ((void *)((char *)(p)-offsetof(__typeof__(*(t)),m)))
#define list_for_each_entry(t,h,m) \
    for (struct list_head *it=(h)->next; it!=(h) && ((t)=entry(it,t,m),1); it=it->next)
#define list_for_each_entry_safe(t,n,h,m) \
    for (struct list_head *it=(h)->next,*after; it!=(h) && \
         ((t)=entry(it,t,m),after=it->next,(n)=after==(h)?NULL:entry(after,n,m),1); it=after)
static int objects, requests, fault, claimed, proxies, level, raw_err, proxy_err, raw_calls, attempts;
static bool legacy;
static int pinrefs, pin_fault, pin_select_err, pin_uses, dt_pins;
static int lock_depth;
#define mutex_lock(p) do { assert(!lock_depth && !*(p)); lock_depth=*(p)=1; } while(0)
#define mutex_unlock(p) do { assert(lock_depth==1 && *(p)); lock_depth=*(p)=0; } while(0)
static void *allocate(size_t size) {
    assert(lock_depth);
    if (++requests==fault) return NULL;
    void *p=calloc(1,size);
    assert(p); objects++;
    return p;
}
#define CAM_MEM_ZALLOC(n,flags) allocate(n)
#define CAM_MEM_FREE(p) do { assert(lock_depth && (p) && objects>0); objects--; free(p); } while(0)
struct device_node { uint pins[2]; };
struct device { struct device_node *of_node; };
struct gpio_desc { int n; };
struct gpio { uint gpio; unsigned long flags; const char *label; };
struct cam_soc_gpio_data {
    int cam_gpio_common_tbl_size;
    struct gpio *cam_gpio_req_tbl;
    uint8_t cam_gpio_req_tbl_size;
};
struct cam_hw_soc_info { struct device *dev; struct cam_soc_gpio_data *gpio_data; };
static struct device_node node;
static struct device sensor={&node}, eeprom={&node};
static struct gpio pins[2];
static struct cam_soc_gpio_data data={2,pins,2};
static struct cam_hw_soc_info owners[2]={{&sensor,&data},{&eeprom,&data}};
static struct gpio_desc proxy,raw;
static int gpio_request_one(uint pin, unsigned long flags, const char *label) {
    assert(lock_depth);
    attempts++;
    if (!legacy) return -EBUSY;
    int bit=pin==node.pins[0]?1:2;
    if (claimed&bit) return -EBUSY;
    claimed|=bit;
    return 0;
}
static void gpio_free(uint pin) {
    int bit=pin==node.pins[0]?1:2;
    assert(lock_depth && legacy && (claimed&bit));
    claimed&=~bit;
}
static void gpio_set_value_cansleep(uint pin,int value) {
    assert(lock_depth && pin==node.pins[1]); level=value;
}
static int of_count_phandle_with_args(struct device_node *np,const char *p,const char *cells) {
    assert(np==&node && !strcmp(p,"gpios") && !strcmp(cells,"#gpio-cells"));
    return 2;
}
static int of_get_named_gpio(struct device_node *np,const char *p,int i) {
    assert(np==&node && i>=0 && i<2); return np->pins[i];
}
static struct gpio_desc *gpiod_get_index(struct device *dev,const char *id,int i,enum gpiod_flags f) {
    assert(lock_depth && !id);
    if (legacy) return ERR_PTR(-EBUSY);
    if (i==1) return ERR_PTR(-ENOENT);
    assert(i==0 && f==GPIOD_IN);
    if (proxy_err) return ERR_PTR(proxy_err);
    assert(!proxies); proxies++;
    return &proxy;
}
static void gpiod_put(struct gpio_desc *d) {
    assert(lock_depth && d==&proxy && proxies==1); proxies--;
}
static struct gpio_desc *gpio_to_desc(uint pin) { assert(pin==node.pins[1]); return &raw; }
static int gpiod_direction_input(struct gpio_desc *d) {
    assert(d==&raw); raw_calls++; return raw_err;
}
static int gpiod_direction_output(struct gpio_desc *d,int value) {
    if (!raw_err) level=value;
    return gpiod_direction_input(d);
}
#define gpiod_set_value_cansleep(d,v) abort()
struct pinctrl { int unused; };
struct pinctrl_state { int unused; };
struct msm_pinctrl_info {
    struct pinctrl *pinctrl;
    struct pinctrl_state *gpio_state_active,*gpio_state_suspend;
};
struct cam_sensor_power_ctrl_t {
    struct device *dev;
    struct msm_pinctrl_info pinctrl_info;
    int cam_pinctrl_status;
};
#define CAM_SENSOR_PINCTRL_STATE_DEFAULT "cam_active"
#define CAM_SENSOR_PINCTRL_STATE_SLEEP "cam_suspend"
static struct pinctrl pc;
static struct pinctrl_state active,sleep_state;
static struct pinctrl *devm_pinctrl_get(struct device *d) {
    if (pin_fault==1) return ERR_PTR(-ENOENT);
    pinrefs++; return &pc;
}
static void devm_pinctrl_put(struct pinctrl *p) { assert(p==&pc && pinrefs>0); pinrefs--; }
static struct pinctrl_state *pinctrl_lookup_state(struct pinctrl *p,const char *s) {
    assert(p==&pc);
    bool on=strstr(s,"active")!=NULL;
    if (pin_fault==(on?2:3)) return ERR_PTR(-ENOENT);
    return on?&active:&sleep_state;
}
static int pinctrl_select_state(struct pinctrl *p,struct pinctrl_state *s) {
    assert(p==&pc && (s==&active || s==&sleep_state)); pin_uses++;
    return pin_select_err;
}
static int of_property_count_u32_elems(struct device_node *np,const char *s) {
    if (dt_pins && !strcmp(s,"gpios-shared-pinctrl")) return 1;
    return -EINVAL;
}
#define of_property_count_strings(...) 1
#define of_property_read_string_index(np,k,i,out) (*(out)="mclk",0)
#define of_property_read_u32_array(np,k,out,n) (*(out)=node.pins[0],0)
"""


def driver():
    definitions = "\n".join(re.findall(r"^#define MAX_SHARED_\w+SIZE\s+\d+", HEADER, re.M))
    for decl in ("enum pinctrl_status", "struct cam_dev_res", "struct cam_gpio_res",
                 "struct cam_flash_res", "struct cam_pinctrl_res", "struct cam_res_mgr_dt"):
        start = HEADER.index(decl + " {")
        definitions += "\n" + HEADER[start:HEADER.index("\n};", start) + 3]
    definitions += r"""
static struct manager {
    int gpio_res_lock, flash_res_lock;
    struct list_head gpio_res_list,flash_res_list;
    struct cam_res_mgr_dt dt;
    bool shared_gpio_enabled;
    struct pinctrl *pinctrl;
    struct cam_pinctrl_res pctrl_res[MAX_SHARED_PCTRL_GPIO_SIZE];
    enum pinctrl_status pstatus;
} state, *cam_res=&state;
"""
    source = functions(DRIVER, "cam_res_mgr_util_get_idx_from_shared_pctrl_gpio",
                       "cam_res_mgr_shared_pinctrl_select_state", "cam_res_mgr_release_gpio",
                       "cam_res_mgr_free_res",
                       "cam_res_mgr_gpio_is_in_shared_pctrl_gpio", "cam_res_mgr_gpio_is_in_shared_gpio",
                       "cam_res_mgr_add_device",
                       "cam_res_mgr_find_if_gpio_in_list", "cam_res_mgr_gpio_request",
                       "cam_res_mgr_gpio_free", "cam_res_mgr_gpio_free_arry", "cam_res_mgr_gpio_set_value",
                       "cam_res_mgr_shared_pinctrl_init", "cam_res_mgr_parse_dt_shared_gpio",
                       "cam_res_mgr_parse_dt_shared_pinctrl_gpio", "cam_res_mgr_parse_dt")
    source += functions(UTIL, "cam_sensor_util_request_gpio_table", "msm_camera_pinctrl_init")
    power = functions(UTIL, "cam_sensor_core_power_up")
    setup = power[power.index("ret = msm_camera_pinctrl_init("):
                  power.index("\n\tif (ctrl->cam_pinctrl_status) {")]
    source += r"""
static int setup(struct cam_sensor_power_ctrl_t *ctrl,struct cam_hw_soc_info *soc_info) {
    int ret,rc;
""" + setup + "\n    return 0;\n}\n"
    bind = functions(DRIVER, "cam_res_mgr_component_bind")
    enable = bind[bind.index("if (cam_res->dt.num_shared"):bind.index("\n\tmutex_init(")]
    return STUBS + definitions + source + "static void enable(void) {\n" + enable + "\n}\n"


CASES = r"""
static void clean(void) {
    assert(!objects && !proxies && !claimed && !lock_depth && !pinrefs);
    assert(list_empty(&state.gpio_res_list));
}
static void init(int idx) {
    memset(&state,0,sizeof(state));
    INIT_LIST_HEAD(&state.gpio_res_list);
    INIT_LIST_HEAD(&state.flash_res_list);
    clean();
    requests=fault=level=raw_err=proxy_err=raw_calls=attempts=0;
    pin_fault=pin_select_err=pin_uses=dt_pins=0;
    legacy=false;
    node.pins[0]=((uint[]){90,89,92,93})[idx];
    node.pins[1]=((uint[]){805,178,605,7})[idx];
    pins[0]=(struct gpio){node.pins[0],GPIOF_IN,"MCLK"};
    pins[1]=(struct gpio){node.pins[1],0,"RESET"};
}
static int table(int id,int on) {
    int rc=cam_sensor_util_request_gpio_table(&owners[id],on);
    assert(!lock_depth);
    return rc;
}
static void paired(void) {
    int tested=0;
    for (int idx=0;idx<4;idx++) {
        for (unsigned mask=0;mask<256;mask++) {
            if (__builtin_popcount(mask)!=4) continue;
            init(idx);
            assert(!cam_res_mgr_parse_dt(&sensor));
            enable();
            assert(!state.shared_gpio_enabled);
            assert(!state.dt.num_shared_gpio && !state.dt.num_shared_pctrl_gpio);
            int step[2]={0},votes=0,live=0;
            for (int i=0;i<8;i++) {
                int n=(mask>>i)&1;
                switch (step[n]++) {
                case 0: assert(!table(n,1)); live++; break;
                case 1: assert(!cam_res_mgr_gpio_set_value(node.pins[1],1)); votes++; break;
                case 2: assert(!cam_res_mgr_gpio_set_value(node.pins[1],0)); votes--; break;
                case 3: assert(!table(n,0)); live--; break;
                }
                assert(level==(votes>0) && proxies==(live>0));
                assert(objects==(live ? 2+2*live : 0));
            }
            clean(); tested++;
        }
    }
    assert(tested==280);
    printf("%d sensor/EEPROM interleavings, four MCLK and RESET pairs\n",tested);
}
static void failures(void) {
    for (int i=1;i<=6;i++) {
        init(0); fault=i;
        if (i<=4) {
            assert(table(0,1)==-ENOMEM);
        } else {
            assert(!table(0,1));
            assert(!cam_res_mgr_gpio_set_value(node.pins[1],1));
            assert(table(1,1)==-ENOMEM);
            assert(objects==4 && proxies==1 && level);
            assert(!cam_res_mgr_gpio_set_value(node.pins[1],0));
            assert(!table(0,0));
        }
        clean();
        assert(!table(0,1) && !table(0,0));
        clean();
    }
    for (int i=0;i<3;i++) {
        init(0);
        pins[1].flags=i;
        raw_err=-EIO;
        assert(table(0,1)==-EIO && raw_calls==1);
        clean();
        raw_err=0;
        assert(!table(0,1) && !table(0,0));
        clean();
    }
    init(0);
    proxy_err=-EPROBE_DEFER;
    assert(table(0,1)==-EPROBE_DEFER && !raw_calls);
    proxy_err=-ENOENT;
    assert(table(0,1)==-ENOENT && !raw_calls);
    clean();
    cam_res=NULL;
    assert(table(0,1)==-ENODEV && !table(0,0));
    cam_res=&state;
    clean();
    puts("six allocation failures, three direction failures, deferred and absent providers OK");
}
static void mixed(void) {
    init(0); legacy=true;
    state.dt.num_shared_gpio=1;
    state.dt.shared_gpio[0]=node.pins[0];
    enable();
    assert(state.shared_gpio_enabled);
    assert(!table(0,1) && claimed==3);
    assert(table(1,1)==-EBUSY && claimed==3);
    assert(attempts==2);
    assert(!table(1,0) && claimed==3);
    assert(!table(0,0));
    clean();
    init(0); legacy=true;
    assert(!table(0,1) && claimed==3);
    cam_res_mgr_free_res();
    clean();
    init(0);
    assert(!table(0,1) && !table(1,1));
    cam_res_mgr_free_res();
    clean();
    puts("private and shared GPIO ownership, live component teardown OK");
}
static void pinctrl_cases(void) {
    for (int i=1;i<=3;i++) {
        init(1);
        dt_pins=1;
        pin_fault=i;
        assert(cam_res_mgr_parse_dt(&sensor)==-EINVAL);
        /* component_bind releases its devres group on a failure. */
        if (pinrefs) devm_pinctrl_put(state.pinctrl);
        clean();
    }
    init(1);
    dt_pins=1;
    legacy=true;
    assert(!cam_res_mgr_parse_dt(&sensor));
    enable();
    assert(state.shared_gpio_enabled && pinrefs==1);
    pin_select_err=-EIO;
    assert(table(0,1)==-EIO && !objects && !claimed);
    assert(state.pctrl_res[0].pstatus==PINCTRL_STATUS_GOT && pin_uses==1);
    pin_select_err=0;
    assert(!table(0,1) && claimed==3);
    assert(state.pctrl_res[0].pstatus==PINCTRL_STATUS_ACTIVE && pin_uses==2);
    pin_select_err=-EIO;
    assert(!table(0,0) && !objects && !claimed);
    assert(state.pctrl_res[0].pstatus==PINCTRL_STATUS_ACTIVE && pin_uses==3);
    pin_select_err=0;
    assert(!table(0,1) && !table(0,0));
    assert(state.pctrl_res[0].pstatus==PINCTRL_STATUS_SUSPEND && pin_uses==4);
    assert(!table(0,1) && pin_uses==5);
    cam_res_mgr_free_res();
    assert(state.pctrl_res[0].pstatus==PINCTRL_STATUS_SUSPEND && pin_uses==6);
    devm_pinctrl_put(state.pinctrl);
    clean();
    for (int i=0;i<=3;i++) {
        struct cam_sensor_power_ctrl_t ctrl={.dev=&sensor};
        init(2);
        pin_fault=i;
        proxy_err=-EPROBE_DEFER;
        assert(setup(&ctrl,&owners[0])==-EPROBE_DEFER);
        assert(!ctrl.cam_pinctrl_status && IS_ERR_OR_NULL(ctrl.pinctrl_info.pinctrl));
        clean();
        proxy_err=0;
        assert(!setup(&ctrl,&owners[0]));
        assert(ctrl.cam_pinctrl_status==!i && pinrefs==!i);
        if (!i) devm_pinctrl_put(ctrl.pinctrl_info.pinctrl);
        assert(!table(0,0));
        clean();
    }
    puts("shared pinctrl lookup, active and suspend failures, power-up rollback OK");
}
"""


MAIN = r"""
int main(void) {
    paired();
    failures();
    mixed();
    pinctrl_cases();
    return 0;
}
"""


class SensorGpio(unittest.TestCase):
    def test_requests(self):
        check(driver() + CASES + MAIN)


if __name__ == "__main__":
    unittest.main()
