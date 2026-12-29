# SPDX-License-Identifier: GPL-2.0-only
"""Check DWC3 late resume rollback using the controller's real C callbacks."""
import unittest

from test_charging import check
from test_dwc3_power import DWC, MODEL
from test_lpm import functions

MEMBERS = r"""
    bool vbus_active, id_state, use_pwr_event_for_wakeup, disable_host_ssphy_powerdown;
    bool use_pdc_interrupts;
    unsigned phy_flags, inputs;
    int in_lpm, speed;
    struct dwc3 *dwc3;
    struct phy *usb2_phy, *usb3_phy;
    struct usb_phy *hs_phy, *ss_phy;
    struct usb_irq wakeup_irq[3];
"""

PRE = r"""
struct dwc3 { int unused; };
struct usb_irq { int irq; };
struct usb_phy { int id, active; unsigned flags; };
struct phy { struct { int *parent; } dev; };
"""

RUNTIME = r"""
typedef uint32_t u32;
#define MDWC3_SS_PHY_SUSPEND 1
#define MDWC3_ASYNC_IRQ_WAKE_CAPABILITY 2
#define USB_SPEED_SUPER 5
#define PHY_HSFS_MODE 16
#define PHY_LS_MODE 32
#define DEVICE_IN_SS_MODE 64
#define WAIT_FOR_LPM 1
#define PWR_EVNT_IRQ 0
#define HS_PHY_IRQ 1
#define SS_PHY_IRQ 2
#define DWC3_GUSB3PIPECTL(i) 0
#define DWC3_GUCTL5 1
#define DWC3_GUSB2PHYCFG(i) 2
#define DWC3_GUSB3PIPECTL_DISRXDETU3 2
#define DWC3_GUCTL5_ESSINACT_RXDET_TIMER 4
#define DWC3_GUSB2PHYCFG_SUSPHY 8
#define DWC3_VER_IS_WITHIN(...) 0
#define platform_get_drvdata(dev) (dev)
#define atomic_set(p,x) (*(p) = (x))
#define atomic_read(p) (*(p))
#define set_bit(b,p) (*(p) |= 1U << (b))
#define clear_bit(b,p) (*(p) &= ~(1U << (b)))
#define mutex_lock(x) assert(++locked == 1)
#define mutex_unlock(x) assert(--locked == 0)
#define pm_stay_awake(x) (++awake)
#define pm_relax(x) (--awake)
#define disable_irq_nosync(x) assert(--irq == 0)
#define enable_irq(x) assert(++irq == 1)
#define dwc3_msm_set_ss_pwr_events(m,e) (events = (e))
#define dwc3_msm_get_max_speed(m) ((m)->speed)
#define dwc3_set_ssphy_orientation_flag(m) ((void)0)
#define dwc3_msm_typec_switch_set(m,o) ((void)0)
#define dwc3_msm_read_reg(b,a) regs[(a)]
#define dwc3_msm_write_reg(b,a,v) (regs[(a)] = (v))
#define enable_usb_pdc_interrupt(m,e) ((void)0)
#define configure_nonpdc_usb_interrupt(m,u,e) ((void)(u))
#define dev_info(...) ((void)0)
#define dwc3_pwr_event_handler(m) ((void)0)
#define msm_dwc3_perf_vote_enable(m,e) (perf = (e))
#define dwc3_msm_set_clk_sel(m) ((void)0)
#define dbg_event(...) ((void)0)
#define dwc3_msm_power_collapse_por(m) (failure == POR ? -ENODEV : 0)
enum { NONE, GET3, GET2, SS, HS, POR };
static int failure, locked, awake, irq, events, perf, pm[2];
static u32 regs[3];
static int pm_runtime_resume_and_get(int *p) {
    if (failure == (p == pm ? GET3 : GET2)) return -EBUSY;
    assert(!(*p)++);
    return 0;
}
int pm_runtime_put_sync(int *p) {
    assert(--*p == 0);
    return 1;
}
static int usb_phy_set_suspend(struct usb_phy *p, int suspend) {
    if (!p) return 0;
    if (!suspend && failure == p->id) return -EREMOTEIO;
    assert(p->active == suspend);
    p->active = !suspend;
    return 0;
}
"""

CASES = r"""
int main(void) {
    int n = 0, bad = 0, accepted = 0, retried = 0, hummer = 0, false_ok = 0, unbalanced = 0;
    for (int type = 0; type < 4; type++)
    for (int gen = 0; gen < 4; gen++)
    for (int host = 0; host < 3; host++)
    for (int collapse = 0; collapse <= 1; collapse++)
    for (int error = GET3; error <= POR; error++) {
        int superspeed = type != 0;
        int waking = type == 2;
        int activate_ss = superspeed && !waking && (host != 1 || type == 3);
        if ((error == GET3 && !(gen & 1)) || (error == GET2 && !(gen & 2)) ||
            (error == SS && !activate_ss) || (error == POR && !collapse))
            continue;
        struct dwc3 core = {};
        struct phy p3 = { { pm } }, p2 = { { pm + 1 } };
        struct usb_phy hs = { HS, 0, PHY_HSFS_MODE | 1 };
        struct usb_phy ss = { SS, 0, DEVICE_IN_SS_MODE | 1 };
        struct dwc3_msm m = setup(4, collapse, host != 0);
        m.dwc3 = &core;
        m.hs_phy = &hs;
        m.ss_phy = superspeed ? &ss : NULL;
        m.usb3_phy = gen & 1 ? &p3 : NULL;
        m.usb2_phy = gen & 2 ? &p2 : NULL;
        m.speed = superspeed ? USB_SPEED_SUPER : USB_SPEED_HIGH;
        if (host == 2) m.max_rh_port_speed = USB_SPEED_SUPER;
        m.disable_host_ssphy_powerdown = type == 3;
        m.use_pwr_event_for_wakeup = waking;
        m.in_lpm = m.id_state = 1;
        m.phy_flags = PHY_LS_MODE | 1;
        if (!waking) m.lpm_flags |= MDWC3_SS_PHY_SUSPEND;
        int flags = m.lpm_flags;
        irq = events = waking;
        awake = perf = pm[0] = pm[1] = 0;
        regs[0] = 2; regs[1] = 4; regs[2] = 8;
        failure = error;
        int ret = dwc3_msm_resume(&m);
        n++;
        int actual = !superspeed && !gen && host != 2;
        hummer += actual;
        assert(!locked && first == collapse && second == collapse);
        assert(clock_calls == 4 + collapse && votes == collapse);
        if (!ret) { accepted++; false_ok += actual; continue; }
        assert(ret == (error <= GET2 ? -EBUSY : error == POR ? -ENODEV : -EREMOTEIO));
        int old_clock = 0;
        for (int i = 0; i < NCLK; i++)
            old_clock |= clocks[i].refs != (!collapse && i == SLEEP);
        if (old_clock || irq != waking || events != waking || awake || perf || pm[0] || pm[1] ||
            !m.in_lpm || m.lpm_flags != flags || m.bw || m.inputs || rail.refs != !collapse ||
            hs.active || ss.active || hs.flags != (PHY_HSFS_MODE | 1) ||
            ss.flags != (DEVICE_IN_SS_MODE | 1) || m.phy_flags != (PHY_LS_MODE | 1) ||
            (!collapse && (regs[0] != 2 || regs[1] != 4))) {
            bad++;
            unbalanced += actual;
            continue;
        }
        check_clocks(4, collapse, false);
        failure = NONE;
        assert(!dwc3_msm_resume(&m) && !locked && !m.in_lpm && perf && irq == 1);
        assert(!events && awake == 1 && hs.active && hs.flags == 1 && m.phy_flags == 1);
        assert(ss.active == activate_ss && rail.refs == 1 && retain);
        assert(pm[0] == !!(gen & 1) && pm[1] == !!(gen & 2));
        check_clocks(4, collapse, true);
        if (superspeed && !waking) {
            assert(ss.flags == 1 && !(m.lpm_flags & MDWC3_SS_PHY_SUSPEND));
            if (host) assert(!regs[0] && !regs[1]);
        }
        assert(!usb_phy_set_suspend(m.hs_phy, 1));
        if (activate_ss) assert(!usb_phy_set_suspend(m.ss_phy, 1));
        if (gen & 1) pm_runtime_put_sync(pm);
        if (gen & 2) pm_runtime_put_sync(pm + 1);
        m.lpm_flags |= MDWC3_POWER_COLLAPSE;
        assert(!__dwc3_msm_suspend(&m));
        assert(!rail.refs && !retain && !pm[0] && !pm[1]);
        check_clocks(4, 1, false);
        retried++;
    }
    printf("Hummer false success=%d not restored=%d\n", false_ok, unbalanced);
    printf("late resume cases=%d Hummer=%d accepted=%d residual=%d retries=%d\n",
           n, hummer, accepted, bad, retried);
    return 0;
}
"""


def resume_code(source):
    helper_names = ['dwc3_msm_config_gdsc', 'dwc3_clk_enable_disable',
                    '__dwc3_msm_suspend', '__dwc3_msm_resume', 'dwc3_msm_clear_usbphy_flags']
    caller = functions(source, 'dwc3_msm_resume')
    for name in ('dwc3_msm_get_usbphy_flags', 'dwc3_msm_set_usbphy_flags'):
        if name in caller:
            helper_names.append(name)
    marker = 'struct dwc3_msm {'
    shared = MODEL.replace(marker, marker + MEMBERS)
    return '\n'.join([PRE, shared, RUNTIME, functions(source, *helper_names), caller, CASES])


class ControllerResume(unittest.TestCase):
    def test_late_failures(self):
        out = check(resume_code(DWC.read_text()))
        self.assertIn('cases=280 Hummer=6 accepted=0 residual=0 retries=280', out)
