/* SPDX-License-Identifier: GPL-2.0-only */
/* Exercise the vendor namespace without bringing up a HAL or its devices. */
#define VM_LINKER "/image/linkerconfig"

/* Keep vendor search order and use the system image's LLNDK list. */
/* https://android.googlesource.com/platform/system/linkerconfig/+/refs/tags/android-17.0.0_r1/contents/namespace/vendordefault.cc */
static void vendor_linker(void)
{
	static const char config[] =
		"dir.audio = /linkerconfig\n"
		"dir.audio = /vendor/bin\n"
		"[audio]\n"
		"additional.namespaces = system\n"
		"namespace.default.isolated = true\n"
		"namespace.default.visible = true\n"
		"namespace.default.search.paths = /odm/lib64:/vendor/lib64:/vendor/lib64/hw:/vendor/lib64/egl\n"
		"namespace.default.permitted.paths = /odm:/vendor:/system/vendor\n"
		"namespace.default.links = system\n"
		"namespace.system.isolated = true\n"
		"namespace.system.search.paths = /apex/com.android.runtime/lib64/bionic\n"
		"namespace.system.search.paths += /apex/com.android.i18n/lib64\n"
		"namespace.system.search.paths += /apex/com.android.os.statsd/lib64\n"
		"namespace.system.search.paths += /apex/com.android.tethering/lib64\n"
		"namespace.system.search.paths += /system/lib64\n"
		"namespace.default.link.system.shared_libs = ";
	const char *path = VM_LINKER "/ld.config.txt";
	char lib[256];
	FILE *in, *out;
	unsigned int count = 0;

	in = fopen("/image/system/etc/llndk.libraries.txt", "re");
	out = fopen(path, "wxe");
	if (!in || !out || fputs(config, out) == EOF)
		fail(path);
	while (fgets(lib, sizeof(lib), in)) {
		size_t n = strcspn(lib, "\r\n");

		lib[n] = '\0';
		if (n <= 3 || strcmp(lib + n - 3, ".so") ||
		    strspn(lib, "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.+@") != n ||
		    ++count > 512) {
			errno = EINVAL;
			fail("invalid LLNDK library list");
		}
		if (fprintf(out, "%s%s", count == 1 ? "" : ":", lib) < 0)
			fail(path);
	}
	if (!count || ferror(in) || fclose(in) || fputc('\n', out) == EOF || fclose(out))
		fail(path);
}

#ifdef PKR110_VM_AUDIO
static void install_probe(const char *src_path, const char *dst_path)
{
	struct stat st;
	int src, dst;

	src = open(src_path, O_RDONLY | O_CLOEXEC);
	dst = open(dst_path, O_CREAT | O_EXCL | O_WRONLY | O_CLOEXEC, 0555);
	if (src < 0 || dst < 0 || fstat(src, &st) || st.st_size <= 0 ||
	    sendfile(dst, src, NULL, st.st_size) != st.st_size || close(dst) || close(src))
		fail(src_path);
}

#endif

#ifdef PKR110_VM_COMPOSER
#include "virt_composer.h"
#endif

static void check_vendor(void)
{
	unsigned long flags = MS_NOSUID | MS_NODEV;
#ifdef PKR110_VM_AUDIO
	static char *const env[] = { "PATH=", "ANDROID_ROOT=/system", NULL };
	static char *const deps[] = { "linker64", "--list", "/vendor/bin/hw/audiohalservice.qti", NULL };
	static char *const args[] = { "linker64", "/linkerconfig/audio", NULL };
#else
	flags |= MS_NOEXEC;
#endif
#ifdef PKR110_VM_HEALTH
	static char *const hal[] = { "linker64", "--list", "/vendor/bin/hw/android.hardware.health-service.hummer", NULL };
	static char *const health[] = { "linker64", "/linkerconfig/health", NULL };
	int fd;
#endif

#ifdef PKR110_VM_ART
	if (umount(VM_LINKER))
		fail("unmount ART linkerconfig");
#endif
	mount_fs("tmpfs", VM_LINKER, "tmpfs", flags, "size=2m,mode=755");
	vendor_linker();
#ifdef PKR110_VM_AUDIO
	install_probe("/audio", VM_LINKER "/audio");
#endif
#ifdef PKR110_VM_HEALTH
	install_probe("/health", VM_LINKER "/health");
#endif
	mount_fs("tmpfs", VM_LINKER, "tmpfs", flags | MS_REMOUNT | MS_RDONLY, "");
#ifdef PKR110_VM_COMPOSER
	check_composer();
#endif
#ifdef PKR110_VM_AUDIO
	image_exec(deps, env, -1);
	puts("PKR110_VM audio service libraries resolved");
	image_exec(args, env, -1);
#endif
#ifdef PKR110_VM_HEALTH
	image_exec(hal, env, -1);
	/* Expose only this guest's Binder endpoint to the unprivileged probe. */
	fd = open("/image/dev/binder", O_CREAT | O_EXCL | O_CLOEXEC | O_WRONLY, 0600);
	if (fd < 0 || close(fd) || chown("/dev/binderfs/binder", 65534, 65534) ||
	    chmod("/dev/binderfs/binder", 0600))
		fail("prepare guest Binder");
	mount_fs("/dev/binderfs/binder", "/image/dev/binder", NULL, MS_BIND, NULL);
	image_exec(health, env, -1);
	if (umount("/image/dev/binder") || unlink("/image/dev/binder"))
		fail("unmount guest Binder");
#endif
}
