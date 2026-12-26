# SPDX-License-Identifier: GPL-2.0-only
"""Lifecycle checks for the vendor QRTR name service, without sockets."""
import unittest

from test_cooling import BASE, exercise
from test_lpm import functions

SRC = BASE.parents[2] / "net/qrtr"


class QrtrTests(unittest.TestCase):
    def test_nameservice(self):
        code = (SRC / "ns.c").read_text()
        exercise(r"""
#define pr_err(...)
#define NS_LOG_PAGE_CNT 4
#define QRTR_PORT_CTRL 10
#define QRTR_NODE_BCAST 11
#define AF_QIPCRTR 42
#define trace_sk_data_ready(sk)
#define kthread_init_worker(w)
#define kthread_init_work(w,fn)
#define sched_set_fifo_low(t)
#define sock_setsockopt(...) 0
#define __module_get(owner) refs++
#define module_put(owner) refs--
#define write_lock_bh(m) assert(!(*m)++)
#define write_unlock_bh(m) assert((*m)--==1)
#define read_lock_bh write_lock_bh
#define read_unlock_bh write_unlock_bh
#define kfree free
struct sock {int sk_callback_lock; void (*sk_data_ready)(struct sock *);};
struct socket {struct sock *sk;};
struct sockaddr_qrtr {unsigned sq_family,sq_port,sq_node;};
struct xarray {void *items[8];};
struct qrtr_server {int service;};
struct qrtr_node {struct xarray servers;};
struct list_head {void *first;};
struct qrtr_lookup {struct list_head li;};
static struct xarray nodes;
static void *ns_ilc;
static struct {
    struct socket *sock;
    struct sockaddr_qrtr bcast_sq;
    struct list_head lookups;
    void *task;
    void (*saved_data_ready)(struct sock *);
    int local_node;
} qrtr_ns;
#define xa_for_each(x,i,v) for ((i)=0;(i)<8;(i)++) if (((v)=(x)->items[i]))
#define xa_destroy(x) memset(x,0,sizeof(*(x)))
#define INIT_LIST_HEAD(h) ((h)->first=NULL)
#define list_for_each_entry_safe(v,n,h,f) \
    for ((v)=(h)->first;(v) && ((n)=(v)->f.first,1); (v)=(n))
#define list_del(p) (qrtr_ns.lookups.first=(p)->first)
static int fail,refs,worker,pending,syncs;
static void default_ready(struct sock *s) {}
static void *ipc_log_context_create(int pages,const char *name,int flags) {
    return fail==6 ? NULL : malloc(4);
}
static void ipc_log_context_destroy(void *p) {free(p);}
static struct sock sk;
static struct socket socket={&sk};
#define sock_create_kern(a,b,c,d,out) (fail==1 ? -ENOMEM : (refs=2, *out=&socket,0))
static int kernel_getsockname(struct socket *s,void *sq) {
    ((struct sockaddr_qrtr *)sq)->sq_node=1;
    return fail==2 ? -EINVAL : 0;
}
#define kthread_run(fn,a,name) (fail==3 ? (void *)(intptr_t)-EAGAIN : (worker=1,&worker))
#define kthread_queue_work(w,f) do {assert(worker && sk->sk_callback_lock);pending++;} while (0)
#define kthread_cancel_work_sync(w) do {assert(sk->sk_data_ready==default_ready);pending=0;} while (0)
static void synchronize_net(void) {assert(!pending && worker);syncs++;}
static void kthread_stop(void *t) {assert(worker--==1 && t==&worker && syncs);}
static void sock_release(struct socket *s) {
    assert(s==&socket && refs==2 && !worker && sk.sk_data_ready==default_ready);
    refs=0;
}
static int kernel_bind(struct socket *s,void *sq,size_t n) {
    assert(worker && s==&socket);
    if (fail==4) return -EADDRINUSE;
    s->sk->sk_data_ready(s->sk);
    return 0;
}
static int say_hello(struct sockaddr_qrtr *dest) {
    assert(pending==1);
    for (int i=0;i<8;i++) {
        struct qrtr_lookup *l=calloc(1,sizeof(*l));
        l->li.first=qrtr_ns.lookups.first;qrtr_ns.lookups.first=l;
        struct qrtr_node *n=calloc(1,sizeof(*n));nodes.items[i]=n;
        for (int j=0;j<8;j++) n->servers.items[j]=calloc(1,sizeof(struct qrtr_server));
    }
    return fail==5 ? -EIO : 0;
}
""", functions(code, "qrtr_ns_data_ready", "qrtr_ns_stop", "qrtr_ns_free_resources",
               "qrtr_ns_init", "qrtr_ns_remove"), r"""
int main(void) {
    int errors[]={0,-ENOMEM,-EINVAL,-EAGAIN,-EADDRINUSE,-EIO,0};
    sk.sk_data_ready=default_ready;
    for (int i=0;i<256;i++)
        for (fail=0;fail<7;fail++) {
            syncs=0;
            int ret=qrtr_ns_init();
            assert(ret==errors[fail]);
            if (!ret) {
                assert(!refs && worker && pending);
                qrtr_ns_remove();
                qrtr_ns_data_ready(&sk);
            }
            assert(!refs && !worker && !pending && !ns_ilc && !qrtr_ns.lookups.first);
            for (int j=0;j<8;j++) assert(!nodes.items[j]);
            assert(syncs==(!ret || fail==4 || fail==5));
            assert(sk.sk_data_ready==default_ready && !sk.sk_callback_lock);
        }
}
""")

    def test_protocol_registration(self):
        code = (SRC / "af_qrtr.c").read_text().replace("__init ", "").replace("__exit ", "")
        exercise(r"""
#define QRTR_LOG_PAGE_CNT 4
#define for_each_compatible_node_scoped(n,t,c) for (int n=0;n<3;n++)
static int fail,proto,sock,ns,backups,log_count,qrtr_local_nid;
static void *qrtr_local_ilc;
static int of_property_read_u32(int i,const char *prop,u32 *value) {
    assert(!strcmp(prop,"qcom,node-id"));
    if (!i) return -EINVAL;
    *value=8+i;return 0;
}
static void *ipc_log_context_create(int pages,const char *name,int flags) {
    assert(!log_count++ && qrtr_local_nid==9);return malloc(32);
}
static void ipc_log_context_destroy(void *p) {
    assert(!proto && !sock && !ns && !backups && log_count--==1);free(p);
}
#define proto_register(p,k) (fail==1 ? -ENOMEM : proto++)
#define sock_register(p) (fail==2 ? -EINVAL : sock++)
#define proto_unregister(p) do {assert(!sock && proto--==1);} while (0)
#define sock_unregister(f) do {assert(!ns && sock--==1);} while (0)
static int qrtr_ns_init(void) {return fail==3 ? -EAGAIN : ns++;}
static void qrtr_ns_remove(void) {assert(sock && ns--==1);}
static void qrtr_backup_init(void) {assert(!backups++ && ns);}
static void qrtr_backup_deinit(void) {assert(backups--==1);}
""", functions(code, "qrtr_update_node_id", "qrtr_proto_init", "qrtr_proto_fini"), r"""
int main(void) {
    const int errors[]={0,-ENOMEM,-EINVAL,-EAGAIN};
    for (fail=0;fail<4;fail++) {
        qrtr_local_nid=1;
        int ret=qrtr_proto_init();
        assert(ret==errors[fail]);
        if (!ret) qrtr_proto_fini();
        assert(!log_count && !proto && !sock && !ns && !backups);
    }
}
""")


if __name__ == "__main__":
    unittest.main()
