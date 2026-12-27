// SPDX-License-Identifier: GPL-2.0-only
/* Resolve entry points in the guest. Do not register any services. */
#include <dlfcn.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

struct plugin {
	const char *library;
	const char *method;
};

#include "interfaces.h"

static int match_manifest(void)
{
	unsigned char data[sizeof(manifest) + 1];
	int fd = open("/vendor/etc/audio/vendor_audio_interfaces.xml",
		      O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
	ssize_t n;

	if (fd < 0)
		return 0;
	n = read(fd, data, sizeof(data));
	close(fd);
	return n == sizeof(manifest) && !memcmp(data, manifest, sizeof(manifest));
}

static const char *filename(const char *path)
{
	const char *slash = strrchr(path, '/');

	return slash ? slash + 1 : path;
}

static int check_sounddose(void *handle, const char *lib)
{
	static const char *const consumers[] = {
		"libaudiocorehal.qti.so", "libaudiocorehal.default.so",
		"android.hardware.bluetooth.audio_sw.so", "libaudiobinauralrecord.so",
		"libvirtualaudio.so",
	};
	static const char *const symbols[] = {
		"_ZN7android11audio_utils12MelProcessorC1Ejj14audio_format_tRKNS_2spINS1_11MelCallbackEEEifm",
		"_ZN7android11audio_utils12MelProcessor7processEPKvm",
		"_ZN7android11audio_utils12MelProcessor17updateAudioFormatEjj14audio_format_t",
		"_ZN7android11audio_utils12MelProcessor22setOutputRs2UpperBoundEf",
	};

	for (size_t i = 0; i < sizeof(consumers) / sizeof(consumers[0]); i++) {
		if (strcmp(filename(lib), consumers[i]))
			continue;
		for (size_t j = 0; j < sizeof(symbols) / sizeof(symbols[0]); j++) {
			void *entry = dlsym(handle, symbols[j]);
			Dl_info info;

			if (!entry || !dladdr(entry, &info) || !info.dli_fname ||
			    strcmp(filename(info.dli_fname), "libaudioutils_hummer.so")) {
				fprintf(stderr, "unexpected MelProcessor provider for %s (%zu)\n",
					lib, j);
				return 1;
			}
		}
		printf("PKR110_VM SoundDose=%s provider=libaudioutils_hummer.so\n", lib);
		break;
	}
	return 0;
}

static int resolve(const struct plugin *plugin)
{
	const char *lib = plugin->library, *method = plugin->method;
	void *handle = dlopen(lib, RTLD_NOW | RTLD_LOCAL);
	void *entry;
	Dl_info info;

	if (!handle) {
		fprintf(stderr, "dlopen %s: %s\n", lib, dlerror());
		return 1;
	}
	if (!method)
		return 0;
	entry = dlsym(handle, method);
	if (!entry) {
		fprintf(stderr, "dlsym %s %s: %s\n", lib, method, dlerror());
		return 1;
	}
	if (!dladdr(entry, &info) || !info.dli_fname ||
	    strcmp(filename(info.dli_fname), filename(lib))) {
		fprintf(stderr, "unexpected provider of %s in %s\n", method, lib);
		return 1;
	}
	printf("PKR110_VM audio=%s entry=%s\n", lib, method);
	return check_sounddose(handle, lib);
}

int main(void)
{
	const struct plugin oprec = { "/odm/lib64/liboprec_audrec.so", NULL };
	size_t count = sizeof(plugins) / sizeof(plugins[0]);
	int errors = 0;

	setvbuf(stdout, NULL, _IONBF, 0);
	if (getuid() != 65534 || geteuid() != 65534 || !match_manifest()) {
		fprintf(stderr, "unexpected guest uid or audio XML mismatch\n");
		_exit(1);
	}
	for (size_t i = 0; i < count; ++i)
		errors += resolve(&plugins[i]);
	errors += resolve(&oprec);
	if (errors)
		_exit(1);
	printf("PKR110_VM audio uid=%d plugins=%zu oprec=ok\n", getuid(), count);
	_exit(0);
}
