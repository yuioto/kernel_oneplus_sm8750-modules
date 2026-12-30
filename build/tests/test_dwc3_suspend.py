# SPDX-License-Identifier: GPL-2.0-only
"""Run DWC3 suspend and resume with a retryable high-speed PHY refusal."""
import unittest

from test_charging import check
from test_dwc3_power import DWC
from test_dwc3_resume import resume_code
from test_lpm import functions

SUSPEND = r"""
#define USB_STS_REG 3
#define USB_UTMI_SUSPEND_N 1
#define PWR_EVNT_IRQ_STAT_REG 4
#define PWR_EVNT_LPM_IN_L2_MASK 4
#define PWR_EVNT_LPM_OUT_L2_MASK 8
#define DWC3_GUSB2PHYCFG_ENBLSLPM 16
enum phy_mode { PHY_MODE_USB_HOST_SS = 1, PHY_MODE_USB_DEVICE_SS };
#define wmb() ((void)0)
#define phy_set_mode(p,x) ((void)(x))
#define dwc3_msm_set_in_p3_state(m) ((void)0)
#define dwc3_msm_is_superspeed(m) 0
#define dwc3_msm_check_suspend(m) (block ? -EBUSY : 0)
#define pm_request_resume(p) assert(!locked && ++requests == 1)
#define pm_wakeup_event(d,t) pm_relax(d)
#define disable_irq(i) disable_irq_nosync(i)
#define queue_work(w,s) (++work)
#define test_and_clear_bit(b,p) ((*(p) >> (b)) & 1 ? (clear_bit((b),(p)), 1) : 0)
#define msecs_to_jiffies(ms) (ms)
#define time_after(x,y) ((x)++ > (y))
#define dev_err_ratelimited(...) ((void)0)
#define is_m31_eusb2_present(m) is_m31
static unsigned long jiffies;
static int block, timeout_l2, requests, work;
static void dwc3_set_phy_speed_flags(struct dwc3_msm *m) {
    if (!m->dwc3) return;
    dwc3_msm_clear_usbphy_flags(m->hs_phy, PHY_HSFS_MODE | PHY_LS_MODE);
    dwc3_msm_set_usbphy_flags(m->hs_phy, PHY_HSFS_MODE);
    m->phy_flags = (m->phy_flags & ~(PHY_HSFS_MODE | PHY_LS_MODE)) | PHY_HSFS_MODE;
}
#undef dwc3_msm_read_reg
#define dwc3_msm_read_reg(b,a) ((a) == PWR_EVNT_IRQ_STAT_REG ? (timeout_l2 ? 0U : 4U) : regs[a])
"""

CASES = r"""
static int disconnects(void) {
    int count = 0;
    for (int mode = 0; mode < 8; ++mode)
    for (int pdc = 0; pdc < 2; ++pdc)
    for (int gen = 0; gen < 4; ++gen)
    for (int twice = 0; twice < 2; ++twice) {
        bool host = mode == 1 || mode == 2 || mode == 3;
        bool force = mode == 1 || mode == 3 || mode == 4;
        bool disconnected = mode == 0 || mode == 1;
        struct dwc3 core = { .xhci = &core };
        struct phy p3 = { { pm } }, p2 = { { pm + 1 } };
        struct usb_phy hs = { HS, 0, 1 };
        struct dwc3_msm m = setup(4, true, host);
        m.dwc3 = &core;
        m.in_device_mode = mode == 4 || mode == 5;
        m.host_poweroff_in_pm_suspend = mode == 1;
        m.use_pdc_interrupts = pdc;
        m.hs_phy = &hs;
        m.usb3_phy = gen & 1 ? &p3 : NULL;
        m.usb2_phy = gen & 2 ? &p2 : NULL;
        m.speed = USB_SPEED_HIGH;
        m.in_lpm = 1;
        block = timeout_l2 = refuse = irq = events = awake = perf = failure = pm[0] = pm[1] = 0;
        is_m31 = mode != 7;
        assert(!dwc3_msm_resume(&m) && !locked && !m.in_lpm && perf && irq == 1);
        work = requests = calls = 0;
        m.inputs = 1U << WAIT_FOR_LPM;
        regs[2] = 0x8000;
        regs[3] = 1;
        cleanup = disconnected ? 1 + twice : 0;
        refuse = disconnected ? 0 : mode == 6 ? -ENODEV : -EREMOTEIO;
        int ret = dwc3_msm_suspend(&m, force);
        assert(!locked && !cleanup);
        if (!disconnected) {
            assert(ret == -EBUSY && calls == 1 && !work && requests == host);
            assert(!m.in_lpm && pm[0] == !!(gen & 1) && pm[1] == !!(gen & 2));
            assert(awake && perf && irq == 1 && hs.active && rail.refs == 1);
            assert(m.inputs == 1U << WAIT_FOR_LPM && regs[2] == 0x8000);
            refuse = 0;
            assert(!dwc3_msm_suspend(&m, true));
        } else {
            assert(!ret && calls == 2 && !requests);
        }
        assert(m.in_lpm && !pm[0] && !pm[1] && !perf && !awake && !irq && !rail.refs);
        assert(!hs.active && !m.inputs && work == 1 && !locked);
        check_clocks(4, true, false);
        assert(!dwc3_msm_resume(&m) && !locked && !m.in_lpm && perf && irq == 1);
        assert(awake && rail.refs == 1 && hs.active);
        assert(!dwc3_msm_suspend(&m, true) && !rail.refs && !pm[0] && !pm[1]);
        check_clocks(4, true, false);
        count++;
    }
    return count;
}

int main(void) {
    int accepted = 0, lost = 0, refused = 0, retries = 0, guard = 0;
    for (int pdc = 0; pdc < 2; ++pdc)
    for (int role = 0; role < 3; ++role)
    for (int force = 0; force < 2; ++force)
    for (int prev = 0; prev < 4; ++prev)
    for (int mode = 0; mode < 2; ++mode)
    for (int gen = 0; gen < 4; ++gen)
    for (int fail = 0; fail < 3; ++fail) {
        int host = role == 1;
        if (fail == 1 && (!host || !mode)) continue;
        struct dwc3 core = { .xhci = &core };
        struct phy p3 = { { pm } }, p2 = { { pm + 1 } };
        struct usb_phy hs = { HS, 0, 1 };
        struct dwc3_msm m = setup(4, true, host);
        m.dwc3 = &core;
        m.in_device_mode = role == 2;
        m.use_pdc_interrupts = pdc;
        m.hs_phy = &hs;
        m.usb3_phy = gen & 1 ? &p3 : NULL;
        m.usb2_phy = gen & 2 ? &p2 : NULL;
        m.speed = USB_SPEED_HIGH;
        m.in_lpm = 1;
        irq = events = awake = perf = failure = pm[0] = pm[1] = 0;
        assert(!dwc3_msm_resume(&m) && !locked && !m.in_lpm && perf && irq == 1);
        check_clocks(4, 1, true);
        assert(first == 1 && second == 1 && votes == 1 && unvotes == 0);
        hs.flags = PHY_LS_MODE | 1;
        m.phy_flags = 2;
        m.inputs = 1U << WAIT_FOR_LPM;
        u32 old = 0x8000 | ((u32)prev << 3);
        regs[2] = old;
        regs[3] = mode;
        block = !fail;
        timeout_l2 = fail == 1;
        refuse = fail == 2 ? -EREMOTEIO : 0;
        work = requests = 0;
        int ret = dwc3_msm_suspend(&m, force);
        assert(!locked);
        if (fail == 2) refused++; else guard++;
        if (!ret) { accepted++; continue; }
        assert(ret == -EBUSY);
        if (!perf || irq != 1 || awake != 1 || m.in_lpm || work || !hs.active ||
            m.lpm_flags || regs[2] != old || hs.flags != (PHY_LS_MODE | 1) ||
            m.phy_flags != 2 || !rail.refs || !retain || !m.bw ||
            pm[0] != !!(gen & 1) || pm[1] != !!(gen & 2) ||
            requests != (host && fail != 0) || m.inputs != 1U << WAIT_FOR_LPM) {
            lost++;
            continue;
        }
        check_clocks(4, 1, true);
        block = timeout_l2 = refuse = 0;
        assert(!dwc3_msm_suspend(&m, force));
        int collapse = force || !role;
        assert(!locked && !irq && !awake && !perf && !hs.active && m.in_lpm);
        assert(!pm[0] && !pm[1] && work == 1 && !m.inputs && rail.refs == !collapse);
        check_clocks(4, collapse, false);
        assert(!dwc3_msm_suspend(&m, force) && work == 1);
        assert(!dwc3_msm_resume(&m) && !locked && !m.in_lpm && perf && irq == 1);
        assert(awake == 1 && hs.active && hs.flags == 1 && m.phy_flags == 2 && rail.refs == 1);
        check_clocks(4, collapse, true);
        assert(!dwc3_msm_suspend(&m, true) && !rail.refs && !pm[0] && !pm[1]);
        check_clocks(4, 1, false);
        retries++;
    }
    printf("PHY=%d guard=%d accepted=%d lost=%d retries=%d\n",
           refused, guard, accepted, lost, retries);
    printf("disconnects=%d\n", disconnects());
    return 0;
}
"""


def suspend_code(source):
    common = resume_code(source).split("int main(void)")[0]
    common = common.replace('struct dwc3 { int unused;', 'struct dwc3 { void *xhci;')
    common = common.replace('int in_lpm, speed;', 'int in_lpm, speed, in_p3, in_restart, '
                            'lpm_to_suspend_delay, in_device_mode, host_poweroff_in_pm_suspend;')
    common = common.replace('static u32 regs[3];', 'static u32 regs[5];\n'
                            'static int refuse, cleanup, is_m31, calls;')
    common = common.replace('if (!suspend && failure', r"""if (suspend) {
        ++calls;
        if (refuse) return refuse;
        if (cleanup || !p->active) {
            p->active = 0;
            if (!cleanup) return 0;
            --cleanup;
            return -EREMOTEIO;
        }
    }
    if (!suspend && failure""")
    return '\n'.join([common, SUSPEND, functions(source, 'dwc3_msm_prepare_suspend',
                                                 'dwc3_msm_suspend'), CASES])


class ControllerSuspend(unittest.TestCase):
    def test_hs_abort(self):
        out = check(suspend_code(DWC.read_text()))
        self.assertIn('PHY=384 guard=448 accepted=0 lost=0 retries=832', out)
        self.assertIn('disconnects=128', out)
