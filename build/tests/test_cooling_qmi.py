# SPDX-License-Identifier: GPL-2.0-only
"""QMI lifecycle and thermal callbacks with in-memory endpoints."""
import unittest

from test_cooling import BASE, exercise
from test_lpm import functions

QMI = BASE.parents[1] / "soc/qcom/qmi_interface.c"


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


if __name__ == "__main__":
    unittest.main()
