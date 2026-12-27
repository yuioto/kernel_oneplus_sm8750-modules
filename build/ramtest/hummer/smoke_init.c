// SPDX-License-Identifier: GPL-2.0-only
/* PKR110 early boot check. Only the built-in test modules and a USB label. */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/reboot.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/sysmacros.h>
#include <sys/utsname.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#include "smoke_modules.h"
#ifdef SMOKE_STREAM
#include <mbedtls/rsa.h>
#include <mbedtls/sha256.h>
#endif

#define G "/sys/kernel/config/usb_gadget/pkr110"
#define C G "/configs/c.1"
#define S G "/strings/0x409"
#define P "/sys/devices/system/cpu/cpufreq/policy"
#define UDC "a600000.dwc3"
#define UDC_ALT "a600000.usb"
#define DEVICES "/sys/bus/platform/devices/"
#ifdef SMOKE_STREAM
#define DEADLINE 60
#else
#define DEADLINE 35
#endif
#define COUNT(a) (sizeof(a) / sizeof((a)[0]))

static int read_text(const char *path, char *out, size_t size)
{
	int fd = open(path, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
	ssize_t n;

	out[0] = 0;
	if (fd < 0)
		return -1;
	n = read(fd, out, size - 1);
	close(fd);
	if (n <= 0)
		return -1;
	out[n] = 0;
	out[strcspn(out, "\r\n")] = 0;
	return 0;
}

static int set_attr(const char *path, const char *value)
{
	int fd = open(path, O_WRONLY | O_CLOEXEC);
	size_t n = strlen(value);
	ssize_t done;

	if (fd < 0)
		return -1;
	done = write(fd, value, n);
	int err = done < 0 ? errno : EIO;
	close(fd);
	if (done != (ssize_t)n)
		errno = err;
	return done == (ssize_t)n ? 0 : -1;
}

static int kmsg = -1;

static void log_line(const char *msg)
{
	if (kmsg >= 0)
		dprintf(kmsg, "<5>HUMMER-SMOKE %s\n", msg);
	else
		dprintf(STDOUT_FILENO, "HUMMER-SMOKE %s\n", msg);
}

static bool has_storage(void)
{
	DIR *dir = opendir("/sys/class/block");
	struct dirent *entry;

	if (!dir)
		return true;
	while ((entry = readdir(dir))) {
		const char *name = entry->d_name;
		if (!strncmp(name, "sd", 2) || !strncmp(name, "mmcblk", 6) ||
		    !strncmp(name, "nvme", 4) || !strncmp(name, "dm-", 3)) {
			closedir(dir);
			return true;
		}
	}
	closedir(dir);
	return false;
}

static int max_temperature(void)
{
	DIR *dir = opendir("/sys/class/thermal");
	struct dirent *entry;
	char path[384], buf[32];
	int max = -1;

	if (!dir)
		return -1;
	while ((entry = readdir(dir))) {
		if (strncmp(entry->d_name, "thermal_zone", 12))
			continue;
		snprintf(path, sizeof(path), "/sys/class/thermal/%s/temp", entry->d_name);
		if (read_text(path, buf, sizeof(buf)))
			continue;
		long value = strtol(buf, NULL, 10);
		if (value > max && value >= 1000 && value <= 160000)
			max = value;
	}
	closedir(dir);
	return max;
}

static long long now_ms(void);

static unsigned int load_modules(int *first, int *error)
{
	unsigned int ok = 0;
	for (size_t i = 0; i < COUNT(modules); i++) {
		if (!strcmp(modules[i], "/modules/qcom_dynamic_ramoops.ko") &&
		    !access("/sys/bus/platform/devices/ramoops", F_OK)) {
			log_line("ramoops already present");
			ok++;
			continue;
		}
		log_line(modules[i]);
		int fd = open(modules[i], O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
		int err = fd < 0 ? errno : 0;
		long long start = now_ms();

		if (fd >= 0) {
			if (syscall(SYS_finit_module, fd, "", 0))
				err = errno;
			close(fd);
		}
		long long elapsed = now_ms() - start;
		if (elapsed >= 100)
			dprintf(kmsg, "<5>HUMMER-SMOKE slow %s %lld ms\n", modules[i], elapsed);
		if (!err)
			ok++;
		else {
			dprintf(kmsg, "<5>HUMMER-SMOKE failed %s errno=%d\n", modules[i], err);
			if (!*first) {
				*first = i + 1;
				*error = err;
			}
		}
	}
	return ok;
}

static int create_label(const char *label, const char *details)
{
	const char *dirs[] = { G, S, C, C "/strings/0x409", G "/functions/acm.usb0" };
	for (size_t i = 0; i < COUNT(dirs); i++)
		if (mkdir(dirs[i], 0755))
			return -1;
	if (set_attr(G "/idVendor", "0x1d6b") || set_attr(G "/idProduct", "0x0104") ||
	    set_attr(G "/bcdUSB", "0x0200") || set_attr(G "/bDeviceClass", "0xef") ||
	    set_attr(G "/bDeviceSubClass", "0x02") || set_attr(G "/bDeviceProtocol", "0x01") ||
	    set_attr(S "/manufacturer", "Hummer RAM test") || set_attr(S "/product", label) ||
	    set_attr(S "/serialnumber", "H73-" SMOKE_ID) ||
	    set_attr(C "/strings/0x409/configuration", details) ||
	    set_attr(C "/MaxPower", "100"))
		return -1;
	return symlink(G "/functions/acm.usb0", C "/acm.usb0");
}

static const char *const usb_devices[] = {
	"100000.clock-controller", "139004.qcom,gdsc", "adc8000.rsc", "adcb000.crm",
	"af21000.crm", "soc:interconnect@1", "24100000.interconnect",
	"1780000.interconnect", "16f2000.anoc_1_qtb", "15000000.apps-smmu",
	"88e0000.qcom,msm-eud", "88e3000.hsphy", "soc:usb_nop_phy",
	"a8c000.i2c", "a600000.ssusb", UDC, UDC_ALT,
};

static const char *wcd_state(void)
{
	DIR *dir = opendir(DEVICES "a8c000.i2c");
	struct dirent *e;
	const char *state = "WCD missing";

	if (!dir)
		return state;
	while ((e = readdir(dir))) {
		char path[64];
		const char *bus;

		if (strncmp(e->d_name, "i2c-", 4))
			continue;
		bus = e->d_name + 4;
		if (!*bus || strlen(bus) > 10 || bus[strspn(bus, "0123456789")])
			continue;
		snprintf(path, sizeof(path), "i2c-%.10s/%.10s-000e", bus, bus);
		if (faccessat(dirfd(dir), path, F_OK, 0))
			continue;
		state = "WCD unbound";
		snprintf(path, sizeof(path), "i2c-%.10s/%.10s-000e/driver", bus, bus);
		if (!faccessat(dirfd(dir), path, F_OK, 0)) {
			state = "WCD bound";
			break;
		}
	}
	closedir(dir);
	return state;
}

static void log_suppliers(const char *name)
{
	char path[384], state[32];
	struct dirent *e;
	DIR *dir;
	int logged = 0;

	snprintf(path, sizeof(path), DEVICES "%s", name);
	dir = opendir(path);
	if (!dir)
		return;
	while (logged < 8 && (e = readdir(dir))) {
		if (strncmp(e->d_name, "supplier:", 9))
			continue;
		snprintf(path, sizeof(path), DEVICES "%s/%s/status", name, e->d_name);
		if (read_text(path, state, sizeof(state)) || !strcmp(state, "active") ||
		    !strcmp(state, "available"))
			continue;
		dprintf(kmsg, "<5>HUMMER-SMOKE %s %.96s %s\n", name, e->d_name, state);
		logged++;
	}
	closedir(dir);
}

static void log_usb_devices(const char *stage)
{
	char path[160], line[240];
	FILE *deferred;

	dprintf(kmsg, "<5>HUMMER-SMOKE " SMOKE_ID " devices %s\n", stage);
	for (size_t i = 0; i < COUNT(usb_devices); i++) {
		const char *name = usb_devices[i];
		snprintf(path, sizeof(path), DEVICES "%s", name);
		if (access(path, F_OK)) {
			dprintf(kmsg, "<5>HUMMER-SMOKE %s missing\n", name);
			continue;
		}
		snprintf(path, sizeof(path), DEVICES "%s/driver", name);
		if (!access(path, F_OK)) {
			dprintf(kmsg, "<5>HUMMER-SMOKE %s bound\n", name);
			continue;
		}
		snprintf(path, sizeof(path), DEVICES "%s/waiting_for_supplier", name);
		read_text(path, line, sizeof(line));
		dprintf(kmsg, "<5>HUMMER-SMOKE %s unbound waiting=%.1s\n", name, line);
		log_suppliers(name);
	}
	log_line(wcd_state());

	if (mount("debugfs", "/sys/kernel/debug", "debugfs",
		  MS_RDONLY | MS_NOSUID | MS_NODEV | MS_NOEXEC, NULL))
		return;
	deferred = fopen("/sys/kernel/debug/devices_deferred", "re");
	if (deferred) {
		while (fgets(line, sizeof(line), deferred)) {
			size_t n = strcspn(line, " \t\n");
			for (size_t i = 0; i < COUNT(usb_devices); i++) {
				if (n == strlen(usb_devices[i]) && !strncmp(line, usb_devices[i], n)) {
					line[strcspn(line, "\r\n")] = 0;
					dprintf(kmsg, "<5>HUMMER-SMOKE deferred %.170s\n", line);
					break;
				}
			}
		}
		fclose(deferred);
	}
	umount("/sys/kernel/debug");
}

static void select_usb_device(void)
{
	const char *const roles[] = {
		DEVICES "a600000.ssusb/mode",
		"/sys/class/usb_role/a600000.ssusb-role-switch/role",
		"/sys/class/usb_role/" UDC "-role-switch/role",
		"/sys/class/usb_role/" UDC_ALT "-role-switch/role",
	};

	for (size_t i = 0; i < COUNT(roles); i++) {
		if (set_attr(roles[i], i ? "device" : "peripheral")) {
			if (errno != ENOENT)
				dprintf(kmsg, "<5>HUMMER-SMOKE role %zu errno=%d\n", i, errno);
		} else {
			dprintf(kmsg, "<5>HUMMER-SMOKE role %zu ready\n", i);
		}
	}
}

static const char *controller(void)
{
	if (!access("/sys/class/udc/" UDC, F_OK))
		return UDC;
	if (!access("/sys/class/udc/" UDC_ALT, F_OK))
		return UDC_ALT;
	return NULL;
}

static long long now_ms(void)
{
	struct timespec ts;

	if (clock_gettime(CLOCK_MONOTONIC, &ts))
		_exit(9);
	return ts.tv_sec * 1000LL + ts.tv_nsec / 1000000;
}

static const char *wait_controller(void)
{
	const long long start = now_ms();
	long long retry = 0;
	bool logged = false;
	const char *name;

	for (;;) {
		long long elapsed = now_ms() - start;
		if (elapsed >= retry) {
			select_usb_device();
			retry = elapsed + (elapsed < 2200 ? 200 : 2000);
			if (has_storage() || max_temperature() >= 90000)
				return NULL;
		}
		if (!logged && elapsed >= 5500) {
			log_usb_devices("waiting");
			logged = true;
		}
		name = controller();
		if (name)
			return name;

		/* Allow slower controllers up to the end of the core retry window. */
		if (elapsed >= 12000 && access(DEVICES "88e3000.hsphy/driver", F_OK)) {
			log_line("no HS PHY");
			return NULL;
		}
		if (elapsed >= 16000 && access(DEVICES "a600000.ssusb/driver", F_OK)) {
			log_line("no glue");
			return NULL;
		}
		if (elapsed >= 20000 && access(DEVICES UDC "/driver", F_OK) &&
		    access(DEVICES UDC_ALT "/driver", F_OK)) {
			log_line("no core");
			return NULL;
		}
		if (elapsed >= 24000) {
			log_line("no UDC");
			return NULL;
		}
		usleep(100000);
	}
}

#ifdef SMOKE_STREAM
#include "transfer.h"
#endif

static void log_modules(unsigned int ok, int first, int error)
{
	dprintf(kmsg, "<5>HUMMER-SMOKE " SMOKE_ID " modules=%u/%zu first=%d.%d\n",
		ok, COUNT(modules), first, error);
}

static int probe(void)
{
	struct utsname kernel;
	char model[112], gov0[22], gov6[22], driver[24], label[125], details[125];
	int first = 0, error = 0, heat;
	unsigned int ok = 0;
	bool vm;
	const char *udc = NULL;

	if (mount("proc", "/proc", "proc", MS_NOSUID | MS_NODEV | MS_NOEXEC, NULL) ||
	    mount("sysfs", "/sys", "sysfs", MS_NOSUID | MS_NODEV | MS_NOEXEC, NULL) ||
	    mount("configfs", "/sys/kernel/config", "configfs", MS_NOSUID | MS_NODEV | MS_NOEXEC, NULL))
		return 1;
	if (uname(&kernel) || strcmp(kernel.release, SMOKE_RELEASE) ||
	    sysconf(_SC_PAGESIZE) != 4096 || !access("/external-marker", F_OK) ||
	    has_storage())
		return 2;
	read_text("/sys/firmware/devicetree/base/model", model, sizeof(model));
	vm = !strcmp(model, "linux,dummy-virt");
	if (!vm && strcmp(model, "Qualcomm Technologies, Inc. Sun MTP,hummer"))
		return 3;
	if (!vm) {
		log_line("start " SMOKE_ID);
		ok = load_modules(&first, &error);
		log_modules(ok, first, error);
		log_usb_devices("loaded");
		udc = wait_controller();
		log_usb_devices(udc ? "ready" : "timeout");
		/* Keep the build marker in the host's bounded console tail. */
		log_modules(ok, first, error);
		if (!udc)
			return 8;
		log_line(udc);
	} else {
		for (size_t i = 0; i < COUNT(modules); i++)
			if (access(modules[i], R_OK))
				return 4;
	}
	read_text(P "0/scaling_governor", gov0, sizeof(gov0));
	read_text(P "6/scaling_governor", gov6, sizeof(gov6));
	read_text(P "0/scaling_driver", driver, sizeof(driver));
	log_line("read thermal");
	heat = max_temperature();
	bool storage = has_storage();
	snprintf(label, sizeof(label), "H73-%s %.26s cpu%ld 4K ko%u/%zu e%d.%d T%d disk%d",
		 SMOKE_ID, kernel.release, sysconf(_SC_NPROCESSORS_ONLN), ok, COUNT(modules),
		 first, error, heat, storage);
	snprintf(details, sizeof(details), "H73 clk=%s p0=%s p6=%s", driver, gov0, gov6);
	log_line(label);
	log_line(details);
	if (storage || heat >= 90000)
		return 5;
	if (create_label(label, details)) {
		dprintf(kmsg, "<5>HUMMER-SMOKE label errno=%d\n", errno);
		return 6;
	}
	log_line("configfs ready");
	if (vm) {
		char saved[128];
		if (read_text(S "/product", saved, sizeof(saved)) || strcmp(saved, label))
			return 7;
		log_line("VM label verified; no external initramfs or block storage");
		return 0;
	}
#ifdef SMOKE_STREAM
	int serial = usb_open();
	if (serial < 0) {
		log_line("no USB serial");
		return 11;
	}
#endif
	for (int i = 0; i < 40; i++) {
		if (i == 10 || i == 25)
			select_usb_device();
		if (!set_attr(G "/UDC", udc)) {
			char bound[48];

			if (read_text(G "/UDC", bound, sizeof(bound)) || strcmp(udc, bound)) {
				set_attr(G "/UDC", "\n");
				return 10;
			}
			log_line("UDC bound");
			select_usb_device();
#ifdef SMOKE_STREAM
			bool success = ok == COUNT(modules) && !first && receive_batch(serial);
			log_line(success ? "USB batch complete" : "USB batch aborted");
			usleep(300000);
			close(serial);
			set_attr(G "/UDC", "\n");
			return success ? 0 : 12;
#else
			char path[128];
			snprintf(path, sizeof(path), "/sys/class/udc/%s/state", udc);
			for (int tick = 0; tick < 12; tick++) {
				sleep(1);
				char state[48];
				if ((tick == 1 || tick == 4 || tick == 8) &&
				    !read_text(path, state, sizeof(state))) {
					log_line(state);
					if (!strcmp(state, "not attached"))
						select_usb_device();
				}
				if (max_temperature() >= 90000 || has_storage())
					break;
			}
			set_attr(G "/UDC", "\n");
			return 0;
#endif
		}
		if (i == 0)
			dprintf(kmsg, "<5>HUMMER-SMOKE UDC errno=%d\n", errno);
		usleep(100000);
	}
	return 8;
}

int main(void)
{
	if (getpid() != 1)
		return 1;
	umask(022);
	mknod("/dev/null", S_IFCHR | 0600, makedev(1, 3));
	if (mknod("/dev/console", S_IFCHR | 0600, makedev(5, 1)) == 0 || errno == EEXIST) {
		int fd = open("/dev/console", O_WRONLY | O_CLOEXEC | O_NOCTTY);
		if (fd >= 0) {
			dup2(fd, STDOUT_FILENO);
			if (fd != STDOUT_FILENO)
				close(fd);
		}
	}
	if (mknod("/dev/kmsg", S_IFCHR | 0600, makedev(1, 11)) == 0 || errno == EEXIST)
		kmsg = open("/dev/kmsg", O_WRONLY | O_NONBLOCK | O_CLOEXEC);
	log_line("pid1 " SMOKE_ID);
	pid_t pid = fork();
	if (!pid)
		_exit(probe());
	if (pid > 0) {
		bool exited = false;
		const long long deadline = now_ms() + DEADLINE * 1000;
		while (now_ms() < deadline) {
			int status;
			if (waitpid(pid, &status, WNOHANG) == pid) {
				char result[40];
				snprintf(result, sizeof(result), "child=%d", status);
				log_line(result);
				exited = true;
				break;
			}
			usleep(100000);
		}
		if (!exited)
			log_line("deadline");
	}
	log_line("restart");
	for (;;) {
		syscall(SYS_reboot, LINUX_REBOOT_MAGIC1, LINUX_REBOOT_MAGIC2, LINUX_REBOOT_CMD_RESTART, NULL);
		sleep(1);
	}
}
