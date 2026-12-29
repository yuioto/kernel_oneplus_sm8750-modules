// SPDX-License-Identifier: GPL-2.0-only
/* Exercise real frequency QoS requests in a diskless eight-CPU QEMU guest. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/reboot.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdnoreturn.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/syscall.h>
#include <sys/utsname.h>
#include <time.h>
#include <unistd.h>

static bool in_guest;

static noreturn void stop(const char *error)
{
	if (error)
		printf("PKR110_VM_FAIL %s errno=%d\n", error, errno);
	fflush(NULL);
	if (!in_guest || getpid() != 1)
		_exit(1);
	syscall(SYS_reboot, LINUX_REBOOT_MAGIC1, LINUX_REBOOT_MAGIC2,
		LINUX_REBOOT_CMD_POWER_OFF, NULL);
	_exit(1);
}

static long long timestamp(void)
{
	struct timespec ts;

	if (clock_gettime(CLOCK_MONOTONIC, &ts))
		stop("time");
	return ts.tv_sec * 1000LL + ts.tv_nsec / 1000000;
}

static int read_one(const char *name, char *out, size_t len)
{
	int fd = open(name, O_RDONLY | O_CLOEXEC);
	ssize_t n;

	if (fd < 0)
		return -1;
	n = read(fd, out, len - 1);
	close(fd);
	if (n < 0)
		return -1;
	out[n] = 0;
	return n;
}

static void guest_check(void)
{
	static const char machine[] = "linux,dummy-virt";
	struct utsname u;
	char buf[256];

	if (getpid() != 1 || uname(&u) || strcmp(u.machine, "aarch64") ||
	    sysconf(_SC_PAGESIZE) != 4096)
		stop("guest");
	if (mount("proc", "/proc", "proc", 0, NULL) ||
	    mount("sysfs", "/sys", "sysfs", 0, NULL))
		stop("mount");
	if (read_one("/sys/firmware/devicetree/base/compatible", buf, sizeof(buf)) !=
	    (int)sizeof(machine) || memcmp(buf, machine, sizeof(machine)))
		stop("machine");
	in_guest = true;
	printf("PKR110_VM cpufreq=%s %s %s 4096\n", u.release, u.machine, buf);
}

#define QOS "/sys/kernel/msm_performance/parameters/cpu_"
#define MIN QOS "min_freq"
#define MAX QOS "max_freq"
#define CPU "/sys/devices/system/cpu/"
#define POLICY(n) CPU "cpufreq/policy" #n "/"
#define FLOOR POLICY(0) "scaling_min_freq"
#define CAP POLICY(0) "scaling_max_freq"
#define BIG_FLOOR POLICY(6) "scaling_min_freq"
#define BIG_CAP POLICY(6) "scaling_max_freq"
#define ARRAY_SIZE(x) (sizeof(x) / sizeof((x)[0]))
#define IDLE_CAP(n) #n ":2147483647 "
#define DROP_SMALL "0:4294967295 1:4294967295 2:4294967295 3:4294967295 4:4294967295 5:4294967295"
#define PERF "msm_performance"
#define DRIVER "virt_policy"
#define BASE_MIN "0:384000 1:384000 2:384000 3:384000 4:384000 5:384000 6:614400 7:614400"
#define BASE_MAX "0:1996800 1:1996800 2:1996800 3:1996800 4:1996800 5:1996800 6:2649600 7:2649600"

static void change_module(const char *name, bool load)
{
	int rc;

	if (load) {
		char path[64];
		int fd, err;

		snprintf(path, sizeof(path), "/%s.ko", name);
		fd = open(path, O_RDONLY | O_CLOEXEC);
		if (fd < 0)
			stop(path);
		rc = syscall(SYS_finit_module, fd, "", 0);
		err = errno;
		close(fd);
		errno = err;
	} else {
		rc = syscall(SYS_delete_module, name, O_NONBLOCK);
	}
	if (rc) {
		printf("MODULE %s %s errno=%d\n", load ? "load" : "unload", name, errno);
		stop("module operation");
	}
}

static int put(const char *path, const char *text, size_t len)
{
	int fd = open(path, O_WRONLY | O_CLOEXEC);
	ssize_t n;
	int err;

	if (fd < 0)
		return errno;
	n = write(fd, text, len);
	err = errno;
	close(fd);
	return n == (ssize_t)len ? 0 : (n < 0 ? err : EIO);
}

static void expect(const char *path, const char *text, int expected)
{
	int err = put(path, text, strlen(text));

	if (err != expected) {
		printf("WRITE %s %s got %d wanted %d\n", path, text, err, expected);
		stop("write");
	}
}

static void match(const char *path, const char *value)
{
	long long end = timestamp() + 3000;
	char buf[512];

	do {
		if (read_one(path, buf, sizeof(buf)) < 0)
			stop(path);
		buf[strcspn(buf, "\n")] = 0;
		if (!strcmp(buf, value))
			return;
		usleep(2000);
	} while (timestamp() < end);
	printf("READ %s got '%s' expected '%s'\n", path, buf, value);
	stop("mismatch");
}

static void zero_check(void)
{
	match(MIN, "0:0 1:0 2:0 3:0 4:0 5:0 6:0 7:0 ");
	match(MAX, IDLE_CAP(0) IDLE_CAP(1) IDLE_CAP(2) IDLE_CAP(3)
		   IDLE_CAP(4) IDLE_CAP(5) IDLE_CAP(6) IDLE_CAP(7));
}

static void policy_check(void)
{
	match(POLICY(0) "scaling_driver", DRIVER);
	match(POLICY(0) "related_cpus", "0 1 2 3 4 5");
	match(POLICY(6) "related_cpus", "6 7");
	match(FLOOR, "384000");
	match(CAP, "3532800");
	match(BIG_FLOOR, "1017600");
	match(BIG_CAP, "4320000");
}

static void live_votes(void)
{
	expect(MIN, BASE_MIN, 0);
	expect(MAX, BASE_MAX "\n", 0);
	match(MIN, BASE_MIN " ");
	match(MAX, BASE_MAX " ");
	match(FLOOR, "384000");
	match(CAP, "1996800");
	match(BIG_FLOOR, "1017600");
	match(BIG_CAP, "2649600");
	printf("PASS eight captured CPU votes on two shared policies\n");
}

static void check_bad_input(void)
{
	static const char * const bad[] = {
		" ", "0", "x:1", "0:", ":900", "8:384000", "0:123 32:333",
		"1:44 3:4:5", "4294967296:1", "1:4294967296", "-1:400", "2:-1",
		"0:556800 1:bad", "3:1 6:99 trailing", "1:10 2:5x", "2:98,3:0"
	};
	static const char embedded[] = "0:1\0002:3";

	for (size_t i = 0; i < ARRAY_SIZE(bad); i++) {
		expect(MIN, bad[i], EINVAL);
		expect(MAX, bad[i], EINVAL);
	}
	expect(MIN, "1:500000 3:2147483648", ERANGE);
	if (put(MAX, embedded, sizeof(embedded) - 1) != EINVAL)
		stop("embedded NUL");
	match(MIN, BASE_MIN " ");
	match(MAX, BASE_MAX " ");
	printf("PASS 34 invalid requests rejected with previous votes intact\n");
}

static void compose(void)
{
	expect(FLOOR, "537600", 0);
	expect(BIG_FLOOR, "844800", 0);
	match(FLOOR, "556800");
	match(BIG_FLOOR, "1017600");
	expect(CAP, "1363200", 0);
	match(CAP, "1363200");
	expect(MAX, DROP_SMALL, 0);
	match(CAP, "1363200");
	expect(CAP, "3532800", 0);
	match(CAP, "3532800");
	expect(MIN, " 1:748800\t3:960000 3:1152000\t\n", 0);
	match(FLOOR, "1152000");
	expect(MIN, "3:0", 0);
	match(FLOOR, "748800");
	expect(MIN, "1:0", 0);
	match(FLOOR, "556800");
	expect(MAX, "6:2246400", 0);
	match(BIG_CAP, "2246400");
	expect(MAX, "6:4294967295", 0);
	match(BIG_CAP, "2649600");
	expect(CAP, "1555200", 0);
	expect(MIN, "4:2745600", 0);
	match(CAP, "1555200");
	match(FLOOR, "1555200");
	expect(MIN, "4:0", 0);
	match(FLOOR, "556800");
	printf("PASS independent normal and per-CPU min/max requests, cap dominates conflicts\n");
}

static void *writer(void *arg)
{
	unsigned int cpu = (uintptr_t)arg;
	char buf[48];

	for (unsigned int i = 0; i < 200; i++) {
		snprintf(buf, sizeof(buf), "%u:%u", cpu, 384000 + 100 * i + cpu);
		expect(MIN, buf, 0);
	}
	return NULL;
}

static void parallel_votes(void)
{
	pthread_t t[8];

	for (uintptr_t i = 0; i < 8; i++)
		if (pthread_create(&t[i], NULL, writer, (void *)i))
			stop("pthread_create");
	for (int i = 0; i < 8; i++)
		if (pthread_join(t[i], NULL))
			stop("pthread_join");
	match(MIN, "0:403900 1:403901 2:403902 3:403903 4:403904 5:403905 6:403906 7:403907 ");
	printf("PASS eight concurrent writers, 1600 updates, all final votes retained\n");
}

static atomic_bool done;
static atomic_uint committed, retry;

static void *churn(void *arg)
{
	static const char * const pairs[][2] = {
		{ "7:1401600 1:748800", "7:1017600 1:556800" },
		{ "0:1996800 6:2649600", "0:1785600 6:2438400" },
	};
	const char *path = arg ? MAX : MIN;
	unsigned int i = 0;

	while (!atomic_load(&done)) {
		char line[256];
		const char *request = pairs[arg ? 1 : 0][i++ & 1];
		int result = put(path, request, strlen(request));

		if (result == EAGAIN)
			atomic_fetch_add(&retry, 1);
		else if (result == 0)
			atomic_fetch_add(&committed, 1);
		else
			stop("write while replacing CPUFreq policy");
		if (read_one(path, line, sizeof(line)) <= 0)
			stop("read while replacing CPUFreq policy");
		usleep(200);
	}
	return NULL;
}

static void ran(atomic_uint *counter)
{
	unsigned int start = atomic_load(counter);
	long long end = timestamp() + 4000;

	while (atomic_load(counter) == start) {
		if (timestamp() > end)
			stop("vote progress timeout");
		usleep(500);
	}
}

static void replace_policies(void)
{
	pthread_t t[2];

	for (uintptr_t i = 0; i < 2; i++)
		if (pthread_create(&t[i], NULL, churn, (void *)i))
			stop("starting policy writers");

	for (int i = 0; i < 8; i++) {
		ran(&committed);
		change_module(DRIVER, false);
		ran(&retry);
		zero_check();
		change_module(DRIVER, true);
	}
	ran(&committed);
	atomic_store(&done, true);
	for (int i = 0; i < 2; i++)
		if (pthread_join(t[i], NULL))
			stop("joining policy writers");
	change_module(DRIVER, false);
	zero_check();
	change_module(DRIVER, true);
	policy_check();
	printf("PASS replacing shared policies during live requests, commits=%u retries=%u\n",
	       atomic_load(&committed), atomic_load(&retry));
}

static unsigned int transitions(void)
{
	char text[32];
	unsigned int count;

	if (read_one("/sys/module/" DRIVER "/parameters/transitions", text, sizeof(text)) <= 0 ||
	    sscanf(text, "%u", &count) != 1)
		stop("QoS notification count");
	return count;
}

static void check_sibling_limits(void)
{
	unsigned int before = transitions();

	expect(MIN, "0:960000 1:0", 0);
	expect(MAX, "0:1555200 1:4294967295", 0);
	match(FLOOR, "960000");
	match(CAP, "1555200");
	if (transitions() != before + 2)
		stop("initial policy changes");

	for (int i = 0; i < 32; i++) {
		expect(MIN, "0:0 1:960000", 0);
		expect(MAX, "0:4294967295 1:1555200", 0);
		expect(MIN, "0:960000 1:0", 0);
		expect(MAX, "0:1555200 1:4294967295", 0);
	}
	if (transitions() != before + 2)
		stop("transient change during sibling handoff");
	match(FLOOR, "960000");
	match(CAP, "1555200");
	printf("PASS 128 sibling handoffs without an intermediate QoS change\n");
}

static void cluster_offline(void)
{
	expect(CPU "cpu7/online", "0", 0);
	expect(CPU "cpu6/online", "0", 0);
	match(CPU "online", "0-5");
	expect(MAX, "0:1363200 7:2246400", EAGAIN);
	expect(MIN, "3:748800 6:1401600", EAGAIN);
	match(CAP, "3532800");
	match(FLOOR, "384000");
	zero_check();
	expect(CPU "cpu6/online", "1", 0);
	expect(CPU "cpu7/online", "1", 0);
	match(CPU "online", "0-7");
	policy_check();
	zero_check();
	/* A failed multi-cluster store must not attach a neutral request. */
	for (int i = 5; i >= 0; i--) {
		char path[80];

		snprintf(path, sizeof(path), CPU "cpu%d/online", i);
		expect(path, "0", 0);
	}
	match(CPU "online", "6-7");
	expect(MAX, "0:1363200", EAGAIN);
	expect(MIN, "3:748800", EAGAIN);
	zero_check();
	for (int i = 0; i < 6; i++) {
		char path[80];

		snprintf(path, sizeof(path), CPU "cpu%d/online", i);
		expect(path, "1", 0);
	}
	match(CPU "online", "0-7");
	policy_check();
	zero_check();
	live_votes();
	printf("PASS missing cluster rejected both updates without changing sibling policy\n");
}

/* Existing QoS requests survive hotplug until the policy is destroyed. */
static void retained_cluster(void)
{
	expect(CPU "cpu7/online", "0", 0);
	expect(CPU "cpu6/online", "0", 0);
	match(CPU "online", "0-5");
	expect(MAX, "0:1363200 7:2246400", 0);
	expect(MIN, "3:748800 6:1401600", 0);
	match(CAP, "1363200");
	match(FLOOR, "748800");
	expect(CPU "cpu6/online", "1", 0);
	expect(CPU "cpu7/online", "1", 0);
	match(CPU "online", "0-7");
	match(BIG_FLOOR, "1401600");
	match(BIG_CAP, "2246400");
	printf("PASS existing votes retained across whole-cluster hotplug\n");
}

int main(void)
{
	setvbuf(stdout, NULL, _IONBF, 0);
	guest_check();
	match(CPU "online", "0-7");
	change_module(PERF, true);
	zero_check();
	expect(MIN, "0:384000 6:614400", EAGAIN);
	zero_check();
	change_module(DRIVER, true);
	policy_check();
	cluster_offline();
	retained_cluster();
	replace_policies();
	check_sibling_limits();
	live_votes();
	check_bad_input();
	compose();
	parallel_votes();
	change_module(PERF, false);
	match(CAP, "1555200");
	match(FLOOR, "556800");
	expect(CAP, "3532800", 0);
	expect(FLOOR, "384000", 0);
	policy_check();
	change_module(PERF, true);
	zero_check();
	expect(CPU "cpu7/online", "0", 0);
	expect(MAX, "7:2438400", 0);
	match(BIG_CAP, "2438400");
	expect(CPU "cpu7/online", "1", 0);
	match(BIG_CAP, "2438400");
	printf("PASS reloaded consumer and offline sibling on shared policy\n");
	live_votes();
	for (int i = 0; i < 3; i++) {
		change_module(DRIVER, false);
		zero_check();
		expect(MAX, "0:1996800", EAGAIN);
		change_module(DRIVER, true);
		policy_check();
		live_votes();
	}
	change_module(PERF, false);
	policy_check();
	change_module(DRIVER, false);
	printf("PASS three policy teardown/reload cycles and full vote removal\n");
	printf("PKR110_CPUFREQ_PASS\n");
	stop(NULL);
}
