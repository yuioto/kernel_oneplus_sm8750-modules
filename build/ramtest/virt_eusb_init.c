// SPDX-License-Identifier: GPL-2.0-only
/* Exercise real eUSB2 callbacks in a diskless ARM64 QEMU guest. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/reboot.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdnoreturn.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/syscall.h>
#include <sys/utsname.h>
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
	if (access("/sys/firmware/devicetree/base/virt-pmic/test,ram-only", F_OK))
		stop("test device");
	in_guest = true;
	printf("PKR110_VM eusb=%s %s %s 4096\n", u.release, u.machine, buf);
}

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

static void tune(const char *val)
{
	static const char *const fields[] = { "39_32", "71_64", "31_24", "7_0" };
	static const char *const valid[] = { "3", "14", "5", "2" };
	char path[128];

	for (int i = 0; i < 4; ++i) {
		const char *v = val ? val : valid[i];

		snprintf(path, sizeof(path), "/sys/kernel/debug/68000000.hsphy/xcfgi_%s",
			 fields[i]);
		if (put(path, v, strlen(v)))
			stop(path);
	}
}

static void scenario(const char *name)
{
	int ret = put("/sys/module/virt_eusb/parameters/test_case", name, strlen(name));

	if (ret) {
		printf("PKR110_EUSB_FAIL case=%s return=%d\n", name, ret);
		stop("test");
	}
	printf("PKR110_EUSB_OK %s\n", name);
}

int main(void)
{
	static const char *const names[] = {
		"qcom_scm", "repeater", "virt_eusb", "repeater_qti_pmic_eusb2", "phy_msm_m31_eusb2",
		NULL,
	};
	int i;

	setbuf(stdout, NULL);
	guest_check();
	if (mount("debugfs", "/sys/kernel/debug", "debugfs", 0, NULL))
		stop("guest debugfs");
	for (int cycle = 0; cycle < 3; ++cycle) {
		for (i = 0; names[i]; i++)
			change_module(names[i], true);
		scenario("basic");
		scenario("clocks");
		scenario("rates");
		scenario("writes");
		scenario("reads");
		tune(NULL);
		scenario("tuned");
		tune("254");
		scenario("default");
		tune("255");
		scenario("default");
		scenario("reset");
		scenario("enable");
		scenario("load");
		scenario("disable");
		scenario("shared");
		while (i)
			change_module(names[--i], false);
		printf("PKR110_EUSB_CYCLE %d\n", cycle + 1);
	}
	printf("PKR110_EUSB_PASS\n");
	stop(NULL);
}
