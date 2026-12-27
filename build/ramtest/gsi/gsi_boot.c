// SPDX-License-Identifier: GPL-2.0-only
/* Offline companion to build/ramtest/check_image.py. No physical Android handoff. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/magic.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/vfs.h>
#include <unistd.h>
#include "../../build/ramtest/android_image.h"

static int inspect(const char *path, int require_ram)
{
	struct stat st;
	struct statfs sfs;
	const char *fs;
	int fd;

	if (lstat(path, &st) || !S_ISREG(st.st_mode)) {
		fputs("Expected a raw image in a regular file\n", stderr);
		return 1;
	}
	fd = open(path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
	if (fd < 0 || fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_size <= 0 ||
	    (require_ram && (fstatfs(fd, &sfs) || sfs.f_type != TMPFS_MAGIC))) {
		if (fd >= 0)
			close(fd);
		fputs("Cannot inspect this image in place\n", stderr);
		return 1;
	}
	fs = android_image(fd, st.st_size);
	close(fd);
	if (!fs) {
		fputs("Expected a complete raw EROFS or ext4 image\n", stderr);
		return 1;
	}
	printf("gsi_boot image header OK, fs=%s bytes=%lld (inspection only)\n",
	       fs, (long long)st.st_size);
	return 0;
}

static int selftest(void)
{
	unsigned char ext[1024] = { [4] = 2, [24] = 2, [56] = 0x53, [57] = 0xef };
	unsigned char ero[1024] = {
		0xe2, 0xe1, 0xf5, 0xe0, [12] = 12, [36] = 2,
	};

	if (!android_superblock(ext, 8192) || !android_superblock(ero, 8192) ||
	    android_superblock(ext, 4096) || android_superblock(ero, 4096) ||
	    android_superblock(ext, 8193))
		return 1;
	ext[96] = ero[80] = 0x80;
	ext[336] = ero[14] = 1;
	if (android_superblock(ext, 8192) || android_superblock(ero, 8192))
		return 1;
	ext[336] = ero[14] = 0;
	ext[24] = ero[12] = 255;
	if (android_superblock(ext, 8192) || android_superblock(ero, 8192))
		return 1;
	ero[12] = 12;
	ero[80] = 8;
	ero[86] = 1;
	if (android_superblock(ero, 8192))
		return 1;
	puts("gsi_boot selftest OK (image bounds and formats, no Android handoff)");
	return 0;
}

int main(int argc, char **argv)
{
	umask(022);
	if (argc == 2 && !strcmp(argv[1], "--selftest"))
		return selftest();
	if (argc == 2 && !strcmp(argv[1], "--prep-only"))
		return inspect("/mnt/gsi_ram/system.img", 1);
	if (argc == 3 && !strcmp(argv[1], "--inspect"))
		return inspect(argv[2], 0);
	fputs("Stock vendor/odm share persistent hardware with the daily OS.\n"
	      "Only --selftest, --inspect FILE and --prep-only are supported.\n"
	      "Use boot_gsi_ram.py --vm IMAGE on the host for an isolated boot check.\n",
	      stderr);
	return 2;
}
