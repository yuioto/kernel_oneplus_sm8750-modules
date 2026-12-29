/* SPDX-License-Identifier: GPL-2.0-only */
/* Minimal first stage for the Android init and ueventd check on QEMU virt. */
static void make_dir(const char *path)
{
	if (mkdir(path, 0755))
		fail(path);
}

static void character(const char *name, int maj, int min, mode_t mode)
{
	if (mknod(name, S_IFCHR | mode, makedev(maj, min)))
		fail(name);
}

int main(void)
{
	const unsigned long nx = MS_NOEXEC | MS_NODEV | MS_NOSUID;
	struct utsname uts;
	int fd;
	char c;

	if (getpid() != 1)
		return 2;
	umask(0);
	setvbuf(stdout, NULL, _IONBF, 0);
	if (uname(&uts) || strcmp(uts.machine, "aarch64") || sysconf(_SC_PAGESIZE) != 4096)
		fail("expected ARM64 4K");
	mount_fs("proc", "/proc", "proc", nx, "hidepid=2,gid=3009");
	mount_fs("sysfs", "/sys", "sysfs", nx, "");
	check_virt();
	mount_fs("selinuxfs", "/sys/fs/selinux", "selinuxfs", nx, "");
	fd = open("/sys/fs/selinux/enforce", O_RDONLY | O_CLOEXEC);
	if (fd < 0 || read(fd, &c, 1) != 1 || c != '1' || close(fd))
		fail("expected enforcing SELinux");
	printf("PKR110_VM kernel=%s enforcing=1\n", uts.release);

	mount_fs("tmpfs", "/dev", "tmpfs", MS_NOSUID, "mode=0755");
	make_dir("/dev/socket");
	make_dir("/dev/pts");
	make_dir("/dev/dm-user");
	make_dir("/dev/block");
	mount_fs("devpts", "/dev/pts", "devpts", MS_NOSUID | MS_NOEXEC, "");
	character("/dev/kmsg", 1, 11, 0600);
	character("/dev/random", 1, 8, 0666);
	character("/dev/urandom", 1, 9, 0666);
	character("/dev/null", 1, 3, 0666);
	character("/dev/ptmx", 5, 2, 0666);
	character("/dev/console", 5, 1, 0600);
	load_virtio();
#ifdef PKR110_VM_MEMORY
	load_driver("/zsmalloc.ko");
	load_driver("/zram.ko");
#endif
	create_disks();
	check_disk("/dev/system", "/image", "system");
	check_disk("/dev/system_ext", "/image/system_ext", "system_ext");
	check_disk("/dev/product", "/image/product", "product");
	check_disk("/dev/vendor", "/image/vendor", "vendor");
	check_disk("/dev/odm", "/image/odm", "odm");

	mount_fs("tmpfs", "/image/mnt", "tmpfs", nx, "mode=0755");
	make_dir("/image/mnt/vendor");
	make_dir("/image/mnt/product");
	mount_fs("tmpfs", "/image/debug_ramdisk", "tmpfs", nx, "mode=0755");
	mount_fs("tmpfs", "/image/second_stage_resources", "tmpfs", nx, "mode=0755");
#ifdef PKR110_VM_MEMORY
	mount_fs("tmpfs", "/image/data", "tmpfs", nx, "mode=0771,size=4m");
	make_dir("/image/data/per_boot");
	make_dir("/image/data/misc");
	check_disk("/dev/selected", "/image/system/apex", "selected");
	mount_fs("/board.rc", "/image/vendor/etc/init/hw/init.target.rc", NULL, MS_BIND, NULL);
	mount_fs("/hummer.rc", "/image/vendor/etc/init/init.hummer.rc", NULL, MS_BIND, NULL);
#endif
	mount_fs("/test.rc", "/image/init.environ.rc", NULL, MS_BIND, NULL);
	mount_fs("/dev", "/image/dev", NULL, MS_MOVE, NULL);
	mount_fs("/proc", "/image/proc", NULL, MS_MOVE, NULL);
	mount_fs("/sys", "/image/sys", NULL, MS_MOVE, NULL);
	if (chdir("/image") || mount(".", "/", NULL, MS_MOVE, NULL) || chroot(".") || chdir("/"))
		fail("switch to Android system image");
	execl("/system/bin/init", "/system/bin/init", "selinux_setup", (char *)NULL);
	fail("/system/bin/init");
}
