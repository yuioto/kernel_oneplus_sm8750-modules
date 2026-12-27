/* SPDX-License-Identifier: GPL-2.0-only */
/* Use APEX files from the VM's read-only disk for the ART and vendor checks. */
#include <linux/loop.h>
#include <sys/sendfile.h>

#define VM_VOLATILE "/image/data"
#define VM_APEX "/image/apex/com.android."
#define LIBDIR "/apex/com.android."
#define ART_JAR LIBDIR "art/javalib/"

#define CORE_JARS ART_JAR "core-oj.jar:" ART_JAR "core-libart.jar:" \
	ART_JAR "okhttp.jar:" ART_JAR "bouncycastle.jar:" ART_JAR "apache-xml.jar:" \
	LIBDIR "i18n/javalib/core-icu4j.jar:" LIBDIR "conscrypt/javalib/conscrypt.jar"

static void read_entry(char *from, char *name, const char *target)
{
	char *const args[] = { "linker64", "/system/bin/unzip", "-p", from, name, NULL };
	char *const env[] = { "PATH=", "LD_LIBRARY_PATH=/system/lib64/bootstrap:/system/lib64", NULL };
	int fd = open(target, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0644);

	if (fd < 0)
		fail(target);
	image_exec(args, env, fd);
	if (close(fd))
		fail(target);
}

static void mount_apex(const char *part, unsigned int index)
{
	const char *raw = VM_VOLATILE "/apex.img";
	char archive[100], target[100], source[112], loop[32], sysfs[64];
	struct loop_config config = {};
	const char *type;
	struct stat st;
	int fd, block, ro = 0;

	snprintf(target, sizeof(target), VM_APEX "%s", part);
	if (mkdir(target, 0755))
		fail(target);
	snprintf(archive, sizeof(archive), "/system/apex/com.android.%s.apex", part);

	snprintf(source, sizeof(source), "/image%s", archive);
	if (lstat(source, &st) < 0 && errno == ENOENT) {
		snprintf(archive, sizeof(archive), "/system/apex/com.android.%s.capex", part);
		read_entry(archive, "original_apex", VM_VOLATILE "/original.apex");
		read_entry("/data/original.apex", "apex_payload.img", raw);
		if (unlink(VM_VOLATILE "/original.apex"))
			fail("delete guest copy");
	} else {
		read_entry(archive, "apex_payload.img", raw);
	}

	fd = open(raw, O_RDONLY | O_CLOEXEC);
	if (fd < 0 || fstat(fd, &st))
		fail(raw);
	type = android_image(fd, st.st_size);
	if (!type) {
		errno = EINVAL;
		fail("expected a raw APEX filesystem");
	}
	snprintf(sysfs, sizeof(sysfs), "/sys/class/block/loop%u/dev", index);
	snprintf(loop, sizeof(loop), "/dev/loop%u", index);
	create_node(sysfs, loop, S_IFBLK);
	block = open(loop, O_RDWR | O_CLOEXEC);
	config.fd = fd;
	config.info.lo_flags = LO_FLAGS_READ_ONLY | LO_FLAGS_AUTOCLEAR;
	if (block < 0 || ioctl(block, LOOP_CONFIGURE, &config) ||
	    ioctl(block, BLKROGET, &ro) || !ro)
		fail("configure read-only guest loop");
	mount_fs(loop, target, type, MS_RDONLY | MS_NODEV | MS_NOSUID,
		 !strcmp(type, "ext4") ? "noload" : "");
	close(block);
	close(fd);
	if (unlink(raw))
		fail("drop guest pathname");
	printf("PKR110_VM APEX com.android.%s read_only=1\n", part);
}

#ifdef PKR110_VM_ART
/* Export the namespaces used by the independent core library test. */
static void art_linker(void)
{
	static const char config[] =
		"dir.probe = /apex/com.android.art/bin\n"
		"[probe]\n"
		"additional.namespaces = com_android_art,com_android_i18n,com_android_conscrypt\n"
		"namespace.com_android_conscrypt.isolated = true\n"
		"namespace.com_android_conscrypt.visible = true\n"
		"namespace.com_android_conscrypt.search.paths = /apex/com.android.conscrypt/lib64\n"
		"namespace.com_android_conscrypt.links = default\n"
		"namespace.com_android_conscrypt.link.default.shared_libs = "
		"libc.so:libdl.so:liblog.so:libm.so:libdl_android.so\n"
		"namespace.com_android_art.isolated = true\n"
		"namespace.com_android_art.visible = true\n"
		"namespace.com_android_art.links = default\n"
		"namespace.com_android_art.link.default.shared_libs = "
		"libicu_jni.so:libjavacore.so:libopenjdk.so:libopenjdkd.so:libandroidio.so\n"
		"namespace.com_android_i18n.isolated = true\n"
		"namespace.com_android_i18n.visible = true\n"
		"namespace.com_android_i18n.links = default\n"
		"namespace.com_android_i18n.link.default.shared_libs = libicu_jni.so\n"
		"namespace.default.isolated = true\n"
		"namespace.default.visible = true\n"
		"namespace.default.search.paths = /apex/com.android.runtime/lib64/bionic\n"
		"namespace.default.search.paths += /apex/com.android.art/lib64\n"
		"namespace.default.search.paths += /apex/com.android.i18n/lib64\n"
		"namespace.default.search.paths += /apex/com.android.os.statsd/lib64\n"
		"namespace.default.search.paths += /apex/com.android.tethering/lib64\n"
		"namespace.default.search.paths += /system/lib64\n";
	const char *path = "/image/linkerconfig/ld.config.txt";
	int fd;

	mount_fs("tmpfs", "/image/linkerconfig", "tmpfs",
		 MS_NODEV | MS_NOSUID | MS_NOEXEC, "size=1m,mode=755");
	fd = open(path, O_CREAT | O_EXCL | O_WRONLY | O_CLOEXEC, 0444);
	if (fd < 0 || write(fd, config, sizeof(config) - 1) != sizeof(config) - 1 || close(fd))
		fail(path);
}

#endif

#if defined(PKR110_VM_AUDIO) || defined(PKR110_VM_COMPOSER)
#include "virt_audio.h"
#endif

static void check_apex(void)
{
	static const char *const parts[] = { "runtime", "art", "i18n", "tzdata", "os.statsd", "tethering", "conscrypt" };
#ifdef PKR110_VM_ART
	/* Run the image-free test mode used by AOSP art/tools/run-jdwp-tests.sh. */
	static char *const env[] = {
		"PATH=", "ANDROID_DATA=/data", "ANDROID_ROOT=/system",
		"ANDROID_ART_ROOT=/apex/com.android.art",
		"ANDROID_I18N_ROOT=/apex/com.android.i18n",
		"ANDROID_TZDATA_ROOT=/apex/com.android.tzdata",
		"BOOTCLASSPATH=" CORE_JARS, "DEX2OATBOOTCLASSPATH=" CORE_JARS,
		NULL,
	};
	static char *const args[] = {
		"linker64", "/apex/com.android.art/bin/dalvikvm64",
		"-Xint", "-Xusejit:false", "-Xms16m", "-Xmx96m",
		"-Ximage:/system/non/existent/vogar.art", "-Xnoimage-dex2oat",
		"-Djava.io.tmpdir=/data/tmp",
		"-cp", "/data/probe.dex", "HummerProbe", NULL,
	};
	struct stat st;
	int src, dst;
#endif
	unsigned int count = sizeof(parts) / sizeof(parts[0]);
	unsigned long flags = MS_NOSUID | MS_NOEXEC | MS_NODEV;

	mount_fs("tmpfs", "/image/dev", "tmpfs", MS_NOSUID | MS_NOEXEC, "size=1m,mode=755");
	if (mknod("/image/dev/null", S_IFCHR | 0644, makedev(1, 3)) ||
	    mknod("/image/dev/zero", S_IFCHR | 0644, makedev(1, 5)) ||
	    mknod("/image/dev/random", S_IFCHR | 0644, makedev(1, 8)) ||
	    mknod("/image/dev/urandom", S_IFCHR | 0644, makedev(1, 9)))
		fail("guest /dev");

	mount_fs("tmpfs", VM_VOLATILE, "tmpfs", flags, "size=320m,mode=755");
	mount_fs("tmpfs", "/image/apex", "tmpfs", flags, "size=1m,mode=755");
#ifdef PKR110_VM_ART
	if (mkdir(VM_VOLATILE "/tmp", 0700) || chown(VM_VOLATILE "/tmp", 65534, 65534))
		fail("create guest scratch directory");
	if (mkdir(VM_VOLATILE "/dalvik-cache", 0700) ||
	    chown(VM_VOLATILE "/dalvik-cache", 65534, 65534))
		fail("create guest bytecode directory");
#endif
	for (unsigned int i = 0; i < count; ++i)
		mount_apex(parts[i], i);

#ifdef PKR110_VM_ART
	src = open("/probe.dex", O_RDONLY | O_CLOEXEC);
	dst = open(VM_VOLATILE "/probe.dex", O_CREAT | O_EXCL | O_CLOEXEC | O_WRONLY, 0444);
	if (src < 0 || dst < 0 || fstat(src, &st) || st.st_size <= 0 ||
	    sendfile(dst, src, NULL, st.st_size) != st.st_size || close(dst) || close(src))
		fail("copy probe");
	/* ART reserves a large virtual arena before faulting in its pages. */
	/* https://android.googlesource.com/platform/system/core/+/refs/tags/android-17.0.0_r1/rootdir/init.rc */
	write_setting("/proc/sys/vm/overcommit_memory", "1");
	art_linker();
	image_exec(args, env, -1);
#endif
#if defined(PKR110_VM_AUDIO) || defined(PKR110_VM_COMPOSER)
	check_vendor();
#endif
	while (count) {
		char path[100];

		snprintf(path, sizeof(path), VM_APEX "%s", parts[--count]);
		if (umount(path))
			fail(path);
	}
	if (umount("/image/linkerconfig") || umount("/image/apex") ||
	    umount(VM_VOLATILE) || umount("/image/dev"))
		fail("unmount APEX probe");
}
