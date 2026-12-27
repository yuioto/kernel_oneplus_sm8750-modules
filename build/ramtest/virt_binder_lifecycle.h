/* SPDX-License-Identifier: GPL-2.0-only */
/* The private guest endpoint outlives both of its context managers. */
#include <linux/android/binderfs.h>
#include <time.h>

#define VM_BINDER_NAME "hummer-lifecycle"
#define VM_BINDER_PATH "/dev/binderfs/" VM_BINDER_NAME
#define VM_PEER_EXIT 73

static int64_t monotonic_ms(void)
{
	struct timespec now;

	if (clock_gettime(CLOCK_MONOTONIC, &now))
		fail("binder clock");
	return now.tv_sec * 1000 + now.tv_nsec / 1000000;
}

static void wait_binder_input(int fd, int64_t deadline)
{
	struct pollfd input = { .fd = fd, .events = POLLIN };

	for (;;) {
		int64_t left = deadline - monotonic_ms();
		int ret = left > 0 ? poll(&input, 1, (int)left) : 0;

		if (ret < 0 && errno == EINTR)
			continue;
		if (ret > 0 && (input.revents & POLLIN))
			return;
		if (ret >= 0)
			errno = ret ? EPIPE : ETIMEDOUT;
		fail("binder lifecycle poll");
	}
}

/* BR_DEAD_REPLY is a control word without a transaction payload. */
static int dead_reply_status(const unsigned char *buf, size_t bytes)
{
	uint32_t cmd;
	int seen = 0;

	if (!bytes || bytes % sizeof(cmd))
		return -1;
	for (size_t off = 0; off < bytes; off += sizeof(cmd)) {
		memcpy(&cmd, buf + off, sizeof(cmd));
		if (cmd == BR_NOOP || cmd == BR_TRANSACTION_COMPLETE || cmd == BR_SPAWN_LOOPER)
			continue;
		if (cmd != BR_DEAD_REPLY || seen)
			return -1;
		seen = 1;
	}
	return seen;
}

static void expect_dead_reply(int fd)
{
	int64_t deadline = monotonic_ms() + 8000;
	unsigned char buf[256];

	if (fcntl(fd, F_SETFL, O_NONBLOCK))
		fail("binder lifecycle nonblock");
	for (;;) {
		struct binder_write_read wr = {
			.read_buffer = (uintptr_t)buf,
			.read_size = sizeof(buf),
		};
		int result;

		wait_binder_input(fd, deadline);
		if (ioctl(fd, BINDER_WRITE_READ, &wr)) {
			if (errno == EAGAIN || errno == EINTR)
				continue;
			fail("binder lifecycle read");
		}
		result = dead_reply_status(buf, wr.read_consumed);
		if (result < 0) {
			errno = EPROTO;
			fail("expected BR_DEAD_REPLY");
		}
		if (result)
			return;
	}
}

static void binder_peer(bool first)
{
	const uint32_t request = first ? 1 : 3, reply = request + 10, interrupted = 2;
	int ready[2], fd, status;
	char token;
	void *mapping;
	pid_t child;

	if (pipe2(ready, O_CLOEXEC))
		fail("binder lifecycle pipe");
	child = fork();
	if (child < 0)
		fail("binder lifecycle fork");
	if (!child) {
		close(ready[0]);
		fd = binder_open(VM_BINDER_PATH, &mapping);
		if (ioctl(fd, BINDER_SET_CONTEXT_MGR, 0))
			fail("binder lifecycle manager");
		binder_write(fd, BC_ENTER_LOOPER, NULL, 0);
		if (write(ready[1], "R", 1) != 1 || close(ready[1]))
			fail("binder lifecycle ready");
		binder_receive(fd, BR_TRANSACTION, getppid(), &request, sizeof(request));
		binder_send(fd, BC_REPLY, &reply, sizeof(reply));
		if (first) {
			binder_receive(fd, BR_TRANSACTION, getppid(), &interrupted, sizeof(interrupted));
			_exit(VM_PEER_EXIT);
		}
		_exit(0);
	}

	close(ready[1]);
	wait_binder_input(ready[0], monotonic_ms() + 8000);
	if (read(ready[0], &token, 1) != 1 || token != 'R' || close(ready[0]))
		fail("binder lifecycle handshake");
	fd = binder_open(VM_BINDER_PATH, &mapping);
	binder_send(fd, BC_TRANSACTION, &request, sizeof(request));
	binder_receive(fd, BR_REPLY, 0, &reply, sizeof(reply));
	if (first) {
		binder_send(fd, BC_TRANSACTION, &interrupted, sizeof(interrupted));
		expect_dead_reply(fd);
	}
	if (waitpid(child, &status, 0) != child || !WIFEXITED(status) ||
	    WEXITSTATUS(status) != (first ? VM_PEER_EXIT : 0)) {
		errno = EIO;
		fail("binder lifecycle peer exit");
	}
	if (munmap(mapping, BINDER_MAP_SIZE) || close(fd))
		fail("binder lifecycle close");
}

static void check_binder_lifecycle(void)
{
	struct binderfs_device device = { .name = VM_BINDER_NAME };
	int ctl = open("/dev/binderfs/binder-control", O_RDWR | O_CLOEXEC);

	if (ctl < 0 || ioctl(ctl, BINDER_CTL_ADD, &device) || close(ctl))
		fail("binder lifecycle endpoint");
	binder_peer(true);
	binder_peer(false);
	if (unlink(VM_BINDER_PATH))
		fail("binder lifecycle remove");
	puts("PKR110_VM binder lifecycle=reply,BR_DEAD_REPLY,reply peer_exit=73");
}
