// SPDX-License-Identifier: GPL-2.0-only
/* Read-only Android image check on an isolated ARM64 virt machine. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/android/binder.h>
#include <linux/fs.h>
#include <linux/reboot.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/sysmacros.h>
#include <sys/utsname.h>
#include <sys/wait.h>
#include <unistd.h>
#include "android_image.h"

static void __attribute__((noreturn)) poweroff(void)
{
	fflush(NULL);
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

static void load_driver(const char *name)
{
	int fd = open(name, O_RDONLY | O_CLOEXEC);

	if (fd < 0 || syscall(SYS_finit_module, fd, "", 0))
		fail(name);
	close(fd);
}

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

static void write_setting(const char *path, const char *value)
{
	int fd = open(path, O_WRONLY | O_CLOEXEC);
	size_t len = strlen(value);

	if (fd < 0 || write(fd, value, len) != (ssize_t)len || close(fd))
		fail(path);
}

static void check_zram(void)
{
	static const unsigned long flags = MS_REMOUNT | MS_NOSUID | MS_NODEV | MS_NOEXEC;
	static const unsigned long long capacity = 4ULL << 30;
	static const char virt[] = "linux,dummy-virt";
	static unsigned char src[4096] __attribute__((aligned(4096)));
	static unsigned char dst[4096] __attribute__((aligned(4096)));
	unsigned long long bytes, stored, compressed;
	char buf[256];
	FILE *file;
	int fd;

	/* Only exercise memory-backed I/O inside the QEMU virt guest. */
	fd = open("/sys/firmware/devicetree/base/compatible", O_RDONLY | O_CLOEXEC);
	if (fd < 0 || read(fd, buf, sizeof(buf)) != sizeof(virt) || memcmp(buf, virt, sizeof(virt)))
		fail("expected QEMU virt");
	close(fd);
	load_driver("/zsmalloc.ko");
	load_driver("/zram.ko");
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
	}
}

static void check_disk(void)
{
	const unsigned long flags = MS_RDONLY | MS_NOSUID | MS_NODEV;
	unsigned long long bytes;
	int ro = 0;
	int fd;
	const char *fs;

	create_node("/sys/class/block/vda/dev", "/dev/vda", S_IFBLK);
	fd = open("/dev/vda", O_RDONLY | O_CLOEXEC);
	if (fd < 0 || ioctl(fd, BLKROGET, &ro) || !ro ||
	    ioctl(fd, BLKGETSIZE64, &bytes) || !bytes)
		fail("expected read-only virtio disk");
	fs = android_image(fd, bytes);
	close(fd);
	if (!fs) {
		errno = EINVAL;
		fail("unsupported or truncated Android filesystem");
	}
	mount_fs("/dev/vda", "/image", fs, flags, !strcmp(fs, "ext4") ? "noload" : "");
	printf("PKR110_VM mounted=%s bytes=%llu read_only=%d\n", fs, bytes, ro);
}

static void check_android(void)
{
	static const char *const files[] = {
		"/image/system/bin/init", "/image/system/bin/bootstrap/linker64",
		"/image/system/etc/init/hw/init.rc", "/image/system/build.prop",
	};
	struct stat st;

	for (unsigned int i = 0; i < sizeof(files) / sizeof(files[0]); i++) {
		if (lstat(files[i], &st) ||
		    !S_ISREG(st.st_mode) || !st.st_size)
			fail(files[i]);
		printf("PKR110_VM found=%s size=%lld\n", files[i], (long long)st.st_size);
	}
}

/* Exercise the GSI's own Android linker without starting services. */
static void check_linker(void)
{
	int status = 0;
	pid_t child;

	mount_fs("proc", "/image/proc", "proc", MS_NOSUID | MS_NOEXEC | MS_NODEV | MS_RDONLY, "");
	child = fork();
	if (child < 0)
		fail("fork");
	if (!child) {
		if (chroot("/image") || chdir("/") || setgid(65534) || setuid(65534))
			_exit(125);
		execl("/system/bin/bootstrap/linker64", "linker64", "--list", "/system/bin/init", NULL);
		_exit(126);
	}

	if (waitpid(child, &status, 0) != child || !WIFEXITED(status) || WEXITSTATUS(status)) {
		fprintf(stderr, "linker check status=0x%x\n", status);
		errno = ENOEXEC;
		fail("Android init dependency resolution");
	}
	if (umount("/image/proc"))
		fail("unmount /image/proc");
	puts("PKR110_VM Android init libraries resolved");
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
	mount_fs("binder", "/dev/binderfs", "binder", MS_NOSUID | MS_NOEXEC, "");
	check_binder();
	load_driver("/virtio_pci_legacy_dev.ko");
	load_driver("/virtio_pci_modern_dev.ko");
	load_driver("/virtio_pci.ko");
	load_driver("/virtio_blk.ko");
	check_disk();
	check_zram();
	check_android();
	check_linker();
	if (umount("/image"))
		fail("unmount image");
	puts("PKR110_VM_PASS");
	poweroff();
}
