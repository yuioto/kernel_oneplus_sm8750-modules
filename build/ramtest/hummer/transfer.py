# SPDX-License-Identifier: GPL-2.0-only
"""USB ACM transport for signed Hummer RAM tests."""
import fcntl
import os
import re
import select
import stat
import termios
import time
import tty
from pathlib import Path

import verify_dist
from ramtest.hummer import ram_sign

require = verify_dist.require


def flags(out):
    require(os.environ.get("MBEDTLS_ROOT"), "set MBEDTLS_ROOT to the Mbed TLS source directory")
    lib = Path(os.environ["MBEDTLS_ROOT"]).resolve(strict=True)
    sources = [lib / "library" / (name + ".c") for name in
               ("rsa", "rsa_alt_helpers", "md", "sha256", "bignum_core", "bignum",
                "constant_time", "oid", "platform_util")]
    require(all(p.is_file() for p in sources), "incomplete Mbed TLS source")
    return ("-I", str(out), "-I", str(Path(__file__).resolve().parent),
            "-I", str(lib / "include"), "-ffunction-sections", "-fdata-sections",
            "-Wl,--gc-sections", '-DMBEDTLS_CONFIG_FILE="ram_crypto.h"', *map(str, sources))


def serial(port, key):
    usb = port.resolve(strict=True)

    def valid():
        return all((usb / attribute).read_text().strip() == expect
                   for attribute, expect in (("idVendor", "1d6b"), ("idProduct", "0104"),
                                              ("serial", "H73-" + key)))
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        require(valid(), "USB identity changed")
        nodes = [x for x in Path("/sys/class/tty").glob("ttyACM[0-9]*")
                 if usb in x.resolve().parents]
        require(len(nodes) <= 1, "ambiguous USB UART")
        if nodes:
            node = nodes[0]
            major, minor = (int(n) for n in (node / "dev").read_text().split(":"))
            try:
                fd = os.open("/dev/" + node.name, os.O_RDWR | os.O_NONBLOCK | os.O_NOCTTY |
                             os.O_CLOEXEC | os.O_NOFOLLOW)
            except (FileNotFoundError, PermissionError):
                time.sleep(.04)
                continue
            try:
                st = os.fstat(fd)
                require(stat.S_ISCHR(st.st_mode) and st.st_rdev == os.makedev(major, minor)
                        and usb in node.resolve().parents and valid(), "unexpected USB UART")
                fcntl.ioctl(fd, termios.TIOCEXCL)
                tty.setraw(fd, termios.TCSANOW)
                print("Using", node.name, "on the verified USB port", flush=True)
                return fd
            except BaseException:
                os.close(fd)
                raise
        time.sleep(.04)
    raise ValueError("no diagnostic ACM port")


class Channel:
    def __init__(self, fd, seconds):
        self.fd = fd
        self.deadline = time.monotonic() + seconds
        self.buf = bytearray()

    def wait(self, reading):
        left = self.deadline - time.monotonic()
        require(left > 0, "USB deadline expired")
        r, w, _ = select.select([self.fd] if reading else [], [] if reading else [self.fd],
                                [], left)
        require(r or w, "USB timeout")

    def send(self, data):
        rest = memoryview(data)
        while rest:
            self.wait(False)
            try:
                n = os.write(self.fd, rest[:65536])
            except BlockingIOError:
                continue
            require(n > 0, "USB connection closed")
            rest = rest[n:]

    def line(self):
        while b"\n" not in self.buf:
            require(len(self.buf) < 192, "oversized diagnostic line")
            self.wait(True)
            try:
                chunk = os.read(self.fd, 192)
            except BlockingIOError:
                continue
            require(chunk, "USB device disconnected")
            self.buf.extend(chunk)
        line, _, self.buf = self.buf.partition(b"\n")
        require(0 < len(line) < 192 and all(32 <= ch < 127 for ch in line),
                "invalid diagnostic text")
        text = line.decode("ascii")
        print("USB", text, flush=True)
        return text

    def expect(self, text):
        require(self.line() == text, "unexpected USB response")


def exchange(link, key, batch):
    start = time.monotonic()
    entries = batch.entries
    names = {n for n, _, _ in entries}
    link.send(f"H73/{key}/s\n".encode())
    link.send(batch.manifest)
    link.expect(f"READY {key} {len(entries)}")
    for i, (name, signature, data) in enumerate(entries):
        link.send(signature)
        link.send(data)
        link.expect(f"VERIFIED {i} {name} {len(data)}")
    print(f"Received by RAM probe: {sum(len(d) for _, _, d in entries)} bytes "
          f"in {time.monotonic()-start:.3f}s", flush=True)
    link.send(f"LOAD/{key}\n".encode())
    failures = []
    for i, (name, _, _) in enumerate(entries):
        record = link.line()
        match = re.fullmatch(rf"LIVE {i} {name} errno=(\d+) live=([01]) ms=(\d+)", record)
        require(match, "unexpected module status")
        if match.groups()[:2] != ("0", "1"):
            failures.append(name)
    missing = []
    if names & ram_sign.RADIO:
        status = link.line()
        flags = ("uart", "bt", "rc", "cnss", "pci", "wlan")
        radio = re.fullmatch("BUS" + "".join(f" {n}=([01])" for n in flags), status)
        require(radio, "missing wireless status")
        targets = ("msm_geni_serial", "btpower", "pci_msm_drv", "cnss2", "cnss2", "qca_cld3_peach_v2")
        missing = [k for k, n, state in zip(flags, targets, radio.groups())
                   if n in names and state != "1"]
        if "bt" in missing:
            require(re.fullmatch(r"BT node=[01] driver=[01] waiting=[01] deferred=[01] "
                                 r"source=[a-zA-Z0-9._:+,-]{1,80} stage=[a-zA-Z0-9_-]{1,32} err=-?\d+",
                                 link.line()), "invalid Bluetooth diagnostic")
    final = link.line()
    match = re.fullmatch(rf"DONE {key} (\d+) disk=0 temp=(-?\d+) project=([01]) ipc=([01])",
                         final)
    require(match and int(match[1]) == len(entries) - len(failures) and
            -1 <= int(match[2]) < 90000, "invalid final diagnostic state")
    link.send(f"ACK/{key}\n".encode())
    require(not failures, f"streamed module failures: {failures}")
    require(not missing, f"incomplete wireless binding: {missing}")
    require(("oplus_project" not in names or match[3] == "1") and
            ("ipclite" not in names or match[4] == "1"), "board or IPC probe incomplete")
    return final
