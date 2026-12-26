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

static void load(const char *path)
{
	int fd = open(path, O_RDONLY | O_CLOEXEC);

	if (fd < 0 || syscall(SYS_finit_module, fd, "", 0))
		fail(path);
	close(fd);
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
	printf("PKR110_VM cooling=%s\n", uts.release);
	for (int n = 0; n < 2; n++) {
		check_display();
		check_hotplug();
	}
	puts("PKR110_COOLING_PASS");
	poweroff();
}
