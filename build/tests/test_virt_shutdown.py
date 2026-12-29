# SPDX-License-Identifier: GPL-2.0-only
"""Keep the QEMU shutdown syscall behind the guest identity checks."""
import re
import unittest
from pathlib import Path

from test_charging import check

BASE = Path(__file__).resolve().parents[1] / "ramtest"

STUBS = r"""
#include <assert.h>
#include <errno.h>
#include <setjmp.h>
#include <stdbool.h>
#include <stdio.h>
#ifndef IMAGE
#include <stdnoreturn.h>
#endif
#include <string.h>
#include <sys/utsname.h>
static int fault, calls, child;
static jmp_buf done;
#define getpid() ((fault == 1 || child) ? 23 : 1)
#define sysconf(what) (fault == 2 ? 16384 : 4096)
#define uname(u) (strcpy((u)->machine, "aarch64"), strcpy((u)->release, "test"), 0)
#define mount(...) (fault == 3)
#define open(...) 1
#define close(fd) ((void)(fd))
#define access(...) (fault == 5)
#define _exit(code) longjmp(done, code)
#define syscall(...) ((void)++calls)
static int identity(char *buf)
{
    const char *name = fault == 4 ? "other" : "linux,dummy-virt";
    strcpy(buf, name);
    return (int)strlen(name) + 1;
}
#define read(fd,buf,len) identity(buf)
#define read_one(name,buf,len) identity(buf)
"""

CASES = r"""
int main(void)
{
    for (fault = LAST; fault >= 0; fault -= STEP) {
        calls = 0;
        if (!setjmp(done)) {
            verify_machine();
            shutdown_guest();
        }
        printf("case=%d shutdown=%d\n", fault, calls);
        assert(calls == (fault == 0));
    }
    child = 1;
    calls = 0;
    if (!setjmp(done))
        shutdown_guest();
    assert(!calls);
    puts("child shutdown=0");
    return 0;
}
"""


def source(name, functions):
    text = (BASE / name).read_text()
    chunks = [STUBS, re.search(r"^static bool in_guest;$", text, re.MULTILINE)[0]]
    for fn in functions:
        match = re.search(r"^static [^\n]+ " + fn + r"\([^{;]*\{.*?^\}", text, re.MULTILINE | re.DOTALL)
        if not match:
            raise ValueError(fn)
        chunks.append(match[0])
    return "\n".join(chunks)


class VirtShutdownTests(unittest.TestCase):
    def test_early_exit(self):
        for name, last in (("virt_cpufreq.c", 4), ("virt_eusb_init.c", 5)):
            with self.subTest(name=name):
                body = source(name, ("stop", "guest_check"))
                check(body + '\n#define shutdown_guest() stop(NULL)\n' + CASES,
                      "-Dverify_machine=guest_check", "-DSTEP=1", f"-DLAST={last}")

    def test_image_machine(self):
        body = source("virt_init.c", ("poweroff", "fail", "check_virt"))
        check(body + CASES, "-DIMAGE", "-Dverify_machine=check_virt", "-Dshutdown_guest=poweroff",
              "-DLAST=4", "-DSTEP=4")


if __name__ == "__main__":
    unittest.main()
