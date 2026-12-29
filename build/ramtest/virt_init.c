// SPDX-License-Identifier: GPL-2.0-only
/* Read-only Android image check on an isolated ARM64 virt machine. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <grp.h>
#include <linux/android/binder.h>
#include <linux/fs.h>
#include <linux/reboot.h>
#include <poll.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/mount.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/sysmacros.h>
#include <sys/utsname.h>
#include <sys/wait.h>
#include <unistd.h>
#include "android_image.h"

static bool in_guest;

static void __attribute__((noreturn)) poweroff(void)
{
	fflush(NULL);
	if (!in_guest || getpid() != 1)
		_exit(1);
	syscall(SYS_reboot, LINUX_REBOOT_MAGIC1, LINUX_REBOOT_MAGIC2,
		LINUX_REBOOT_CMD_POWER_OFF, NULL);
	_exit(1);
}

static void __attribute__((noreturn)) fail(const char *why)
{
	fprintf(stderr, "PKR110_VM_FAIL %s (%s)\n", why, strerror(errno));
	poweroff();
}

static void mount_fs(const char *name, const char *dir, const char *type,
		     unsigned long flags, const char *opts)
{
	if (mount(name, dir, type, flags, opts))
		fail(dir);
}

#ifndef PKR110_VM_MAINLINE
static void load_driver(const char *name)
{
	int fd = open(name, O_RDONLY | O_CLOEXEC);

	if (fd < 0 || syscall(SYS_finit_module, fd, "", 0))
		fail(name);
	close(fd);
}
#endif

static void create_node(const char *sysfs, const char *node, mode_t mode)
{
	FILE *fp = NULL;
	unsigned int major_num, minor_num;

	for (int attempt = 0; attempt < 200; attempt++) {
		fp = fopen(sysfs, "r");
		if (fp || errno != ENOENT)
			break;
		usleep(25000);
	}
	if (!fp || fscanf(fp, "%u:%u", &major_num, &minor_num) != 2)
		fail(sysfs);
	fclose(fp);
	if (mknod(node, mode | 0600, makedev(major_num, minor_num)))
		fail(node);
}

static void check_virt(void)
{
	static const char virt[] = "linux,dummy-virt";
	char buf[256];
	int fd;

	fd = open("/sys/firmware/devicetree/base/compatible", O_RDONLY | O_CLOEXEC);
	if (fd < 0 || read(fd, buf, sizeof(buf)) != sizeof(virt) || memcmp(buf, virt, sizeof(virt)))
		fail("expected QEMU virt");
	close(fd);
	in_guest = true;
}

static void load_virtio(void)
{
#ifdef PKR110_VM_MAINLINE
	puts("PKR110_VM drivers=builtin");
#else
	load_driver("/virtio_pci_legacy_dev.ko");
	load_driver("/virtio_pci_modern_dev.ko");
	load_driver("/virtio_pci.ko");
	load_driver("/virtio_blk.ko");
	puts("PKR110_VM drivers=modules");
#endif
}

#ifndef PKR110_VM_SECOND_STAGE
static void write_setting(const char *path, const char *value)
{
	int fd = open(path, O_WRONLY | O_CLOEXEC);
	size_t len = strlen(value);

	if (fd < 0 || write(fd, value, len) != (ssize_t)len || close(fd))
		fail(path);
}

static void expect_value(const char *path, const char *expected)
{
	char value[80];
	FILE *fp = fopen(path, "r");

	if (!fp || fscanf(fp, "%79s", value) != 1)
		fail(path);
	fclose(fp);
	if (strcmp(value, expected)) {
		fprintf(stderr, "%s: got %s, expected %s\n", path, value, expected);
		errno = EINVAL;
		fail(path);
	}
}

static void check_latency_hint(void)
{
	const char *path = "/dev/cpuctl/top-app/cpu.uclamp.latency_sensitive";

#ifdef PKR110_VM_MAINLINE
	/* Upstream sched/core.c has no Android latency hint. */
	if (access(path, F_OK) && errno == ENOENT) {
		puts("PKR110_VM cpu.uclamp.latency_sensitive=absent");
		return;
	}
#endif
	write_setting(path, "1");
	expect_value(path, "1");
	puts("PKR110_VM cpu.uclamp.latency_sensitive=1");
}

static void check_cgroups(void)
{
	const unsigned long flags = MS_NOSUID | MS_NODEV | MS_NOEXEC;

	/* Mirror libprocessgroup's hybrid mounts in the empty virt guest. */
	if (mkdir("/dev/cpuctl", 0755) || mkdir("/dev/cpuset", 0755) ||
	    mkdir("/dev/blkio", 0755))
		fail("cgroup mount points");
	mount_fs("none", "/dev/blkio", "cgroup", flags, "blkio");
	mount_fs("none", "/dev/cpuctl", "cgroup", flags, "cpu");
	mount_fs("none", "/dev/cpuset", "cgroup", flags, "cpuset,noprefix,cpuset_v2_mode");
	mount_fs("none", "/sys/fs/cgroup", "cgroup2", flags, "memory_recursiveprot");
	if (mkdir("/dev/cpuctl/top-app", 0755) || mkdir("/dev/cpuset/background", 0755))
		fail("task groups");
	write_setting("/dev/cpuctl/top-app/cpu.shares", "20480");
	expect_value("/dev/cpuctl/top-app/cpu.shares", "20480");
	write_setting("/dev/cpuctl/top-app/cpu.uclamp.min", "1");
	expect_value("/dev/cpuctl/top-app/cpu.uclamp.min", "1.00");
	check_latency_hint();
	write_setting("/dev/cpuset/background/cpus", "0");
	write_setting("/dev/cpuset/background/mems", "0");
	expect_value("/dev/cpuset/background/cpus", "0");
	/* GKI disables per-cgroup pressure. Android lmkd uses the global files. */
	expect_value("/proc/pressure/memory", "some");
	expect_value("/proc/pressure/io", "some");
	expect_value("/proc/pressure/cpu", "some");

	if (chdir("/sys/fs/cgroup"))
		fail("cgroup2");
	write_setting("cgroup.subtree_control", "+memory");
	if (mkdir("apps", 0755) || mkdir("apps/uid_10000", 0755) ||
	    mkdir("apps/uid_10000/pid_100", 0755))
		fail("app memory groups");
	/* Root-only activation cannot expose memory controls at the PID. */
	if (!access("apps/uid_10000/pid_100/memory.current", F_OK) || errno != ENOENT)
		fail("unexpected memory controller before activation");
	write_setting("apps/cgroup.subtree_control", "+memory");
	write_setting("apps/uid_10000/cgroup.subtree_control", "+memory");
	if (chdir("apps/uid_10000/pid_100"))
		fail("app process group");
	expect_value("memory.current", "0");
	expect_value("memory.events", "low");
	expect_value("memory.max", "max");
	expect_value("memory.swap.max", "max");
	expect_value("cgroup.freeze", "0");
	write_setting("memory.low", "4096");
	expect_value("memory.low", "4096");
	if (chdir("/"))
		fail("return to initramfs");
	puts("PKR110_VM cgroups=hybrid shares=20480 uclamp=1 memcg_depth=3 psi=1");
}

static void check_zram(void)
{
	static const unsigned long flags = MS_REMOUNT | MS_NOSUID | MS_NODEV | MS_NOEXEC;
	static const unsigned long long capacity = 4ULL << 30;
	static unsigned char src[4096] __attribute__((aligned(4096)));
	static unsigned char dst[4096] __attribute__((aligned(4096)));
	unsigned long long bytes, stored, compressed;
	char buf[256];
	FILE *file;
	int fd;

#ifndef PKR110_VM_MAINLINE
	load_driver("/zsmalloc.ko");
	load_driver("/zram.ko");
#endif
	create_node("/sys/class/block/zram0/dev", "/dev/zram0", S_IFBLK);
	if (mount(NULL, "/sys", NULL, flags, NULL))
		fail("remount guest sysfs");
	write_setting("/sys/block/zram0/comp_algorithm", "lz4");
	write_setting("/sys/block/zram0/disksize", "4294967296");
	if (mount(NULL, "/sys", NULL, flags | MS_RDONLY, NULL))
		fail("restore read-only sysfs");
	file = fopen("/sys/block/zram0/comp_algorithm", "r");
	if (!file || !fgets(buf, sizeof(buf), file) || !strstr(buf, "[lz4]"))
		fail("zram compressor");
	fclose(file);
	fd = open("/dev/zram0", O_RDWR | O_DIRECT | O_CLOEXEC);
	if (fd < 0 || ioctl(fd, BLKGETSIZE64, &bytes) || bytes != capacity)
		fail("zram capacity");
	for (int pass = 0; pass < 2; pass++) {
		for (unsigned int page = 0; page < 32; page++) {
			off_t pos = page * ((capacity - sizeof(src)) / sizeof(src)) / 31 * sizeof(src);

			for (unsigned int i = 0; i < sizeof(src); i++)
				src[i] = (unsigned char)(i + 7 * page);
			if (!pass) {
				if (pwrite(fd, src, sizeof(src), pos) != sizeof(src))
					fail("zram write");
			} else if (pread(fd, dst, sizeof(dst), pos) != sizeof(dst) ||
				   memcmp(src, dst, sizeof(src))) {
				fail("zram readback");
			}
		}
	}
	close(fd);
	file = fopen("/sys/block/zram0/mm_stat", "r");
	if (!file || fscanf(file, "%llu %llu", &stored, &compressed) != 2 ||
	    stored != sizeof(src) * 32 || !compressed || compressed >= stored)
		fail("zram compression");
	fclose(file);
	printf("PKR110_VM zram=lz4 bytes=%llu verified_pages=32\n", bytes);
}

#define BINDER_MAP_SIZE (1U << 20)
#define BINDER_ROUNDS 32

static int binder_open(const char *path, void **mapping)
{
	int fd = open(path, O_RDWR | O_CLOEXEC);

	if (fd < 0)
		fail(path);
	*mapping = mmap(NULL, BINDER_MAP_SIZE, PROT_READ, MAP_PRIVATE, fd, 0);
	if (*mapping == MAP_FAILED)
		fail("binder mmap");
	return fd;
}

static void binder_write(int fd, uint32_t cmd, const void *data, size_t bytes)
{
	unsigned char out[sizeof(cmd) + sizeof(struct binder_transaction_data)];
	struct binder_write_read wr = {
		.write_size = sizeof(cmd) + bytes,
		.write_buffer = (uintptr_t)out,
	};

	if (_IOC_SIZE(cmd) != bytes || wr.write_size > sizeof(out)) {
		errno = EINVAL;
		fail("binder command size");
	}
	memcpy(out, &cmd, sizeof(cmd));
	if (bytes)
		memcpy(out + sizeof(cmd), data, bytes);
	if (ioctl(fd, BINDER_WRITE_READ, &wr) || wr.write_consumed != wr.write_size)
		fail("binder command");
}

static void binder_send(int fd, uint32_t cmd, const void *data, size_t bytes)
{
	struct binder_transaction_data tx = {
		.code = 1,
		.data_size = bytes,
		.data.ptr.buffer = (uintptr_t)data,
	};

	binder_write(fd, cmd, &tx, sizeof(tx));
}

static void binder_receive(int fd, uint32_t expected, pid_t sender, const void *data, size_t bytes)
{
	struct pollfd pollfd = { .fd = fd, .events = POLLIN };
	unsigned char buf[256];

	for (;;) {
		struct binder_write_read wr = {
			.read_buffer = (uintptr_t)buf,
			.read_size = sizeof(buf),
		};
		struct binder_transaction_data tx;
		uint32_t cmd;
		int ret = poll(&pollfd, 1, 8000);

		if (ret < 0 && errno == EINTR)
			continue;
		if (ret <= 0 || !(pollfd.revents & POLLIN)) {
			if (!ret)
				errno = ETIMEDOUT;
			fail("binder poll");
		}
		if (ioctl(fd, BINDER_WRITE_READ, &wr))
			fail("binder read");
		for (size_t off = 0; off + sizeof(cmd) <= wr.read_consumed;) {
			memcpy(&cmd, buf + off, sizeof(cmd));
			off += sizeof(cmd);
			if (cmd == BR_NOOP || cmd == BR_TRANSACTION_COMPLETE || cmd == BR_SPAWN_LOOPER)
				continue;
			if (cmd != expected || off + sizeof(tx) > wr.read_consumed) {
				errno = EPROTO;
				fail("binder response");
			}
			memcpy(&tx, buf + off, sizeof(tx));
			if ((sender && tx.sender_pid != sender) || tx.data_size != bytes ||
			    tx.offsets_size || tx.flags & TF_STATUS_CODE ||
			    memcmp((void *)(uintptr_t)tx.data.ptr.buffer, data, bytes)) {
				errno = EPROTO;
				fail("binder payload");
			}
			binder_write(fd, BC_FREE_BUFFER, &tx.data.ptr.buffer, sizeof(tx.data.ptr.buffer));
			return;
		}
	}
}

static void binder_exchange(const char *path)
{
	static const size_t lengths[] = { 8, 64, 512, 4096 };
	unsigned char payload[4096];
	void *mapping;
	int fd, status;
	pid_t child;

	fd = binder_open(path, &mapping);
	if (ioctl(fd, BINDER_SET_CONTEXT_MGR, 0))
		fail("binder manager");
	binder_write(fd, BC_ENTER_LOOPER, NULL, 0);
	child = fork();
	if (child < 0)
		fail("binder fork");
	if (!child) {
		close(fd);
		fd = binder_open(path, &mapping);
	}

	for (uint32_t i = 0; i < BINDER_ROUNDS; ++i) {
		size_t len = lengths[i % (sizeof(lengths) / sizeof(lengths[0]))];
		uint32_t reply = i + 1;

		for (size_t j = 0; j < len; ++j)
			payload[j] = (unsigned char)(i + j * 11);
		if (child) {
			binder_receive(fd, BR_TRANSACTION, child, payload, len);
			binder_send(fd, BC_REPLY, &reply, sizeof(reply));
		} else {
			binder_send(fd, BC_TRANSACTION, payload, len);
			binder_receive(fd, BR_REPLY, 0, &reply, sizeof(reply));
		}
	}
	if (munmap(mapping, BINDER_MAP_SIZE) || close(fd))
		fail("binder close");
	if (!child)
		_exit(0);
	if (waitpid(child, &status, 0) != child || !WIFEXITED(status) || WEXITSTATUS(status)) {
		errno = EIO;
		fail("binder peer");
	}
}

static void check_binder(void)
{
	static const char *const names[] = {"binder", "hwbinder", "vndbinder"};

	for (unsigned int i = 0; i < sizeof(names) / sizeof(names[0]); i++) {
		char path[80];
		struct binder_version version = {};
		int fd;

		snprintf(path, sizeof(path), "/dev/binderfs/%s", names[i]);
		fd = open(path, O_RDWR | O_CLOEXEC);
		if (fd < 0 || ioctl(fd, BINDER_VERSION, &version) ||
		    version.protocol_version != BINDER_CURRENT_PROTOCOL_VERSION)
			fail(path);
		printf("PKR110_VM binder=%s protocol=%d\n", names[i],
		       version.protocol_version);
		close(fd);
		binder_exchange(path);
		printf("PKR110_VM ipc=%s rounds=%d\n", names[i], BINDER_ROUNDS);
	}
}

#ifdef PKR110_VM_BINDER_LIFECYCLE
#include "virt_binder_lifecycle.h"
#endif

#endif /* !PKR110_VM_SECOND_STAGE */

static void create_disks(void)
{
	static const char *const parts[] = {
		"system",
#ifdef PKR110_VM_SECOND_STAGE
		"vendor", "odm",
#ifndef PKR110_VM_GSI
		"system_ext", "product",
#endif
#ifdef PKR110_VM_MEMORY
		"selected",
#endif
#elif defined(PKR110_VM_AUDIO) || defined(PKR110_VM_COMPOSER)
		"vendor", "odm",
#endif
	};
	const unsigned int count = sizeof(parts) / sizeof(parts[0]);

	for (unsigned int i = 0; i < count; ++i) {
		char sysfs[64], node[32], name[32], serial[32];
		FILE *fp;
		unsigned int p;

		snprintf(node, sizeof(node), "/dev/vd%c", 'a' + i);
		snprintf(sysfs, sizeof(sysfs), "/sys/class/block/vd%c/dev", 'a' + i);
		create_node(sysfs, node, S_IFBLK);
		snprintf(sysfs, sizeof(sysfs), "/sys/class/block/vd%c/serial", 'a' + i);
		fp = fopen(sysfs, "r");
		if (!fp || fscanf(fp, "%31s", serial) != 1 || fclose(fp))
			fail(sysfs);
		for (p = 0; p < count; ++p)
			if (!strcmp(parts[p], serial))
				break;
		if (p == count) {
			errno = ENODEV;
			fail("unexpected virtio disk");
		}
		snprintf(name, sizeof(name), "/dev/%s", parts[p]);
		if (link(node, name))
			fail(name);
	}
}

static const char *check_disk(const char *device, const char *target, const char *report)
{
	unsigned long flags = MS_RDONLY | MS_NOSUID | MS_NODEV;
	unsigned long long bytes;
	int ro = 0;
	int fd;
	const char *fs;
	struct stat st;

	if (lstat(target, &st) || !S_ISDIR(st.st_mode))
		fail(target);
	fd = open(device, O_RDONLY | O_CLOEXEC);
	if (fd < 0 || ioctl(fd, BLKROGET, &ro) || !ro ||
	    ioctl(fd, BLKGETSIZE64, &bytes) || !bytes)
		fail("expected read-only virtio disk");
	fs = android_image(fd, bytes);
	close(fd);
	if (!fs) {
		errno = EINVAL;
		fail("unsupported or truncated Android filesystem");
	}
#ifdef PKR110_VM_SECOND_STAGE
	/* Android init needs its SELinux domain transition on the system mount. */
	if (!strcmp(target, "/image"))
		flags &= ~MS_NOSUID;
#ifdef PKR110_VM_POWER
	/* Use the product's read-only vendor mount for the Power HAL transition. */
	if (!strcmp(target, "/image/vendor"))
		flags &= ~MS_NOSUID;
#endif
#endif
	mount_fs(device, target, fs, flags, !strcmp(fs, "ext4") ? "noload" : "");
	printf("PKR110_VM %s=%s bytes=%llu read_only=%d\n", report, fs, bytes, ro);
	return fs;
}

#ifdef PKR110_VM_SECOND_STAGE
#include "virt_second_stage.h"
#else
static void check_android(void)
{
	static const char *const files[] = {
		"/image/system/bin/init", "/image/system/bin/sh", "/image/system/bin/bootstrap/linker64",
		"/image/system/etc/init/hw/init.rc", "/image/system/build.prop",
	};
	static const char *const dirs[] = {
		"/image/proc",
#if defined(PKR110_VM_ART) || defined(PKR110_VM_COMPOSER)
		"/image/data", "/image/dev", "/image/linkerconfig", "/image/apex",
#endif
	};
	struct stat st;

	for (unsigned int i = 0; i < sizeof(dirs) / sizeof(dirs[0]); i++) {
		if (lstat(dirs[i], &st) || !S_ISDIR(st.st_mode))
			fail(dirs[i]);
	}
	for (unsigned int i = 0; i < sizeof(files) / sizeof(files[0]); i++) {
		if (lstat(files[i], &st) ||
		    !S_ISREG(st.st_mode) || !st.st_size)
			fail(files[i]);
		printf("PKR110_VM found=%s size=%lld\n", files[i], (long long)st.st_size);
	}
}

/* Keep every program from the guest image unprivileged. */
static void image_exec(char *const argv[], char *const env[], int output)
{
	static const struct rlimit limit = { 192 << 20, 192 << 20 };
	int status = 0;
	pid_t child = fork();

	if (child < 0)
		fail("fork");
	if (!child) {
		if (setrlimit(RLIMIT_FSIZE, &limit) ||
		    prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) ||
		    (output >= 0 && dup2(output, STDOUT_FILENO) < 0) ||
		    chroot("/image") || chdir("/") || setgroups(0, NULL) ||
		    setgid(65534) || setuid(65534))
			_exit(125);
		execve("/system/bin/bootstrap/linker64", argv, env);
		_exit(126);
	}
	if (waitpid(child, &status, 0) != child || !WIFEXITED(status) || WEXITSTATUS(status)) {
		fprintf(stderr, "Android %s status=0x%x\n", argv[1], status);
		errno = ENOEXEC;
		fail("Android userspace check");
	}
}

#if defined(PKR110_VM_ART) || defined(PKR110_VM_COMPOSER)
#include "virt_art.h"
#endif

static void check_userspace(void)
{
	static char *const deps[] = { "linker64", "--list", "/system/bin/init", NULL };
	static char *const shell[] = {
		"linker64", "/system/bin/sh", "-c",
		"while read -r key real effective rest; do "
		"  [ \"$key\" = Uid: ] || continue; "
		"  [ \"$real\" = 65534 ] && [ \"$effective\" = \"$real\" ] || exit 3; "
		"  echo \"PKR110_VM Android shell uid=$effective\"; exit 0; "
		"done </proc/self/status; exit 2", NULL,
	};

	static char *const env[] = { "PATH=", NULL };
	static char *const bootstrap[] = { "PATH=", "LD_LIBRARY_PATH=/system/lib64/bootstrap", NULL };

	mount_fs("proc", "/image/proc", "proc", MS_NOSUID | MS_NOEXEC | MS_NODEV | MS_RDONLY, "");
	image_exec(deps, env, -1);
	puts("PKR110_VM Android init libraries resolved");
	image_exec(shell, bootstrap, -1);
#if defined(PKR110_VM_ART) || defined(PKR110_VM_COMPOSER)
	check_apex();
#endif
	if (umount("/image/proc"))
		fail("unmount /image/proc");
}

int main(void)
{
	struct utsname uts;

	if (getpid() != 1)
		return 2;
	setvbuf(stdout, NULL, _IONBF, 0);
	umask(022);
	if (uname(&uts) || strcmp(uts.machine, "aarch64") || sysconf(_SC_PAGESIZE) != 4096)
		fail("expected ARM64 4K");
	printf("PKR110_VM release=%s arch=%s page=4096\n", uts.release, uts.machine);
	mount_fs("proc", "/proc", "proc", MS_NOSUID | MS_NOEXEC | MS_NODEV, "");
	mount_fs("sysfs", "/sys", "sysfs", MS_RDONLY | MS_NOSUID | MS_NOEXEC | MS_NODEV, "");
	check_virt();
	check_cgroups();
	mount_fs("binder", "/dev/binderfs", "binder", MS_NOSUID | MS_NOEXEC, "");
	check_binder();
	load_virtio();
	create_disks();
	check_disk("/dev/system", "/image", "mounted");
#if defined(PKR110_VM_AUDIO) || defined(PKR110_VM_COMPOSER)
	check_disk("/dev/vendor", "/image/vendor", "vendor");
	check_disk("/dev/odm", "/image/odm", "odm");
#endif
	check_zram();
	check_android();
	check_userspace();
#ifdef PKR110_VM_BINDER_LIFECYCLE
	check_binder_lifecycle();
#endif
#if defined(PKR110_VM_AUDIO) || defined(PKR110_VM_COMPOSER)
	if (umount("/image/odm") || umount("/image/vendor"))
		fail("unmount vendor images");
#endif
	if (umount("/image"))
		fail("unmount image");
	puts("PKR110_VM_PASS");
	poweroff();
}
#endif /* PKR110_VM_SECOND_STAGE */
