# SPDX-License-Identifier: GPL-2.0-only
"""Check isolated Binder lifecycle selection and control-word parsing."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ramtest import check_image

PRELUDE = r"""
#include <assert.h>
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <linux/android/binder.h>
"""
CASES = r"""
int main(void) {
    uint32_t words[] = {BR_NOOP, BR_SPAWN_LOOPER, BR_TRANSACTION_COMPLETE, BR_DEAD_REPLY, BR_NOOP};
    const uint32_t wrong[] = {BR_ERROR, BR_REPLY, BR_TRANSACTION, BR_FAILED_REPLY, BR_DEAD_BINDER,
                              BR_DEAD_REPLY};
    unsigned char unaligned[sizeof(words) + 1];
    unsigned char *input = unaligned + 1;

    memcpy(input, words, sizeof(words));
    assert(dead_reply_status(input, 0) < 0);
    assert(dead_reply_status(input, 3 * sizeof(uint32_t)) == 0);
    assert(dead_reply_status(input, 4 * sizeof(uint32_t)) == 1);
    assert(dead_reply_status(input, sizeof(words)) == 1);
    for (size_t size = 1; size < sizeof(words); ++size)
        if (size % sizeof(uint32_t)) assert(dead_reply_status(input, size) < 0);
    for (size_t i = 0; i < sizeof(wrong) / sizeof(wrong[0]); ++i) {
        words[4] = wrong[i];
        memcpy(input, words, sizeof(words));
        assert(dead_reply_status(input, sizeof(words)) < 0);
    }
}
"""


class BinderLifecycleTests(unittest.TestCase):
    def test_control_words(self):
        source = (check_image.BASE / "virt_binder_lifecycle.h").read_text()
        start = source.index("static int dead_reply_status(")
        body = source[start:source.index("\n}", start) + 2]
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "check-dead-reply"
            subprocess.run([os.environ.get("HOSTCC", "cc"), "-std=gnu11", "-O1", "-Wall", "-Wextra",
                            "-Werror", "-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-no-pie",
                            "-x", "c", "-", "-o", exe], text=True, input=PRELUDE + body + CASES,
                           check=True, timeout=30)
            # This stack-only parser needs no ptrace-based leak scan.
            env = os.environ.copy()
            env.setdefault("ASAN_OPTIONS", "detect_leaks=0:quarantine_size_mb=16")
            subprocess.run([exe], check=True, timeout=10, env=env)

    def test_standalone(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch("subprocess.run"), \
                mock.patch.object(check_image.android_cc, "build") as build, \
                mock.patch.object(check_image, "cpio_tool"):
            work = Path(tmp)
            args = SimpleNamespace(kout=work, ndk=None, prebuilts=None)
            check_image.make_ramdisk(args, work, upstream=True, binder_lifecycle=True)
            self.assertEqual(build.call_args.kwargs["cflags"],
                             ("-DPKR110_VM_MAINLINE", "-DPKR110_VM_BINDER_LIFECYCLE"))
            layout = (work / "initramfs.list").read_text()
            for optional in ("/probe.dex", "/audio", "/composer.elf"):
                self.assertNotIn(optional, layout)
