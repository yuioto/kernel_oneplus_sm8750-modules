/* SPDX-License-Identifier: GPL-2.0-only */
/* Only signed, bounded modules from the board catalog are accepted. */
#include <elf.h>
#include <poll.h>
#include <stdarg.h>
#include <sys/mman.h>
#include <termios.h>

static long long usb_deadline, next_check;

static bool within_limits(void)
{
	long long now = now_ms();

	if (now >= usb_deadline)
		return false;
	if (now >= next_check) {
		if (has_storage() || max_temperature() >= 90000)
			return false;
		next_check = now + 400;
	}
	return true;
}

static int usb_open(void)
{
	char dev[32];
	unsigned int maj, min;
	struct termios t;

	if (read_text("/sys/class/tty/ttyGS0/dev", dev, sizeof(dev)) ||
	    sscanf(dev, "%u:%u", &maj, &min) != 2 ||
	    mknod("/dev/ttyGS0", S_IFCHR | 0600, makedev(maj, min)))
		return -1;
	int fd = open("/dev/ttyGS0", O_RDWR | O_NOCTTY | O_CLOEXEC | O_NONBLOCK);
	if (fd < 0)
		return -1;
	if (tcgetattr(fd, &t))
		goto fail;
	cfmakeraw(&t);
	t.c_cflag |= CLOCAL | CREAD;
	if (!tcsetattr(fd, TCSANOW, &t))
		return fd;
fail:
	close(fd);
	return -1;
}

static bool usb_io(int fd, void *buffer, size_t size, bool send)
{
	struct pollfd p = { .fd = fd, .events = send ? POLLOUT : POLLIN };
	unsigned char *ptr = buffer;

	while (size && within_limits()) {
		int r = poll(&p, 1, 200);

		if (!r || (r < 0 && errno == EINTR))
			continue;
		if (r < 0 || (p.revents & (POLLERR | POLLHUP | POLLNVAL)))
			return false;
		ssize_t n = send ? write(fd, ptr, size) : read(fd, ptr, size);
		if (n < 0 && (errno == EINTR || errno == EAGAIN))
			continue;
		if (n <= 0)
			return false;
		size -= n;
		ptr += n;
	}
	return !size;
}

static bool request(int fd, const char *expected)
{
	char buf[48];
	size_t size = strlen(expected);

	return size < sizeof(buf) && usb_io(fd, buf, size, false) && !memcmp(buf, expected, size);
}

static bool __attribute__((format(printf, 2, 3))) report(int fd, const char *fmt, ...)
{
	va_list args;
	char buf[192];
	va_start(args, fmt);
	int n = vsnprintf(buf, sizeof(buf), fmt, args);
	va_end(args);
	return n > 0 && (size_t)n < sizeof(buf) && usb_io(fd, buf, n, true);
}

/* The manifest fixes order, sizes and hashes. Each .ko also has a detached signature. */
#define HEAD_BYTES 38
#define ITEM_BYTES 37
#define MAX_BATCH COUNT(approved)

struct usb_module {
	const char *name;
	uint32_t size;
	unsigned char sha[32];
};

static mbedtls_rsa_context verifier;

static bool setup_verifier(void)
{
	static const unsigned char exponent[] = { 1, 0, 1 };

	mbedtls_rsa_init(&verifier);
	return !mbedtls_rsa_import_raw(&verifier, modulus, sizeof(modulus), NULL, 0,
				       NULL, 0, NULL, 0, exponent, sizeof(exponent)) &&
		!mbedtls_rsa_complete(&verifier) && !mbedtls_rsa_check_pubkey(&verifier) &&
		mbedtls_rsa_get_len(&verifier) == SIGNATURE_BYTES &&
		!mbedtls_rsa_set_padding(&verifier, MBEDTLS_RSA_PKCS_V21, MBEDTLS_MD_SHA256);
}

static bool valid_signature(const unsigned char *hash, const unsigned char *signature)
{
	return !mbedtls_rsa_rsassa_pss_verify_ext(&verifier, MBEDTLS_MD_SHA256, 32, hash,
						  MBEDTLS_MD_SHA256, 32, signature);
}

static bool modinfo_matches(const char *data, size_t size, const char *name)
{
	int magic = 0, id = 0;

	while (size) {
		size_t n = strnlen(data, size);

		if (n == size)
			return false;
		if (!strncmp(data, "name=", 5)) {
			if (strcmp(data + 5, name))
				return false;
			id++;
		}
		if (!strncmp(data, "vermagic=", 9)) {
			if (strcmp(data + 9, RAM_VERMAGIC))
				return false;
			magic++;
		}
		data += n + 1;
		size -= n + 1;
	}
	return id == 1 && magic == 1;
}

static bool layout_matches(const unsigned char *data, size_t size)
{
	int found = 0;

	if (size % 64)
		return false;
	for (size_t i = 0; i < size; i += 64) {
		uint64_t crc;

		if (memcmp(data + i + 8, "module_layout", sizeof("module_layout")))
			continue;
		memcpy(&crc, data + i, sizeof(crc));
		if (crc != LAYOUT_CRC)
			return false;
		found++;
	}
	return found == 1;
}

static bool section_ok(const Elf64_Shdr *s, size_t len)
{
	return s->sh_type == SHT_PROGBITS && s->sh_offset <= len &&
		s->sh_size <= len - s->sh_offset;
}

static bool compatible(const unsigned char *data, size_t len, const char *name)
{
	const Elf64_Ehdr *h = (const Elf64_Ehdr *)data;
	int info = 0, versions = 0;

	if (len < sizeof(*h) || memcmp(h->e_ident, "\177ELF\2\1\1", 7) ||
	    h->e_machine != EM_AARCH64 || h->e_type != ET_REL ||
	    h->e_ehsize != sizeof(*h) || h->e_shentsize != sizeof(Elf64_Shdr) ||
	    !h->e_shstrndx || h->e_shstrndx >= h->e_shnum ||
	    h->e_shoff > len || h->e_shoff % _Alignof(Elf64_Shdr) ||
	    h->e_shnum > (len - h->e_shoff) / sizeof(Elf64_Shdr))
		return false;
	const Elf64_Shdr *sections = (const Elf64_Shdr *)(data + h->e_shoff);
	const Elf64_Shdr *strings = &sections[h->e_shstrndx];
	if (strings->sh_type != SHT_STRTAB || strings->sh_offset > len ||
	    strings->sh_size > len - strings->sh_offset)
		return false;
	for (size_t i = 1; i < h->e_shnum; i++) {
		const Elf64_Shdr *s = &sections[i];
		if (s->sh_name >= strings->sh_size)
			return false;
		const char *label = (const char *)data + strings->sh_offset + s->sh_name;
		if (!memchr(label, 0, strings->sh_size - s->sh_name))
			return false;
		if (!strcmp(label, ".modinfo")) {
			if (!section_ok(s, len) || !modinfo_matches((const char *)data + s->sh_offset,
								 s->sh_size, name))
				return false;
			info++;
		} else if (!strcmp(label, "__versions")) {
			if (!section_ok(s, len) || !layout_matches(data + s->sh_offset, s->sh_size))
				return false;
			versions++;
		}
	}
	return info == 1 && versions == 1;
}

static int receive_one(int serial, const struct usb_module *item)
{
	const size_t size = item->size;
	unsigned char hash[32], signature[SIGNATURE_BYTES];
	if (!usb_io(serial, signature, sizeof(signature), false))
		return -1;
	int fd = memfd_create(item->name, MFD_CLOEXEC | MFD_ALLOW_SEALING);
	if (fd < 0)
		return -1;
	if (ftruncate(fd, size))
		goto fail;
	void *data = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
	if (data == MAP_FAILED)
		goto fail;
	bool valid = usb_io(serial, data, size, false) &&
		!mbedtls_sha256(data, size, hash, 0) && !memcmp(hash, item->sha, sizeof(hash)) &&
		valid_signature(hash, signature) && compatible(data, size, item->name);
	if (munmap(data, size) || !valid ||
	    fcntl(fd, F_ADD_SEALS, F_SEAL_WRITE | F_SEAL_GROW | F_SEAL_SHRINK | F_SEAL_SEAL))
		goto fail;
	return fd;
fail:
	close(fd);
	return -1;
}

#define PEACH DEVICES "b0000000.qcom,cnss-peach"
#define WLAN_NODE PEACH "/of_node"

static bool radio_board(void)
{
	char buf[40];

	return !read_text(WLAN_NODE "/compatible", buf, sizeof(buf)) &&
	       !strcmp(buf, "qcom,cnss-peach") &&
	       !access(WLAN_NODE "/qcom,wlan-cbc-enabled", F_OK) &&
	       access(WLAN_NODE "/nvmem-cells", F_OK) && errno == ENOENT;
}

#define BT_NODE DEVICES "soc:bt_peach"

static bool bt_failure(int serial)
{
	char source[81] = "none", line[256], stage[33] = "unknown";
	bool deferred = false;
	int error = 0;
	bool waiting = !read_text(BT_NODE "/waiting_for_supplier", line, sizeof(line)) &&
		       !strcmp(line, "1");
	DIR *dir = opendir(BT_NODE);

	if (dir) {
		struct dirent *e;

		while ((e = readdir(dir))) {
			if (strncmp(e->d_name, "supplier:", 9))
				continue;
			char path[384];
			snprintf(path, sizeof(path), BT_NODE "/%s/status", e->d_name);
			if (read_text(path, line, sizeof(line)) || !strcmp(line, "active") ||
			    !strcmp(line, "available"))
				continue;
			const char *s = e->d_name + 9;
			if (strlen(s) > 80 || !*s ||
			    s[strspn(s, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._:+,-")])
				continue;
			strcpy(source, s);
			break;
		}
		closedir(dir);
	}
	if (!mount("debugfs", "/sys/kernel/debug", "debugfs",
		   MS_RDONLY | MS_NOSUID | MS_NODEV | MS_NOEXEC, NULL)) {
		FILE *f = fopen("/sys/kernel/debug/devices_deferred", "re");
		if (f) {
			while (fgets(line, sizeof(line), f))
				if (!strncmp(line, "soc:bt_peach\t", 13))
					deferred = true;
			fclose(f);
		}
		umount("/sys/kernel/debug");
	}

	int fd = open("/dev/kmsg", O_RDONLY | O_NONBLOCK | O_CLOEXEC);
	if (fd >= 0) {
		char record[4096];
		for (int i = 0; i < 12000 && within_limits(); i++) {
			ssize_t n = read(fd, record, sizeof(record) - 1);

			if (n < 0 && (errno == EPIPE || errno == EINVAL))
				continue;
			if (n <= 0)
				break;
			record[n] = 0;
			const char *s = strstr(record, "bt_power soc:bt_peach: ");
			if (!s)
				continue;
			const char *tag = strstr(s, "probe stage ");
			if (tag && sscanf(tag, "probe stage %32[a-z_] error %d", stage, &error) == 2)
				continue;
			if (!error && (tag = strstr(s, "with error ")))
				sscanf(tag, "with error %d", &error);
		}
		close(fd);
	}
	return report(serial, "BT node=%d driver=%d waiting=%d deferred=%d source=%s stage=%s err=%d\n",
		      !access(BT_NODE, F_OK), !access("/sys/bus/platform/drivers/bt_power", F_OK),
		      waiting, deferred, source, stage, error);
}

static bool radio_status(int serial, bool want_bt)
{
	for (int i = 0; want_bt && i < 15 && access(BT_NODE "/driver", F_OK) && within_limits(); i++)
		usleep(50000);
	bool bound = !access(BT_NODE "/driver", F_OK);
	return report(serial, "BUS uart=%d bt=%d rc=%d cnss=%d pci=%d wlan=%d\n",
		      !access("/sys/class/tty/ttyHS0/dev", F_OK), bound,
		      !access(DEVICES "1c00000.pcie/driver", F_OK),
		      !access(PEACH "/driver", F_OK),
		      !access("/sys/bus/pci/drivers/cnss_pci/0000:01:00.0/driver", F_OK),
		      !access("/sys/class/wlan/wlan/dev", F_OK)) &&
	       (!want_bt || bound || bt_failure(serial));
}

static bool load_batch(int serial, const int *files, const struct usb_module *batch, size_t count, bool radio)
{
	unsigned int ok = 0;
	bool want_bt = false;
	char path[160], buf[48];

	for (size_t i = 0; i < count; i++) {
		next_check = 0;
		want_bt |= !strcmp(batch[i].name, "btpower");
		if (!within_limits())
			return false;
		long long start = now_ms();
		int err = syscall(SYS_finit_module, files[i], "", 0) ? errno : 0;
		snprintf(path, sizeof(path), "/sys/module/%s/initstate", batch[i].name);
		bool live = !read_text(path, buf, sizeof(buf)) && !strcmp(buf, "live");
		ok += !err && live;
		dprintf(kmsg, "<5>HUMMER-SMOKE RAM %s %d %d\n", batch[i].name, err, live);
		if (!report(serial, "LIVE %zu %s errno=%d live=%d ms=%lld\n", i, batch[i].name,
			    err, live, now_ms() - start))
			return false;
	}
	bool project = !read_text("/proc/oplusVersion/prjName", buf, sizeof(buf)) &&
		       !strcmp(buf, "24811");
	bool ipc = !access(DEVICES "soc:ipclite/driver", F_OK) || !access(DEVICES "ipclite/driver", F_OK);
	if (radio && !radio_status(serial, want_bt))
		return false;
	return report(serial, "DONE " SMOKE_ID " %u disk=%d temp=%d project=%d ipc=%d\n",
		      ok, has_storage(), max_temperature(), project, ipc) &&
	       request(serial, "ACK/" SMOKE_ID "\n") && ok == count;
}

static size_t manifest(int serial, struct usb_module *batch, bool *radio)
{
	unsigned char buf[HEAD_BYTES + MAX_BATCH * ITEM_BYTES];
	unsigned char hash[32], signature[SIGNATURE_BYTES], seen[32] = {};
	size_t total = 0;
	int last = -1;

	if (!usb_io(serial, buf, HEAD_BYTES, false) || memcmp(buf, "H73S\1", 5) ||
	    memcmp(buf + 5, context, sizeof(context)))
		return 0;
	size_t count = buf[HEAD_BYTES - 1];
	if (!count || count > MAX_BATCH ||
	    !usb_io(serial, buf + HEAD_BYTES, count * ITEM_BYTES, false) ||
	    !usb_io(serial, signature, sizeof(signature), false) ||
	    mbedtls_sha256(buf, HEAD_BYTES + count * ITEM_BYTES, hash, 0) ||
	    !valid_signature(hash, signature))
		return 0;

	for (size_t i = 0; i < count; i++) {
		const unsigned char *row = buf + HEAD_BYTES + i * ITEM_BYTES;
		int id = row[0];

		if (id <= last || (size_t)id >= MAX_BATCH)
			return 0;
		const struct approved *entry = &approved[id];
		last = id;
		for (size_t j = 0; j < sizeof(seen); j++)
			if (entry->deps[j] & ~seen[j])
				return 0;
		seen[id / 8] |= 1U << (id % 8);
		batch[i].name = entry->name;
		memcpy(&batch[i].size, row + 1, 4);
		memcpy(batch[i].sha, row + 5, 32);
		if (!batch[i].size || batch[i].size > RAM_LIMIT ||
		    batch[i].size > RAM_TOTAL - total ||
		    (entry->pinned && memcmp(entry->sha, batch[i].sha, 32)))
			return 0;
		total += batch[i].size;
		*radio |= entry->radio;
	}
	return count;
}

static bool receive_batch(int serial)
{
	int files[MAX_BATCH];
	struct usb_module batch[MAX_BATCH];
	size_t received = 0;
	bool ok = false, radio = false;

	usb_deadline = now_ms() + 8000;
	if (!request(serial, "H73/" SMOKE_ID "/s\n"))
		return false;
	if (!setup_verifier())
		goto out;
	size_t count = manifest(serial, batch, &radio);
	if (!count || (radio && !radio_board())) {
		report(serial, "REJECT manifest\n");
		goto out;
	}
	usb_deadline = now_ms() + 35000;
	if (!report(serial, "READY " SMOKE_ID " %zu\n", count))
		goto out;
	for (size_t i = 0; i < count; i++) {
		int fd = receive_one(serial, &batch[i]);
		if (fd < 0) {
			report(serial, "REJECT %zu\n", i);
			goto out;
		}
		files[received++] = fd;
		if (!report(serial, "VERIFIED %zu %s %u\n", i, batch[i].name, batch[i].size))
			goto out;
	}
	if (request(serial, "LOAD/" SMOKE_ID "\n"))
		ok = load_batch(serial, files, batch, count, radio);
out:
	while (received)
		close(files[--received]);
	mbedtls_rsa_free(&verifier);
	return ok;
}
