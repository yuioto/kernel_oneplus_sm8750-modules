/* SPDX-License-Identifier: GPL-2.0-only */
/* Check raw image bounds before mounting in the VM. */
#ifndef HUMMER_ANDROID_IMAGE_H
#define HUMMER_ANDROID_IMAGE_H

#include <errno.h>
#include <stdint.h>
#include <unistd.h>

static uint16_t get_le16(const unsigned char *p)
{
	return p[0] | ((uint16_t)p[1] << 8);
}

static uint32_t get_le32(const unsigned char *p)
{
	return get_le16(p) | ((uint32_t)get_le16(p + 2) << 16);
}

static const char *android_superblock(const unsigned char *sb, uint64_t bytes)
{
	uint64_t blocks;
	uint32_t shift;
	const char *fs;

	if (bytes < 4096 || bytes % 512)
		return NULL;
	if (get_le32(sb) == 0xe0f5e1e2) {
		const uint32_t features = get_le32(sb + 80);

		if ((features & 8) && get_le16(sb + 86))
			return NULL; /* external blob devices */
		fs = "erofs";
		shift = sb[12];
		blocks = get_le32(sb + 36);
		if (features & 0x80)
			blocks |= (uint64_t)get_le16(sb + 14) << 32;
	} else if (get_le16(sb + 56) == 0xef53) {
		shift = get_le32(sb + 24);
		if (shift > 2)
			return NULL;
		shift += 10;
		fs = "ext4";
		blocks = get_le32(sb + 4);
		if (get_le32(sb + 96) & 0x80)
			blocks |= (uint64_t)get_le32(sb + 336) << 32;
	} else {
		return NULL;
	}
	if (shift < 9 || shift > 12 || !blocks || blocks > bytes >> shift ||
	    (blocks << shift) < 2048)
		return NULL;
	return fs;
}

static const char *android_image(int fd, uint64_t bytes)
{
	unsigned char data[2048];
	size_t done = 0;

	while (done < sizeof(data)) {
		ssize_t n = pread(fd, data + done, sizeof(data) - done, done);

		if (n < 0 && errno == EINTR)
			continue;
		if (n <= 0)
			return NULL;
		done += n;
	}
	if (get_le32(data) == 0xed26ff3a)
		return NULL; /* Android sparse */
	return android_superblock(data + 1024, bytes);
}

#endif
