/* SPDX-License-Identifier: GPL-2.0-only */
/* Compare the selected target_files artifacts with the mounted read-only vendor image. */
#define COMPOSER_NAME "vendor.qti.hardware.display.composer-service"
#define COMPOSER_BINARY "/vendor/bin/hw/" COMPOSER_NAME

static void match_composer_file(const char *reference, const char *mounted)
{
	unsigned char a[4096], b[4096];
	struct stat saved, actual;
	int ref, input;

	ref = open(reference, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
	input = open(mounted, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
	if (ref < 0 || input < 0 || fstat(ref, &saved) || fstat(input, &actual))
		fail(mounted);
	if (!S_ISREG(saved.st_mode) || !S_ISREG(actual.st_mode) ||
	    !saved.st_size || saved.st_size != actual.st_size) {
		errno = EINVAL;
		fail(mounted);
	}
	for (off_t offset = 0; offset < saved.st_size;) {
		ssize_t bytes = read(ref, a, sizeof(a));

		if (bytes <= 0 || read(input, b, bytes) != bytes || memcmp(a, b, bytes)) {
			errno = EIO;
			fail(mounted);
		}
		offset += bytes;
	}
	if (close(input) || close(ref))
		fail(mounted);
}

static void check_composer(void)
{
	static char *const env[] = { "PATH=", "ANDROID_ROOT=/system", NULL };
	static char *const deps[] = { "linker64", "--list", COMPOSER_BINARY, NULL };

	match_composer_file("/composer.rc", "/image/vendor/etc/init/" COMPOSER_NAME ".rc");
	match_composer_file("/composer.xml", "/image/vendor/etc/vintf/manifest/" COMPOSER_NAME "3_v3.xml");
	match_composer_file("/composer.elf", "/image" COMPOSER_BINARY);
	puts("PKR110_VM composer verified=rc,xml,elf aidl=3");
	image_exec(deps, env, -1);
	puts("PKR110_VM composer dependencies resolved");
}
