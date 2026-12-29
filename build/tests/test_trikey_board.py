# SPDX-License-Identifier: GPL-2.0-only
"""Run the Hummer hall, PM and panel callbacks with AK09970 samples in both orientations."""
import unittest

from test_trikey import BUS, CORE, HALL, SLIDER_EVENTS, SLIDER_INPUT, check, functions

# hummer-oplus-tp-24811.dtsi, magnachip@10
cfg = {
    "interf_stable_limit": [700, 700, 700],
    "interf_judege_limit": [4000, 2000],
    "interf_up_tolen": [3700, 3700, 3000, 3000],
    "interf_mid_tolen": [3000, 3000, 3000, 3000],
    "interf_down_tolen": [3000, 3000, 3700, 3700],
    "position_judge_tolen": [4000, 5000],
    "default_position_xtolen": [3000, 3000],
}

code = BUS.replace('bool fpga_trans_support;', 'bool fpga_trans_support, irq_registered, irq_wake; int irq, ws, wait;')
code = code.replace('static int i2c_transfer(', r'''
static int series[12][3], count, cursor, bus_ok = 1;
static void add(int x,int y,int z) {
    assert(count < 12);
    series[count][0]=x; series[count][1]=y; series[count++][2]=z;
}
static void next(void) {
    assert(bus_ok && cursor < count);
    for (int i=0; i<3; ++i) {
        u16 v = series[cursor][2-i];
        frames[0x17][1+2*i] = v>>8;
        frames[0x17][2+2*i] = v;
    }
    frames[0x17][0] = frames[AK09970_REG_ST1_V][0] = 1;
    cursor++;
}
static int i2c_transfer(''').replace('    memcpy(m[1].buf, frames', '    if (*m[0].buf == 0x17) next();\n    memcpy(m[1].buf, frames')
code += r'''
typedef int irqreturn_t;
''' + SLIDER_INPUT + r'''
typedef int64_t s64, ktime_t;
struct device_node { int ignored; };
struct device { struct device_node *of_node; };
struct work_struct { int dummy; };
struct history_data { int dhall_data0,dhall_data1,state,msecs64,interf_type; struct dhall_data_xyz hall_value; };
struct monitor_data { int pm_suspend_count,pm_resume_count,irq_need_dev_resume_all_count; };
struct dhall_operations {
    int (*get_data)(short *);
    int (*get_threeaxis_data)(struct dhall_data_xyz *);
    bool (*update_threeaxis_threshold)(int,short,short,struct dhall_data_xyz *,int);
};
struct extcon_dev_data {
    struct input_dev *input_dev;
    struct dhall_operations *dhall_up_ops,*dhall_down_ops,*threeaxis_dhall_ops;
    int mtx,position,interf,threeaxis_calib_data[9],tolen[3];
    short state,dhall_data0,dhall_data1;
    struct dhall_data_xyz hall_value,pre_hall_value;
    struct monitor_data monitor_data;
    bool bus_ready,is_suspended,health_monitor_support,threeaxis_hall_support,turn_upside_down_support;
    bool deformation_interference_support,new_posupdate_support,exception_upload_support;
    bool updown_to_mid_support,new_threshold_support;
    int default_up_xdata,default_down_xdata,interf_stable_xlimit,interf_stable_ylimit,interf_stable_zlimit;
    int interf_exist_sumlimit,interf_exist_zlimit,deformation_interference[4],deformation_interference_x[6],deformation_interference_y[6];
    int up_mid_tolen[2],up_down_tolen[2],mid_up_tolen[2],mid_down_tolen[2],down_up_tolen[2],down_mid_tolen[2],position_tolen[2];
};
static struct extcon_dev_data hall, *g_the_chip=&hall, *g_hall_dev=&hall;
static struct device_node node;
static struct device dev = {&node};
static int last_position, last_interf, keys, syncs, pending, awake;
static int of_property_read_bool(struct device_node *np,const char *k) {
    return !strcmp(k,"new_posupdate_support") || !strcmp(k,"threeaxis_hall_support")
        || !strcmp(k,"health_monitor_support") || !strcmp(k,"exception_upload_support");
}
static int omit_default;
static int of_property_read_u32_array(struct device_node *np,const char *k,int *out,int n) {
    if (omit_default && !strcmp(k,"default_position_xtolen")) return -EINVAL;
'''
for key, values in cfg.items():
    data = ",".join(map(str, values))
    code += (f' if (!strcmp(k,"{key}")) {{ int a[]={{{data}}}; assert(n=={len(values)}); '
             'memcpy(out,a,sizeof(a)); return 0; }\n')
code += r'''
    return -EINVAL;
}
enum panel_event_notifier_tag { PRIMARY };
struct panel_event_notification { int notif_type; struct { bool early_trigger; } notif_data; };
enum { DRM_PANEL_EVENT_BLANK, DRM_PANEL_EVENT_UNBLANK, DRM_PANEL_EVENT_BLANK_LP, DRM_PANEL_EVENT_FOR_TOUCH };
#define queue_work(q,w) (++pending)
#define IRQ_HANDLED 1
#define IRQ_NONE 0
#define enable_irq_wake(n) 0
#define i2c_get_clientdata(c) (&hall)
#define __pm_stay_awake(w) (++awake)
#define __pm_relax(w) (--awake)
#define wait_event_interruptible_timeout(w,c,t) assert(!(c))
#define wake_up_interruptible(w) ((void)0)
#define ktime_get() 1
#define ktime_to_ms(t) (t)
#define fallthrough __attribute__((fallthrough))
#define threeaxis_update_position_V1(...) abort()
#define check_deformation_interference_position(...) abort()
#define tri_healthinfo_report(...) ((void)0)
#define reupdata_threshold(c) abort()
''' + SLIDER_EVENTS
code += functions(CORE, 'deformation_interference_dts','init_parse_dts','threeaxis_hall_get_data',
                'oplus_hall_get_data','threeaxis_get_data','threeaxis_reboot_get_position',
                'threeaxis_judge_interference','threeaxis_hall_update_threshold','threeaxis_reupdata_threshold',
                'threeaxis_update_position_V2','threeaxis_update_position','check_position','threeaxis_get_position',
                'report_key_value')
code += functions(CORE, 'threeaxis_position_state')
code += functions(CORE, 'threeaxis_judge_calibration_data','threeaxis_hall_irq_handler',
                'trikey_speedup_resume','trikey_panel_notifier_callback')
code += functions(HALL,'ak09970_enable_wake','ak09970_irq_handler','ak09970_i2c_suspend','ak09970_i2c_resume')
code += r'''
static struct dhall_operations ops = {.get_threeaxis_data=ak09970_get_data,.update_threeaxis_threshold=ak09970_update_threshold};
static void reset(void) {
    cursor=count=reads=writes=bad_reads=bad_writes=keys=syncs=0; write_rc=read_rc=-EIO;
}
static void start(int s) {
    memset(&hall,0,sizeof(hall));
    assert(!init_parse_dts(&dev,&hall) && hall.new_posupdate_support && !hall.deformation_interference_support);
    hall.input_dev=&input;
    hall.threeaxis_dhall_ops=&ops; hall.bus_ready=true;
    chip.irq=97; chip.irq_registered=true; chip.irq_wake=true; chip.ws=1;
    int a[9]={6000*s,1000,100,0,7000,100,-6000*s,1000,100};
    memcpy(hall.threeaxis_calib_data,a,sizeof(a));
    notices=0; last_notice=1;
    hall.state=1; hall.position=last_position=UP_STATE;
    hall.pre_hall_value=(struct dhall_data_xyz){6000*s,1000,100,6083,1};
    reset();
}
static void irq(void) {
    int prev=hall.state, before=notices;
    assert(ak09970_irq_handler(97,&client)==IRQ_HANDLED && !awake && !hall.mtx);
    assert(syncs==keys);
    assert(notices==before+(prev!=hall.state) && last_notice==hall.state);
}
static void panel(int type) {
    int prev=hall.state, before=notices;
    struct panel_event_notification ev={type,{true}};
    trikey_panel_notifier_callback(PRIMARY,&ev,NULL);
    if (pending) {
        assert(pending==1); pending=0;
        trikey_speedup_resume(NULL);
        assert(!hall.mtx && syncs==keys);
    }
    assert(notices==before+(prev!=hall.state) && last_notice==hall.state);
}
static void asleep(void) {
    panel(DRM_PANEL_EVENT_BLANK);
    assert(!ak09970_i2c_suspend(&dev) && !hall.bus_ready);
    bus_ok=0;
    irq();
    assert(!reads && !writes && !keys && hall.monitor_data.irq_need_dev_resume_all_count==1);
    bus_ok=1;
    assert(!ak09970_i2c_resume(&dev) && hall.bus_ready);
}
static void show(const char *tag) {
    printf("%-25s frames=%d keys=%d state=%d pos=%s interf=%d writes=%d\n",tag,cursor,keys/2,hall.state,
        hall.position==UP_STATE?"UP":hall.position==MID_STATE?"MID":"DOWN",hall.interf,writes);
}
int main(void) {
    setbuf(stdout,NULL);
    omit_default=1;
    assert(!init_parse_dts(&dev,&hall) && hall.default_up_xdata==3000 && hall.default_down_xdata==3000);
    omit_default=0;
    assert(ak09970_reset_device(&chip)>=0);
    for(int s=-1;s<=1;s+=2) {
        printf("orientation %d\n",s);
        start(s); asleep(); add(-6000*s,1000,100); panel(DRM_PANEL_EVENT_UNBLANK);
        show("changed while asleep");
        assert(hall.position==DOWN_STATE && writes==4 && hall.state==3 && keys==2);
        start(s); asleep(); add(6000*s,1000,100); panel(DRM_PANEL_EVENT_UNBLANK);
        assert(hall.state==1 && !keys && writes==4);
        start(s); asleep(); bad_writes=2; add(-6000*s,1000,100); panel(DRM_PANEL_EVENT_UNBLANK);
        assert(!keys && hall.state==1 && writes==2);
        reset(); panel(DRM_PANEL_EVENT_BLANK); add(-6000*s,1000,100); panel(DRM_PANEL_EVENT_UNBLANK);
        show("retry after write fault");
        assert(hall.position==DOWN_STATE && hall.state==3 && keys==2);
        start(s); memset(hall.threeaxis_calib_data,0,sizeof(hall.threeaxis_calib_data)); asleep();
        add(6000*s,1000*s,100); panel(DRM_PANEL_EVENT_UNBLANK);
        show("unchanged without calib");
        assert(hall.state==1 && keys==0);
        start(s); add(3000*s,4100,100); add(-6000*s,1000,4200); add(6000*s,1000,5200); add(0,7000,5200); irq();
        show("V2 retry enters noise");
        assert(hall.state==1 && keys==0 && writes==0);
        start(s); add(10000*s,5000,4600); add(10000*s,5000,4600); irq();
        assert(hall.state==1 && hall.interf && hall.pre_hall_value.hall_x==10000*s);
        reset(); add(-1000*s,12000,5100); add(-6000*s,1000,100); add(-6000*s,1000,100); irq();
        show("noise clears mid-sample");
        assert(hall.state==3 && keys==2 && hall.interf==0);
        start(s); asleep(); add(0,7000,100); irq(); add(0,7000,100); panel(DRM_PANEL_EVENT_UNBLANK);
        assert(hall.state==2 && keys==2 && writes==8);
        start(s); asleep(); bad_reads=2; panel(DRM_PANEL_EVENT_UNBLANK);
        assert(hall.state==1 && !keys && !writes && reads==2);
        start(s); memset(hall.threeaxis_calib_data,0,sizeof(hall.threeaxis_calib_data)); asleep();
        add(-6000*s,1000*s,100); panel(DRM_PANEL_EVENT_UNBLANK);
        assert(hall.state==3 && keys==2 && writes==4);
        start(s); add(3000*s,4100,100); add(-6000*s,1000,4200); add(-6000*s,1000,4200); irq();
        show("V2 retry stable offset");
        assert(hall.state==3 && keys==2 && writes==4 && hall.interf==1 && cursor==3);
        start(s); add(3000*s,4100,100); add(-6000*s,1000,2300); add(-6000*s,1000,1950); irq();
        show("noise then normal");
        assert(hall.state==1 && keys==0 && writes==0);
        start(s); add(3000*s,4100,2400); add(3000*s,4100,1950); add(-6000*s,1000,2300); irq();
        show("normal then noise");
        assert(hall.state==1 && keys==0 && writes==0);
        start(s); add(3000*s,4100,100); add(-6000*s,1000,4200);
        good_reads=4; bad_reads=2; irq(); good_reads=bad_reads=0;
        show("read fault 5 and 6");
        assert(hall.state==1 && keys==0 && writes==0);
        start(s); panel(DRM_PANEL_EVENT_BLANK_LP); panel(DRM_PANEL_EVENT_BLANK_LP);
        assert(!reads && !writes && !keys);
        add(-6000*s,1000,100); panel(DRM_PANEL_EVENT_UNBLANK); panel(DRM_PANEL_EVENT_UNBLANK);
        show("LP1 to active");
        assert(hall.state==3 && keys==2 && writes==4);
        start(s); panel(DRM_PANEL_EVENT_BLANK_LP); add(6000*s,1000,100); panel(DRM_PANEL_EVENT_UNBLANK);
        assert(hall.state==1 && !keys && writes==4);
        start(s); hall.threeaxis_hall_support=false; panel(DRM_PANEL_EVENT_BLANK_LP); panel(DRM_PANEL_EVENT_UNBLANK);
        assert(!reads && !writes && !keys && !hall.is_suspended);
        int p[7]={1,2,3,1,3,2,1};
        start(s);
        for(int i=0;i<7;++i) {
            int x=(2-p[i])*6000*s, y=p[i]==2?7000:1000;
            reset(); add(x,y,3500); add(x,y,3500); irq();
            assert(hall.interf==1 && hall.state==p[i] && keys==2 && writes==4);
        }
        assert(notices==6 && last_notice==1);
        puts("stable offset: UP MID DOWN UP DOWN MID UP, six changes");
    }
}
'''

class TriKeyBoard(unittest.TestCase):
    def test_suspend_interference_and_lp1(self):
        check(code, "-Wno-unused-variable", "-Wno-unused-function")
