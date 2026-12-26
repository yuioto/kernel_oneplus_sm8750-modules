# SPDX-License-Identifier: GPL-2.0-only
"""QMI lifecycle and thermal callbacks with in-memory endpoints."""
import unittest

from test_cooling import BASE, exercise
from test_lpm import functions

QMI = BASE.parents[1] / "soc/qcom/qmi_interface.c"

TRANSPORT = r"""
#include <stddef.h>
#define min(x,y) ((x)<(y)?(x):(y))
#define strscpy(d,s) snprintf(d,sizeof(d),"%s",s)
#define AF_QIPCRTR 42
#define QMI_RESULT_SUCCESS_V01 0
#define msecs_to_jiffies(t) (t)
#define dev_warn_ratelimited(...)
#define container_of(p,t,m) ((t *)((char *)(p)-offsetof(t,m)))
#define to_delayed_work(p) container_of(p,struct delayed_work,work)
#define list_for_each_entry(v,h,m) for ((v)=(h)->first;(v);(v)=(v)->m.first)
struct list_head {void *first;};
struct device_node { const char *name; };
struct device {struct device_node *of_node;};
struct work_struct {int dummy;};
struct delayed_work {struct work_struct work; int delay; bool stopped;};
struct mutex {int depth;};
typedef void (*work_func_t)(struct work_struct *);
static struct mutex *acquire(struct mutex *m) {assert(!m->depth++); return m;}
static void release(struct mutex **m) {assert((*m)->depth--==1);}
#define mutex_init(m) ((m)->depth=0)
#define guard(t) struct mutex *locked __attribute__((cleanup(release)))=acquire
#define scoped_guard(t,m) for (struct mutex *l __attribute__((cleanup(release)))=acquire(m), \
                               *once=l;once;once=NULL)
#define lockdep_assert_held(m) assert((m)->depth==1)
static void cleanup(void *p) { free(*(void **)p); }
#define __free(f) __attribute__((cleanup(cleanup)))
#define kzalloc(n,f) calloc(1,n)
#define INIT_DELAYED_WORK(w,fn) ((w)->delay=-1)
#define mod_delayed_work(q,w,t) do {assert(!(w)->stopped);(w)->delay=(t);} while (0)
#define queue_delayed_work(q,w,t) ((w)->delay<0 ? ((w)->delay=(t),1) : 0)
#define disable_delayed_work_sync(w) do {(w)->stopped=true;(w)->delay=-1;} while (0)
struct qmi_handle {int closed;};
struct qmi_service {u32 node,port;};
struct qmi_ops {
    int (*new_server)(struct qmi_handle *,struct qmi_service *);
    void (*del_server)(struct qmi_handle *,struct qmi_service *);
};
struct qmi_msg_handler {int unused;};
struct qmi_elem_info {int unused;};
struct sockaddr_qrtr {int sq_family,sq_node,sq_port;};
struct qmi_txn {void *response;int msg;const void *req;};
struct qmi_response_type_v01 {int result;};
static int waiting, fail, sends, canceled;
static struct qmi_service servers[]={{3,123},{5,456}};
#define qmi_handle_init(h,size,ops,handlers) (0)
static int qmi_txn_init(struct qmi_handle *h,struct qmi_txn *t,
                        const struct qmi_elem_info *ei,void *response) {
    assert(!h->closed && !waiting);
    if (fail==1) return -ENOMEM;
    t->response=response; waiting=1; return 0;
}
static void qmi_txn_cancel(struct qmi_txn *t) {assert(waiting--==1);canceled++;}
static int qmi_send_request(struct qmi_handle *,struct sockaddr_qrtr *,struct qmi_txn *,
                            int,size_t,const struct qmi_elem_info *,const void *);
static int qmi_txn_wait(struct qmi_txn *,unsigned long);
"""


def protocol(name):
    text = (BASE / name).read_text()
    return text.replace("extern struct qmi_elem_info", "struct qmi_elem_info").replace("[];", "[1];")


def client():
    text = (BASE / "thermal_qmi.h").read_text()
    return text[text.index("struct thermal_qmi_client {"):text.rindex("#endif")]


PEER = r"""
static struct thermal_qmi_client *active;
static void reply(struct qmi_txn *t);
static int qmi_send_request(struct qmi_handle *h,struct sockaddr_qrtr *peer,struct qmi_txn *t,
                            int msg,size_t size,const struct qmi_elem_info *ei,const void *req) {
    assert(waiting && active->server && peer->sq_family==AF_QIPCRTR);
    assert(active->server->port==peer->sq_port && active->server->node==peer->sq_node);
    assert(!active->lock.depth);
    t->msg=msg;t->req=req;sends++;
    return fail==2 ? -EPIPE : 0;
}
static int qmi_txn_wait(struct qmi_txn *t,unsigned long timeout) {
    assert(!active->lock.depth && timeout==100 && waiting--==1);
    if (fail==3) return -ETIMEDOUT;
    if (fail==4) ((struct qmi_response_type_v01 *)t->response)->result=1;
    else reply(t);
    if (fail==5) {
        thermal_qmi_del_server(&active->handle,active->server);
        assert(!thermal_qmi_new_server(&active->handle,&servers[1]));
    }
    return 7;
}
"""


class QmiTests(unittest.TestCase):
    def test_socket_lifetime(self):
        code = QMI.read_text()
        exercise(r"""
#include <pthread.h>
#include <stdatomic.h>
#include <sched.h>
#define read_lock_bh(x) assert(!pthread_rwlock_rdlock(x))
#define read_unlock_bh(x) assert(!pthread_rwlock_unlock(x))
#define write_lock_bh(x) assert(!pthread_rwlock_wrlock(x))
#define write_unlock_bh(x) assert(!pthread_rwlock_unlock(x))
#define mutex_lock(x) assert(!(*(x))++)
#define mutex_unlock(x) assert((*(x))--==1)
#define trace_sk_data_ready(sk)
#define kfree(p) free(p)
#define idr_for_each_entry(p,txn,id) if (false)
#define idr_remove(...)
#define idr_destroy(...)
#define complete(...)
#define list_del(...)
#define list_for_each_entry_safe(s,t,h,n) if (false)
#define list_for_each_entry(s,h,n) if (true)
struct sock {pthread_rwlock_t sk_callback_lock; void *sk_user_data;};
struct socket {struct sock *sk; bool closed;};
struct sockaddr_qrtr {int port;};
struct qmi_service {int unused;};
struct qmi_txn {int result;};
struct qmi_handle {
    struct socket *sock;
    int sock_lock,txn_lock;
    struct sockaddr_qrtr sq;
    void *recv_buf;
    struct {void (*net_reset)(struct qmi_handle *);} ops;
    atomic_int *wq;
    int work;
};
static struct sock sk[2];
static struct socket sock[2];
static struct qmi_handle q;
static atomic_int queues, finished, terminal;
static int when, closed, retry, sends;
static void queue_work(atomic_int *wq,int *work) {
    assert(!atomic_load(&terminal));
    atomic_fetch_add(wq,1);
}
static void destroy_workqueue(atomic_int *wq) {
    assert(!q.sock && q.work==1);
    atomic_store(&terminal,1);
}
static void sock_release(struct socket *s) {
    assert(!s->closed);
    read_lock_bh(&s->sk->sk_callback_lock);
    assert(!s->sk->sk_user_data);
    read_unlock_bh(&s->sk->sk_callback_lock);
    s->closed=true;
    closed++;
}
static struct socket *qmi_sock_create(struct qmi_handle *q,struct sockaddr_qrtr *sq) {
    if (retry) return (void *)(intptr_t)-EIO;
    sq->port=2; write_lock_bh(&sk[1].sk_callback_lock);
    sk[1].sk_user_data=q; write_unlock_bh(&sk[1].sk_callback_lock);
    return &sock[1];
}
static void qmi_recv_del_server(struct qmi_handle *q,int n,int p) {
    assert(!q->sock_lock && n==-1 && p==-1);
}
#define qmi_send_new_lookup(q,s) do {assert((q)->sock_lock && (q)->sock); sends++;} while (0)
#define qmi_send_new_server(q,s) do {assert((q)->sock_lock && (q)->sock); sends++;} while (0)
""", functions(code, "qmi_sock_detach", "qmi_data_ready", "qmi_handle_net_reset"), r"""
static void disable_work_sync(int *work) {
    assert(!(*work)++);
    if (when==1) qmi_handle_net_reset(&q);
}
""", functions(code, "qmi_handle_release"), r"""
static void *events(void *unused) {
    do {
        qmi_data_ready(&sk[0]);
        qmi_data_ready(&sk[1]);
        sched_yield();
    } while (!atomic_load(&finished));
    return NULL;
}
int main(void) {
    for (int n=0;n<128;n++) {
        pthread_t reader;
        when=n%3; retry=n%2;
        closed=sends=queues=terminal=finished=0;
        q=(struct qmi_handle){.sock=&sock[0],.wq=&queues};
        for (int i=0;i<2;i++) {
            assert(!pthread_rwlock_init(&sk[i].sk_callback_lock,NULL));
            sk[i].sk_user_data=i ? NULL : &q;
            sock[i]=(struct socket){&sk[i],false};
        }
        assert(!pthread_create(&reader,NULL,events,NULL));
        while (!atomic_load(&queues)) sched_yield();
        if (when==0) qmi_handle_net_reset(&q);
        qmi_handle_release(&q);
        for (int i=0;i<64;i++) {
            qmi_data_ready(&sk[0]);
            qmi_data_ready(&sk[1]);
        }
        atomic_store(&finished,1);
        assert(!pthread_join(reader,NULL));
        assert(terminal && closed==1+(!retry && when!=2) && sends==(closed-1)*2);
        assert(!q.sock_lock && !q.txn_lock);
        for (int i=0;i<2;i++) assert(!pthread_rwlock_destroy(&sk[i].sk_callback_lock));
    }
    return 0;
}
""")


    def test_service_lists(self):
        code = QMI.read_text()
        exercise(r"""
#define mutex_lock(x) assert(!(*(x))++)
#define mutex_unlock(x) assert((*(x))--==1)
#define lockdep_assert_held(x) assert(*(x)==1)
#define QRTR_TYPE_NEW_LOOKUP 3
#define QRTR_TYPE_NEW_SERVER 4
#define QRTR_PORT_CTRL 9
#define cpu_to_le32(v) (v)
struct list_head {int added;};
struct sockaddr_qrtr {int sq_family,sq_node,sq_port;};
struct qrtr_ctrl_pkt {u32 cmd; struct {u32 service,instance,node,port;} server;};
struct msghdr {void *msg_name; size_t msg_namelen;};
struct kvec {struct qrtr_ctrl_pkt *base; size_t len;};
struct qmi_handle {
    int sock_lock;
    void *sock;
    struct sockaddr_qrtr sq;
    struct list_head lookups,services;
};
struct qmi_service {int service,version,instance; struct list_head list_node;};
static struct qmi_handle h;
static struct qmi_service slot;
static int count,fail;
#define kzalloc(size,gfp) (fail ? NULL : &slot)
#define list_add(p,head) do {assert(h.sock_lock==1); (head)->added++;} while (0)
#define pr_err(...)
static int kernel_sendmsg(void *sock,struct msghdr *msg,struct kvec *vec,int n,int len) {
    assert(h.sock_lock && h.sock==sock && n==1 && vec->len==len);
    struct qrtr_ctrl_pkt *pkt=vec->base;
    struct sockaddr_qrtr *to=msg->msg_name;
    assert(to->sq_node==h.sq.sq_node && to->sq_port==QRTR_PORT_CTRL);
    assert(pkt->server.service==17 && pkt->server.instance==(4|(2<<8)));
    if (pkt->cmd==QRTR_TYPE_NEW_SERVER) {
        assert(pkt->server.node==h.sq.sq_node && pkt->server.port==h.sq.sq_port);
        assert(h.services.added);
    } else assert(pkt->cmd==QRTR_TYPE_NEW_LOOKUP && h.lookups.added);
    count++;
    return 0;
}
""", functions(code, "qmi_send_new_lookup", "qmi_add_lookup", "qmi_send_new_server", "qmi_add_server"), r"""
int main(void) {
    h.sq=(struct sockaddr_qrtr){42,1,123};
    assert(!qmi_add_lookup(&h,17,4,2) && !count);
    h.sock=&h;
    assert(!qmi_add_lookup(&h,17,4,2));
    assert(!qmi_add_server(&h,17,4,2));
    fail=1;
    assert(qmi_add_lookup(&h,17,4,2)==-ENOMEM);
    assert(qmi_add_server(&h,17,4,2)==-ENOMEM);
    assert(count==2 && h.lookups.added==2 && h.services.added==1 && !h.sock_lock);
    return 0;
}
""")

    def test_cooling_reconnect(self):
        code = (BASE / "qmi_cooling.c").read_text()
        exercise(TRANSPORT, client(), PEER, protocol("thermal_mitigation_device_service_v01.h"),
                 code[code.index("struct qmi_cooling_device {"):code.index("static const struct thermal_cooling")],
                 r"""
static int registrations,updates,unloaded,requests,limit=12,mode;
static struct thermal_cooling_device cdev;
static void reply(struct qmi_txn *t) {
    if (t->msg==QMI_TMD_SET_MITIGATION_LEVEL_REQ_V01) {
        const struct tmd_set_mitigation_level_req_msg_v01 *req=t->req;
        assert(!strcmp(req->mitigation_dev_id.mitigation_dev_id,"cdsp_sw"));
        assert(req->mitigation_level<=limit);
        requests++;return;
    }
    assert(t->msg==QMI_TMD_GET_MITIGATION_DEVICE_LIST_REQ_V01);
    struct tmd_get_mitigation_device_list_resp_msg_v01 *r=t->response;
    r->mitigation_device_list_valid=mode!=1 && mode!=3;
    r->mitigation_device_list_len=mode==2 ? 33 : 2;
    r->mitigation_device_list_ext01_valid=mode==1 || mode==4;
    r->mitigation_device_list_ext01_len=mode==4 ? 65 : 1;
    struct tmd_mitigation_dev_list_type_v01 device={.max_mitigation_level=limit};
    strcpy(device.mitigation_dev_id.mitigation_dev_id,"CDSP_SW");
    r->mitigation_device_list[1]=device;
    r->mitigation_device_list_ext01[0]=device;
}
#define thermal_of_cooling_device_register(np,id,name,data,ops) attach(data)
static struct thermal_cooling_device *attach(struct qmi_cooling_device *data) {
    assert(!data->tmd->mutex.depth);
    if (!registrations++) return (void *)(intptr_t)-ENOMEM;
    cdev.devdata=data;
    assert(!qmi_set_cur_state(&cdev,0));
    return &cdev;
}
static void thermal_cooling_device_update(struct thermal_cooling_device *c) {
    struct qmi_cooling_device *data=c->devdata;
    assert(!data->tmd->mutex.depth); updates++;
}
static void thermal_cooling_device_unregister(struct thermal_cooling_device *c) {
    assert(active->stopping && active->discover.stopped && !active->server);
    assert(!active->handle.closed && !unloaded++);
}
static void qmi_handle_release(struct qmi_handle *h) {assert(unloaded);h->closed++;}
""", functions(code, "qmi_tmd_register", "qmi_tmd_register_list", "qmi_tmd_discover",
              "qmi_tmd_svc_arrive", "qmi_tmd_release"), r"""
int main(void) {
    struct qmi_tmd_instance tmd={0};
    struct qmi_cooling_device data={.tmd=&tmd,.name="cdsp_sw"};
    tmd.devices.first=&data;
    active=&tmd.client;
    assert(!thermal_qmi_init(active,qmi_tmd_svc_arrive,0,NULL));
    assert(!thermal_qmi_generation(active));
    active->generation=UINT_MAX;
    assert(!thermal_qmi_new_server(&active->handle,&servers[0]));
    assert(thermal_qmi_generation(active)==1);
    active->discover.delay=-1;
    qmi_tmd_svc_arrive(&active->discover.work);
    assert(active->discover.delay==200 && !data.cdev && data.confirmed);
    mode=1; active->discover.delay=-1;
    qmi_tmd_svc_arrive(&active->discover.work);
    assert(registrations==2 && requests==1 && data.cdev==&cdev && !active->retries);
    unsigned long state;
    assert(!qmi_get_max_state(&cdev,&state) && state==12);
    assert(qmi_set_cur_state(&cdev,13)==-EINVAL);
    assert(!qmi_set_cur_state(&cdev,6));
    assert(!qmi_get_cur_state(&cdev,&state) && state==6);
    int errors[]={0,-ENOMEM,-EPIPE,-ETIMEDOUT,-EREMOTEIO,-ENETRESET};
    for (int i=1;i<=4;i++) {
        fail=i;
        assert(qmi_set_cur_state(&cdev,7)==errors[i]);
        assert(!qmi_get_cur_state(&cdev,&state) && state==6 && !data.confirmed);
        fail=0;
        assert(!qmi_set_cur_state(&cdev,7) && requests==3+2*(i-1));
        assert(!qmi_set_cur_state(&cdev,7) && requests==3+2*(i-1));
        assert(!qmi_set_cur_state(&cdev,6));
    }
    assert(canceled==1 && !waiting);
    fail=5;assert(qmi_set_cur_state(&cdev,10)==-ENETRESET && !data.confirmed);
    fail=0;
    thermal_qmi_del_server(&active->handle,&servers[0]);
    assert(thermal_qmi_generation(active)==2);
    int prev=sends;
    assert(!qmi_set_cur_state(&cdev,11) && sends==prev);
    limit=4;assert(!qmi_tmd_discover(&tmd,2));
    assert(updates==1 && data.applied==4 && data.confirmed);
    thermal_qmi_del_server(&active->handle,&servers[1]);prev=sends;
    assert(!qmi_set_cur_state(&cdev,2) && sends==prev);
    assert(!thermal_qmi_new_server(&active->handle,&servers[0]));
    mode=2;assert(qmi_tmd_discover(&tmd,3)==-EPROTO);
    mode=3;assert(qmi_tmd_discover(&tmd,3)==-ENODATA);
    mode=4;assert(qmi_tmd_discover(&tmd,3)==-EPROTO);
    mode=0;assert(!qmi_tmd_discover(&tmd,3) && data.applied==2);
    fail=3;
    for (int i=0;i<5;i++) {
        active->discover.delay=-1;
        qmi_tmd_svc_arrive(&active->discover.work);
        assert(active->discover.delay==(i<3 ? 200<<i : -1));
    }
    qmi_tmd_release(&tmd);
    assert(!thermal_qmi_generation(active) && active->handle.closed==1);
    assert(thermal_qmi_new_server(&active->handle,&servers[1])==-ESHUTDOWN);
    return 0;
}
""")


    def test_sensor_reading(self):
        code = (BASE / "qmi_sensors_v2.c").read_text()
        exercise(TRANSPORT, client(), PEER, protocol("thermal_sensor_service_v02.h"),
                 protocol("qmi_sensors.h"), r"""
#define U16_MAX UINT16_MAX
#define DIV_ROUND_UP(a,b) (((a)+(b)-1)/(b))
#define kzalloc_obj(obj) calloc(1,sizeof(obj))
#define THERMAL_TEMP_INVALID -274000
struct completion {int done;};
#define complete(c) ((c)->done++)
#define reinit_completion(c) ((c)->done=0)
#define wait_for_completion_timeout(c,t) (assert((t)==100 && !active->lock.depth), (c)->done)
struct platform_device {struct device dev;};
struct thermal_zone_device { void *devdata; };
static struct list_head mock_instances;
static int queued,disabled,removed,registrations,measurements,trips,updates;
static struct work_struct *running;
#define current_work() running
#define dev_get_drvdata(d) (&mock_instances)
#define platform_get_drvdata(d) (&mock_instances)
#define cancel_delayed_work_sync(w) ((w)->delay>=0 ? ((w)->delay=-1,1) : 0)
#define queue_work(q,w) do {assert(!disabled);queued++;} while (0)
#define disable_work_sync(w) do {assert(!disabled++ && active->discover.stopped);} while (0)
static void qmi_handle_release(struct qmi_handle *h) {assert(removed==1);h->closed++;}
static struct thermal_zone_device zone;
#define thermal_zone_device_update(tz,reason) update(tz)
static void update(struct thermal_zone_device *);
""", code[code.index("struct qmi_sensor {"):code.index("static const struct qmi_msg_handler")],
                 functions(code, "qmi_ts_request", "qmi_sensor_read", "qmi_sensor_set_trips"), r"""
static int reading=32450,mode,names=97,invalid_list,fail_register;
static int last_low,last_high;
static void update(struct thermal_zone_device *tz) {
    int temp,old=sends;updates++;
    assert(!qmi_sensor_read(tz,&temp) && temp==reading && sends==old);
}
#define devm_thermal_of_zone_register(dev,id,data,ops) attach(id,data)
static struct thermal_zone_device *attach(u32 id,struct qmi_sensor *s) {
    int temp;registrations++;
    assert(!s->request_lock.depth && !active->lock.depth && id==72);
    if (fail_register) return (void *)(intptr_t)-ENOMEM;
    zone.devdata=s;
    assert(!qmi_sensor_read(&zone,&temp) && temp==reading);
    assert(!qmi_sensor_set_trips(&zone,-1000,50000));
    return &zone;
}
static void devm_thermal_of_zone_unregister(struct device *dev,struct thermal_zone_device *tz) {
    int temp;
    assert(disabled==1 && active->stopping && !active->handle.closed);
    assert(!qmi_sensor_read(tz,&temp) && temp==THERMAL_TEMP_INVALID);
    assert(!removed++);
}
static void emit(struct qmi_txn *t,int type,u32 sequence,int valid,int port,bool tag) {
    struct sockaddr_qrtr peer={AF_QIPCRTR,active->server->node,port};
    struct ts_temp_report_ind_msg_v02 report={
        .sensor_id.sensor_id="SDR0_PA",.temp=reading,.temp_valid=valid,
        .report_type=type,.seq_num_valid=tag,.seq_num=sequence
    };
    qmi_ts_indication(&active->handle,&peer,t,&report);
}
static void reply(struct qmi_txn *t) {
    if (t->msg==QMI_TS_GET_TOTAL_NUM_OF_SENSORS_REQ_V02) {
        ((struct ts_get_total_num_of_sensors_resp_msg_v02 *)t->response)->total_num_sensors=names;
    } else if (t->msg==QMI_TS_GET_SENSOR_LIST_REQ_V02) {
        const struct ts_get_sensor_list_req_msg_v02 *req=t->req;
        struct ts_get_sensor_list_resp_msg_v02 *r=t->response;
        r->sensor_list_len=req->list_index==0 ? 96 : 1;
        if (invalid_list==1) r->sensor_list_len++;
        if (invalid_list==2 && req->list_index) r->sensor_list_len=2;
        r->sensor_list_valid=invalid_list!=3;
        if (req->list_index==1)
            strcpy(r->sensor_list[0].sensor_id,"sdr0_pa");
    } else {
        const struct ts_register_notification_temp_req_msg_v02 *req=t->req;
        assert(t->msg==QMI_TS_REGISTER_NOTIFICATION_TEMP_REQ_V02);
        assert(!strcmp(req->sensor_id.sensor_id,"sdr0_pa"));
        if (req->send_current_temp_report) {
            assert(req->seq_num_valid);measurements++;
            if (mode!=1)
                emit(t,QMI_TS_TEMP_REPORT_CURRENT_TEMP_V02,req->seq_num-(mode==2),
                     mode!=3,active->server->port+(mode==4),mode!=5);
        } else {
            assert(!req->seq_num_valid);trips++;
            last_high=req->temp_threshold_high_valid ? req->temp_threshold_high : INT_MAX;
            last_low=req->temp_threshold_low_valid ? req->temp_threshold_low : -INT_MAX;
        }
    }
}
""", functions(code, "qmi_ts_sync_sensor", "qmi_ts_discover", "qmi_ts_svc_arrive",
               "qmi_ts_prepare", "qmi_ts_complete", "qmi_sens_device_remove"), r"""
int main(void) {
    struct platform_device fake={0};
    struct qmi_ts_instance ts={.dev=&fake.dev};
    struct qmi_sensor s={.ts=&ts,.id=QMI_TS_SDR0_PA,.low=-INT_MAX,.high=INT_MAX};
    int temp;
    mock_instances.first=&ts;ts.sensors.first=&s;
    active=&ts.client;
    assert(!thermal_qmi_init(active,qmi_ts_svc_arrive,0,NULL));
    assert(!thermal_qmi_new_server(&active->handle,&servers[0]));
    names=0;assert(qmi_ts_discover(&ts,1)==-ENODATA);
    names=INT_MAX;assert(qmi_ts_discover(&ts,1)==-EPROTO);
    names=97;
    for (invalid_list=1; invalid_list<=3; invalid_list++)
        assert(qmi_ts_discover(&ts,1)==-EPROTO);
    invalid_list=0;
    assert(!registrations && !measurements);
    for (mode=1; mode<=4; mode++) {
        assert(qmi_ts_discover(&ts,1)==-ETIMEDOUT);
        assert(!registrations && s.temp==THERMAL_TEMP_INVALID);
    }
    fail_register=1;
    assert(qmi_ts_discover(&ts,1)==-ENOMEM && !s.tz);
    fail_register=0;mode=0;
    assert(!qmi_ts_discover(&ts,1) && s.tz==&zone && s.armed);
    assert(trips==1 && last_high==50000 && last_low==-1000 && !queued);
    reading=-250;assert(!qmi_sensor_read(&zone,&temp) && temp==-250);
    for (mode=1; mode<=4; mode++)
        assert(!qmi_sensor_read(&zone,&temp) && temp==THERMAL_TEMP_INVALID);
    reading=0;assert(!qmi_sensor_read(&zone,&temp) && temp==0);
    mode=0;reading=56000;
    emit(NULL,QMI_TS_TEMP_REPORT_THRESHOLD_HIGH_V02,0,1,servers[0].port,false);
    assert(queued==1);
    running=&s.notify;qmi_ts_notify(running);running=NULL;
    assert(updates==1 && queued==1);
    fail=4;
    assert(qmi_sensor_set_trips(&zone,45000,INT_MAX)==-EREMOTEIO && !s.armed);
    fail=0;
    assert(!qmi_sensor_set_trips(&zone,45000,INT_MAX) && s.armed && last_low==45000);
    assert(!qmi_sensor_set_trips(&zone,45000,INT_MAX) && trips==2);
    int old=sends;
    assert(!qmi_ts_prepare(ts.dev) && ts.suspended);
    assert(!qmi_sensor_read(&zone,&temp) && temp==56000);
    assert(!qmi_sensor_set_trips(&zone,-INT_MAX,70000) && !s.armed && ts.deferred);
    assert(!thermal_qmi_new_server(&active->handle,&servers[1]));
    qmi_ts_svc_arrive(&active->discover.work);
    assert(!qmi_sensor_read(&zone,&temp) && temp==THERMAL_TEMP_INVALID && sends==old);
    qmi_ts_complete(ts.dev);
    assert(!ts.suspended && !ts.deferred && active->discover.delay==0);
    reading=34120;active->discover.delay=-1;
    qmi_ts_svc_arrive(&active->discover.work);
    assert(s.generation==2 && registrations==2 && s.armed && trips==3 && last_high==70000);
    assert(s.temp==34120 && last_low==-INT_MAX);
    assert(!qmi_ts_prepare(ts.dev));qmi_ts_complete(ts.dev);
    assert(active->discover.delay==-1);
    fail=5;
    assert(!qmi_sensor_read(&zone,&temp) && temp==THERMAL_TEMP_INVALID);
    fail=0;
    thermal_qmi_del_server(&active->handle,active->server);
    assert(!qmi_sensor_read(&zone,&temp) && temp==THERMAL_TEMP_INVALID);
    assert(!qmi_sensor_set_trips(&zone,10,50000) && !s.armed);
    qmi_sens_device_remove(&fake);
    assert(active->handle.closed==1 && !waiting);
    return 0;
}
""")


if __name__ == "__main__":
    unittest.main()
