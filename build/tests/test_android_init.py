#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Check the Android second stage diagnostics and read-only QEMU arguments."""
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ramtest import check_init as init


class AndroidInitTests(unittest.TestCase):
    def setUp(self):
        self.sizes = {name: index * 4096 for index, name in enumerate(init.PARTS, 1)}
        self.events = [
            "PKR110_VM kernel=test enforcing=1", "PKR110_VM drivers=modules",
            *(f"PKR110_VM {name}=erofs bytes={size} read_only=1" for name, size in self.sizes.items()),
            "init: Loading SELinux policy", "init: init second stage started!",
            "init: Created socket '/dev/socket/property_service_for_system'",
            "init: Created socket '/dev/socket/property_service'",
            "init: Parsing file /init.environ.rc...", "init: starting service 'ueventd'...",
            *(f"ueventd: Parsing file /{name}/etc/ueventd.rc..." for name in ("system", "vendor", "odm")),
            "ueventd: Coldboot took 2.01 seconds", "init: starting service 'apexd-bootstrap'...",
            "apexd-bootstrap: Activated 4 packages.",
            "init: Service 'apexd-bootstrap' (pid 45) exited with status 0",
            "init: starting service 'servicemanager'...",
            "servicemanager: Starting sm instance on /dev/binder",
            "PKR110_INIT Android=17 sdk=37 first=35 abi=arm64-v8a",
            "PKR110_INIT model=PKR110 board=sun project=24811 hw=qcom",
            "PKR110_INIT late-init coldboot=true ueventd=running rc=/init.environ.rc",
            "init: processing action (servicemanager.ready=true) from (/init.environ.rc:15)",
            "PKR110_INIT property event state=running ready=true",
        ]

    def verify(self, events):
        init.check("\n".join(events) + "\n", "test", self.sizes)

    def test_guest_events(self):
        self.verify(self.events)
        for i, line in enumerate(self.events):
            with self.subTest(event=line), self.assertRaises(ValueError):
                self.verify(self.events[:i] + self.events[i + 1:])

    def test_diagnostics(self):
        for error in (
            "init: Do not have permissions to set 'foo'",
            "init: [libfstab] Warning: unknown flag: resize",
            "ueventd: /vendor/etc/ueventd.rc: 13: ignoring duplicate subsystem entry",
            "ueventd: /vendor/etc/ueventd.rc: 211: /sys/ lines must have 5 or 6 entries",
            "init: Failed to initialize property area",
            "servicemanager: failed to become context manager",
            "apexd-bootstrap: ERROR activating package",
            "SELinux: permissive mode",
            "audit: avc:  denied  { set } for property=test",
            "init: starting service 'unexpected'...",
            "init: Parsing file /system/etc/init/hw/init.rc...",
            "init: init second stage started!",
            "SELinux: Multiple same specifications for android.hardware.media.c2.IComponentStore/default2.",
            "Kernel panic",
        ):
            with self.subTest(error=error), self.assertRaises(ValueError):
                self.verify(self.events + [error])

    def test_readiness(self):
        with self.assertRaisesRegex(ValueError, "readiness sequence"):
            self.verify(self.events[:-2] + self.events[-2:][::-1])
        with self.assertRaisesRegex(ValueError, "state=running"):
            self.verify(self.events[:-1] + ["PKR110_INIT property event state=restarting ready=true"])

    def test_disks(self):
        with tempfile.TemporaryDirectory() as tmp:
            parts = {p: Path(tmp) / (p + ".img") for p in self.sizes}
            for name, path in parts.items():
                path.write_bytes(bytes(self.sizes[name]))
            cmd = init.command("kernel", "ramdisk", parts)
            self.assertEqual(cmd[cmd.index("-nic") + 1], "none")
            self.assertEqual(cmd[cmd.index("-monitor") + 1], "none")
            self.assertIn("-nodefaults", cmd)
            self.assertIn("-no-user-config", cmd)
            self.assertIn("androidboot.init_rc=/init.environ.rc", cmd[cmd.index("-append") + 1])
            devices = [cmd[i + 1] for i, flag in enumerate(cmd) if flag == "-device"]
            self.assertEqual(len(devices), len(parts))
            self.assertTrue(all(device.startswith("virtio-blk-pci,") for device in devices))
            disks = [json.loads(cmd[i + 1]) for i, flag in enumerate(cmd) if flag == "-blockdev"]
            self.assertEqual(len(disks), len(parts))
            self.assertEqual({d["node-name"] for d in disks}, set(parts))
            for disk in disks:
                self.assertIs(disk["read-only"], True)
                self.assertIs(disk["file"]["read-only"], True)
                self.assertEqual(disk["file"]["filename"], str(parts[disk["node-name"]]))
            parts["odm"].write_bytes(bytes.fromhex("3aff26ed"))
            with self.assertRaisesRegex(ValueError, "sparse"):
                init.command("kernel", "ramdisk", parts)

    def test_monitor(self):
        log = io.BytesIO()
        cmd = [sys.executable, "-c", "import time; print(%r, flush=True); time.sleep(20)" %
               "\n".join(self.events)]
        self.assertEqual(init.observe(cmd, log), log.getvalue().decode())
        cmd = [sys.executable, "-c", "print(%r)" %
               (init.COLD + "1.0 seconds\n" + init.REPORT + "state=stopped ready=false")]
        self.assertIn("state=stopped", init.observe(cmd, log))
        with self.assertRaisesRegex(ValueError, "exited"):
            init.observe([sys.executable, "-c", "print('incomplete')"], log)
        with self.assertRaisesRegex(ValueError, "timed out"):
            init.observe([sys.executable, "-c", "import time; time.sleep(20)"], log, timeout=0.1)


if __name__ == "__main__":
    unittest.main()
