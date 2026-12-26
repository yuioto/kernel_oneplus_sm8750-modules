// SPDX-License-Identifier: GPL-2.0-only
/* Exercise the Sun cooling drivers on a disposable four-CPU QEMU guest. */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/reboot.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/utsname.h>
#include <unistd.h>

#define THERMAL "/sys/class/thermal/"
#define CPU1 "/sys/devices/system/cpu/cpu1/online"
#define CPU2 "/sys/devices/system/cpu/cpu2/online"

static void __attribute__((noreturn)) poweroff(void)
{
	fflush(NULL);
	syscall(SYS_reboot, LINUX_REBOOT_MAGIC1, LINUX_REBOOT_MAGIC2,
		LINUX_REBOOT_CMD_POWER_OFF, NULL);
	_exit(1);
}

static void __attribute__((noreturn)) fail(const char *what)
{
	fprintf(stderr, "PKR110_VM_FAIL %s (%s)\n", what, strerror(errno));
	poweroff();
}

static void load_args(const char *path, const char *args)
{
	int fd = open(path, O_RDONLY | O_CLOEXEC);

	if (fd < 0 || syscall(SYS_finit_module, fd, args, 0))
		fail(path);
	close(fd);
}

static void load(const char *path)
{
	load_args(path, "");
}

static void unload(const char *name)
{
	if (syscall(SYS_delete_module, name, O_NONBLOCK))
		fail(name);
}

static void read_word(const char *path, char *word)
{
	FILE *fp = fopen(path, "r");

	if (!fp || fscanf(fp, "%79s", word) != 1)
		fail(path);
	fclose(fp);
}

static void expect(const char *path, const char *expected, bool wait)
{
	char word[80];

	for (int n = 0; n < (wait ? 200 : 1); n++) {
		read_word(path, word);
		if (!strcmp(word, expected))
			return;
		if (wait)
			usleep(20000);
	}
	fprintf(stderr, "expected %s, got %s\n", expected, word);
	errno = EINVAL;
	fail(path);
}

static void change(const char *path, const char *value, int error)
{
	int fd = open(path, O_WRONLY | O_CLOEXEC);
	ssize_t len = strlen(value), ret;

	if (fd < 0)
		fail(path);
	ret = write(fd, value, len);
	if (error ? (ret != -1 || errno != error) : (ret != len))
		fail(path);
	close(fd);
}

static void find_cdev(const char *type, const char *max, char *state)
{
	DIR *dir = opendir(THERMAL);
	struct dirent *entry;
	bool found = false;

	if (!dir)
		fail(THERMAL);
	while ((entry = readdir(dir))) {
		char word[80], path[320];

		if (strncmp(entry->d_name, "cooling_device", 14))
			continue;
		snprintf(path, sizeof(path), THERMAL "%s/type", entry->d_name);
		read_word(path, word);
		if (strcmp(word, type))
			continue;
		if (found || !max)
			fail(type);
		snprintf(path, sizeof(path), THERMAL "%s/max_state", entry->d_name);
		expect(path, max, false);
		snprintf(state, 320, THERMAL "%s/cur_state", entry->d_name);
		expect(state, "0", false);
		found = true;
	}
	closedir(dir);
	if (max && !found)
		fail(type);
}

static void check_display(void)
{
	char state[320], level[8];

	load("/qti_userspace_cdev.ko");
	find_cdev("display-fps", "16", state);
	for (int n = 0; n <= 16; n++) {
		snprintf(level, sizeof(level), "%d", n);
		change(state, level, 0);
		expect(state, level, false);
	}
	change(state, "17", EINVAL);
	expect(state, "16", false);
	unload("qti_userspace_cdev");
	find_cdev("display-fps", NULL, NULL);
	puts("PKR110_VM display=17");
}

static void check_hotplug(void)
{
	char one[320], two[320];

	load("/cpu_hotplug.ko");
	find_cdev("cpu-hotplug1", "1", one);
	find_cdev("cpu-hotplug2", "1", two);
	expect(CPU1, "1", false);
	change(CPU2, "0", 0);
	change(two, "1", 0);
	change(one, "1", 0);
	expect(CPU1, "0", true);
	change(CPU1, "1", EBUSY);
	change(two, "0", 0);
	change(one, "0", 0);
	expect(CPU1, "1", true);
	expect(CPU2, "0", false);
	change(CPU2, "1", 0);

	for (int n = 0; n < 16; n++)
		change(one, n & 1 ? "0" : "1", 0);
	change(one, "1", 0);
	expect(CPU1, "0", true);
	change(two, "1", 0);
	unload("cpu_hotplug");
	expect(CPU1, "1", true);
	expect(CPU2, "1", true);
	find_cdev("cpu-hotplug1", NULL, NULL);
	puts("PKR110_VM hotplug=owned");
}

static void injector_status(int cpu, char *status)
{
	DIR *dir = opendir("/proc");
	struct dirent *entry;
	char target[40];

	if (!dir)
		fail("/proc");
	snprintf(target, sizeof(target), "idle_inject/%d", cpu);
	while ((entry = readdir(dir))) {
		char name[80], path[320];
		FILE *fp;

		if (entry->d_name[0] < '0' || entry->d_name[0] > '9')
			continue;
		snprintf(path, sizeof(path), "/proc/%s/comm", entry->d_name);
		fp = fopen(path, "r");
		if (!fp)
			continue;
		bool found = fscanf(fp, "%79s", name) == 1 && !strcmp(name, target);

		fclose(fp);
		if (found) {
			snprintf(status, 320, "/proc/%s/status", entry->d_name);
			closedir(dir);
			return;
		}
	}
	closedir(dir);
	fail(target);
}

static unsigned long switches(const char *path)
{
	unsigned long count;
	char buf[256];
	FILE *fp = fopen(path, "r");

	if (!fp)
		fail(path);
	while (fgets(buf, sizeof(buf), fp)) {
		if (sscanf(buf, "voluntary_ctxt_switches: %lu", &count) == 1) {
			fclose(fp);
			return count;
		}
	}
	fail(path);
}

static void check_injection(const char *first, const char *second, int mask)
{
	/* Count real injector wakeups after the previous work has settled. */
	usleep(30000);
	unsigned long a = switches(first), b = switches(second);

	for (int i = 0; i < 20; i++) {
		usleep(20000);
		int observed = (switches(first) > a) | ((switches(second) > b) << 1);

		if (observed & ~mask)
			fail("unexpected injector wakeups");
		if (observed == mask && i >= 2)
			return;
	}
	fail("missing injector wakeups");
}

static void check_pause(void)
{
	char first[320], second[320], one[320], pair[320];

	injector_status(1, first);
	injector_status(2, second);
	load("/thermal_pause.ko");
	find_cdev("thermal-pause-2", "1", one);
	find_cdev("thermal-pause-6", "1", pair);
	check_injection(first, second, 0);
	change(one, "1", 0);
	expect(one, "1", true);
	check_injection(first, second, 1);
	change(pair, "1", 0);
	expect(pair, "1", true);
	change(one, "0", 0);
	expect(one, "0", true);
	check_injection(first, second, 3);
	change(CPU2, "0", 0);
	change(CPU2, "1", 0);
	check_injection(first, second, 3);
	change(one, "1", 0);
	change(pair, "0", 0);
	expect(pair, "0", true);
	check_injection(first, second, 1);
	change(one, "0", 0);
	expect(one, "0", true);
	check_injection(first, second, 0);
	change(pair, "1", 0);
	expect(pair, "1", true);
	unload("thermal_pause");
	check_injection(first, second, 0);
	find_cdev("thermal-pause-6", NULL, NULL);
	puts("PKR110_VM pause=overlap");
}

#define PEER "/sys/module/virt_peer/parameters/"
#define SENSOR THERMAL "thermal_zone0/"

static void check_qmi(bool first)
{
	char state[320], buf[80];
	int fd;

	/* This platform logger has no module_exit and lives until poweroff. */
	if (first)
		load("/qcom_ipc_logging.ko");
	load("/qrtr.ko");
	load("/qmi_helpers.ko");
	load("/qti_qmi_cdev.ko");
	load("/qti_qmi_sensor_v2.ko");
	find_cdev("cdsp-sw", NULL, NULL);
	load("/virt_peer.ko");
	expect(PEER "high", "70000", true);
	expect(PEER "level", "0", true);
	expect(SENSOR "type", "sdr0_pa", false);
	expect(SENSOR "temp", "33750", false);
	expect(PEER "samples", "2", false);
	change(SENSOR "trip_point_0_temp", "62000", 0);
	expect(PEER "high", "62000", true);
	find_cdev("cdsp-sw", "12", state);
	change(state, "9", 0);
	expect(PEER "level", "9", false);
	expect(state, "9", false);

	unload("virt_peer");
	usleep(50000);
	fd = open(SENSOR "temp", O_RDONLY | O_CLOEXEC);
	if (fd < 0 || read(fd, buf, sizeof(buf)) != -1 || errno != ENODATA)
		fail("offline thermal sample");
	close(fd);
	change(state, "4", 0);
	expect(state, "9", false);

	load_args("/virt_peer.ko", "temperature=-250");
	expect(PEER "high", "62000", true);
	expect(PEER "level", "4", true);
	expect(state, "4", true);
	expect(SENSOR "temp", "-250", false);
	unload("virt_peer");
	load_args("/virt_peer.ko", "temperature=73000");
	/* thermal_zone_handle_trips() triggers strictly below the hysteresis floor. */
	expect(PEER "low", "60999", true);
	expect(PEER "high", "2147483647", true);
	expect(PEER "level", "4", true);
	expect(SENSOR "temp", "73000", false);
	expect(PEER "samples", "2", false);
	unload("qti_qmi_sensor_v2");
	unload("qti_qmi_cdev");
	find_cdev("cdsp-sw", NULL, NULL);
	if (!access(SENSOR "temp", F_OK) || errno != ENOENT)
		fail("thermal zone removal");
	unload("virt_peer");
	unload("qmi_helpers");
	unload("qrtr");
	puts("PKR110_VM qmi=restored");
}

int main(void)
{
	static const char virt[] = "linux,dummy-virt";
	struct utsname uts;
	char value[64];
	int fd;

	if (getpid() != 1 || uname(&uts) || strcmp(uts.machine, "aarch64") ||
	    sysconf(_SC_PAGESIZE) != 4096)
		return 2;
	setvbuf(stdout, NULL, _IONBF, 0);
	umask(022);
	if (mount("sysfs", "/sys", "sysfs", MS_NOEXEC | MS_NOSUID | MS_NODEV, ""))
		return 2;
	fd = open("/sys/firmware/devicetree/base/compatible", O_RDONLY | O_CLOEXEC);
	if (fd < 0 || read(fd, value, sizeof(value)) != sizeof(virt) ||
	    memcmp(value, virt, sizeof(virt)))
		return 2;
	close(fd);
	if (mount("proc", "/proc", "proc", MS_RDONLY | MS_NOEXEC | MS_NOSUID | MS_NODEV, ""))
		fail("/proc");
	printf("PKR110_VM cooling=%s\n", uts.release);
	for (int n = 0; n < 2; n++) {
		check_display();
		check_hotplug();
		check_pause();
		check_qmi(n == 0);
	}
	puts("PKR110_COOLING_PASS");
	poweroff();
}
