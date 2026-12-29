// SPDX-License-Identifier: GPL-2.0-only
/* Exercise the same receiver over dummy_hcd, entirely on QEMU virt. */
#define main smoke_main
#include "smoke_init.c"
#undef main

static int open_test_node(const char *sys, const char *name, bool serial)
{
	char dev[40];
	unsigned int maj, min;
	struct termios t;
	int fd;

	for (int i = 0; i < 400; ++i) {
		if (!read_text(sys, dev, sizeof(dev)))
			break;
		usleep(10000);
	}
	if (sscanf(dev, "%u:%u", &maj, &min) != 2 ||
	    mknod(name, S_IFCHR | 0600, makedev(maj, min)))
		return -1;
	fd = open(name, O_RDWR | O_NOCTTY | O_CLOEXEC | O_NONBLOCK);
	if (fd < 0 || !serial)
		return fd;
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

static void bridge(void)
{
	int port = open_test_node("/sys/class/virtio-ports/vport0p1/dev", "/dev/vport", false);
	int acm = open_test_node("/sys/class/tty/ttyACM0/dev", "/dev/ttyACM0", true);
	struct pollfd f[2] = { { .fd = port, .events = POLLIN }, { .fd = acm, .events = POLLIN } };
	char ready[] = "BRIDGE\n";
	char data[8192];

	if (port < 0 || acm < 0)
		_exit(1);
	usb_deadline = now_ms() + 40000;
	if (!usb_io(port, ready, sizeof(ready) - 1, true))
		_exit(2);
	while (within_limits()) {
		if (poll(f, 2, 500) < 0)
			_exit(3);
		for (int i = 0; i < 2; ++i) {
			ssize_t n;

			if (!f[i].revents)
				continue;
			n = read(f[i].fd, data, sizeof(data));
			if (n < 0 && (errno == EAGAIN || errno == EINTR))
				continue;
			if (n <= 0 || !usb_io(f[1 - i].fd, data, n, true))
				_exit(4);
		}
	}
	_exit(5);
}

static bool vm_controller(void)
{
	static const char *const support[] = {
		"dummy_hcd", "cdc-acm", "virtio_pci_modern_dev",
		"virtio_pci_legacy_dev", "virtio_pci", "virtio_console"
	};
	int first = 0, error = 0;

	if (load_modules(&first, &error) != COUNT(modules))
		return false;
	for (size_t i = 0; i < COUNT(support); i++) {
		char path[96];
		int fd, ret;

		snprintf(path, sizeof(path), "/vm/%s.ko", support[i]);
		fd = open(path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
		if (fd < 0)
			return false;
		ret = syscall(SYS_finit_module, fd, "", 0);
		close(fd);
		if (ret) {
			log_line(path);
			return false;
		}
	}
	return !access("/sys/class/udc/dummy_udc.0", F_OK) && !has_storage();
}

static void run_guest(void)
{
	int serial;
	pid_t child;
	bool success;

	if (!vm_controller() || create_label("PKR110 VM " SMOKE_ID, "virtual USB"))
		return;
	serial = usb_open();
	if (serial < 0 || set_attr(G "/UDC", "dummy_udc.0"))
		return;
	child = fork();
	if (!child) {
		close(serial);
		bridge();
		_exit(6);
	}
	if (child < 0)
		return;
	success = receive_batch(serial);
	log_line(success ? "VM USB complete" : "VM USB rejected");
	usleep(300000);
	close(serial);
	set_attr(G "/UDC", "\n");
}

int main(void)
{
	char model[64];
	struct utsname kernel;
	const unsigned long flags = MS_NOSUID | MS_NODEV | MS_NOEXEC;

	if (getpid() != 1 || mount("sysfs", "/sys", "sysfs", flags, NULL) ||
	    read_text("/sys/firmware/devicetree/base/model", model, sizeof(model)) ||
	    strcmp(model, "linux,dummy-virt") || mount("proc", "/proc", "proc", flags, NULL) ||
	    mount("configfs", "/sys/kernel/config", "configfs", flags, NULL) ||
	    uname(&kernel) || strcmp(kernel.release, SMOKE_RELEASE) ||
	    sysconf(_SC_PAGESIZE) != 4096 || has_storage())
		return 1;
	kmsg = open("/dev/kmsg", O_WRONLY | O_NONBLOCK | O_CLOEXEC);
	log_line("VM USB " SMOKE_ID);
	run_guest();
	log_line("VM restart");
	syscall(SYS_reboot, LINUX_REBOOT_MAGIC1, LINUX_REBOOT_MAGIC2, LINUX_REBOOT_CMD_RESTART, NULL);
	return 2;
}
