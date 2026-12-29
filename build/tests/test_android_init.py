#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Check the Android second stage diagnostics and read-only QEMU arguments."""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ramtest import check_init as init
from ramtest import init_memory as mem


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
            "PKR110_INIT type=userdebug tags=test-keys debug=1",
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

    def test_power_startup(self):
        def verify(events):
            init.check("\n".join(events) + "\n", "test", self.sizes, power=True)

        start = "init: starting service 'vendor.power'..."
        running = "init: ... started service 'vendor.power' has pid 159"
        lookup = "servicemanager: Caller(pid=159,uid=1000,sid=u:r:hal_power_default:s0) " + init.POWER_READY
        events = self.events + [start, running, lookup]
        verify(events)
        with self.assertRaisesRegex(ValueError, "unexpected Android service"):
            self.verify(events)
        for changed in (events[:-1], events + [start], events + [lookup],
                        [start] + self.events + [running, lookup],
                        self.events + [start, lookup],
                        events + ["init: Service 'vendor.power' (pid 159) exited with status 127"],
                        events + ["libvintf: Ignoring <transport> on manifest"],
                        events + ["CANNOT LINK EXECUTABLE"], events + ["Could not linkToDeath"]):
            with self.assertRaises(ValueError):
                verify(changed)
        for word in ("pid=159", "uid=1000", "hal_power_default", "IPower/default"):
            with self.subTest(word=word), self.assertRaises(ValueError):
                verify(events[:-1] + [lookup.replace(word, "other")])

    def test_power_launch_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertNotIn("vendor.power", init.init_script(root, False))
            etc = root / "VENDOR/etc"
            (etc / "init").mkdir(parents=True)
            service = etc / "init/android.hardware.power-service-qti.rc"
            fstab = etc / "fstab.qcom"
            service.write_text(init.POWER_SERVICE + "\non post-fs\n    start other\n")
            fstab.write_text("vendor /vendor erofs ro wait,logical\nvendor /vendor ext4 ro wait\n")
            script = init.init_script(root, True)
            self.assertIn(init.POWER_SERVICE, script)
            self.assertNotIn("start other", script)
            service.write_text(init.POWER_SERVICE.replace("user system", "user root"))
            with self.assertRaisesRegex(ValueError, "service"):
                init.init_script(root, True)
            service.write_text(init.POWER_SERVICE)
            for flags in ("rw", "ro,nosuid"):
                fstab.write_text(f"vendor /vendor erofs {flags} wait,logical\n")
                with self.assertRaisesRegex(ValueError, "EROFS"):
                    init.init_script(root, True)

    def test_performance_providers(self):
        from ramtest import check_cpufreq as cpu, init_performance as perf

        def verify(lines):
            init.check("\n".join(lines) + "\n", "test", self.sizes, performance=True)

        events = self.events + [cpu.NOTICE, perf.POLICIES]
        for pid, name in enumerate(perf.SERVICES, 141):
            events.extend([f"init: starting service '{name}'...",
                           f"init: ... started service '{name}' has pid {pid}"])
        for pid, uid, sid, instance in (
                (141, 1000, "vendor_hal_snapx_default", perf.INSTANCE),
                (142, 1000, "hal_power_default", "android.hardware.power.IPower/default"),
                (143, 0, "vendor_hal_perf_default", perf.PERF_INSTANCE)):
            events.append(f"servicemanager: Caller(pid={pid},uid={uid},sid=u:r:{sid}:s0) "
                          f"Found {instance} in device VINTF manifest.")
        events.append(perf.FINISHED + "144) exited with status 0")
        verify(events)
        for i in range(len(self.events), len(events)):
            with self.subTest(line=events[i]), self.assertRaises(ValueError):
                verify(events[:i] + events[i + 1:])
            with self.subTest(duplicate=events[i]), self.assertRaises(ValueError):
                verify(events + [events[i]])
        for text in (perf.FINISHED + "144) exited with status 1",
                     "init: Service 'perf2-hal-1-0' (pid 143) exited with status 0",
                     "init: Control message: Could not find 'aidl/" + perf.INSTANCE + "'",
                     "vendor: module verification failed", "avc: denied", "Fatal signal 6"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                verify(events + [text])
        for change in ("pid=141", "uid=0", "vendor_hal_perf_default", "144) exited with status 0"):
            with self.subTest(change=change), self.assertRaises(ValueError):
                verify([line.replace(change, "other") for line in events])

        for old, new in (("141", "142"), ("143", "0"), ("144", "143")):
            with self.subTest(pid=old), self.assertRaises(ValueError):
                verify([line.replace(old, new) for line in events])
        for i in range(1, 5):
            with self.subTest(early_finish=i), self.assertRaises(ValueError):
                verify(events[:-1-i] + [events[-1]] + events[-1-i:-1])
        early_start = events.copy()
        pos = early_start.index("init: starting service '" + perf.SNAP + "'...")
        early_start.insert(0, early_start.pop(pos))
        with self.assertRaises(ValueError):
            verify(early_start)

    def test_performance_inputs(self):
        from ramtest import init_performance as perf

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / "VENDOR/etc/init"
            directory.mkdir(parents=True)
            (directory / "android.hardware.power-service-qti.rc").write_text(init.POWER_SERVICE)
            (directory.parent / "fstab.qcom").write_text("vendor /vendor erofs ro wait,logical\n")
            snap = directory / "snapdragon_services.rc"
            provider = ("service vendor.qti.snapdragonServices /vendor/bin/snapdragon_services\n"
                        "    class hal\n    interface aidl " + perf.INSTANCE + "\n    user system\n    group system\n")
            snap.write_text(provider)
            client = directory / "vendor.qti.hardware.perf2-hal-service.rc"
            body = ("service perf2-hal-1-0 /vendor/bin/hw/vendor.qti.hardware.perf2-hal-service\n"
                    "    class hal\n    user root\n    group root system readproc oem_2907\n"
                    "    interface aidl vendor.qti.hardware.perf2\n")
            client.write_text(body + "\non late-init\n    start other\n")
            rc = init.init_script(root, False, performance=True)
            self.assertNotIn("start other", rc)
            self.assertIn("    user shell\n", rc)
            for name in (perf.INSTANCE, "android.hardware.power.IPower/default", perf.PERF_INSTANCE):
                self.assertEqual(rc.count("/system/bin/service check " + name + " |"), 2)
            for changed in (provider.replace("user system", "user root"), provider * 2, "",
                            provider.replace("class hal", "class main"), provider + "    disabled\n"):
                snap.write_text(changed)
                with self.assertRaises(ValueError):
                    init.init_script(root, False, performance=True)
            snap.write_text(provider)
            client.write_text(body.replace("oem_2907", "other"))
            with self.assertRaises(ValueError):
                init.init_script(root, False, performance=True)

    def test_performance_guest(self):
        with tempfile.TemporaryDirectory() as tmp:
            parts = {name: Path(tmp) / (name + ".img") for name in init.PARTS}
            for path in parts.values():
                path.write_bytes(bytes(4096))
            cmd = init.command("kernel", "ramdisk", parts, performance=True)
            self.assertEqual(cmd[cmd.index("-smp") + 1], "8")
            self.assertEqual(cmd[cmd.index("-nic") + 1], "none")
            for arguments in ({"gsi": True}, {}):
                with self.assertRaises(ValueError):
                    init.command("kernel", "ramdisk", {**parts, "selected": parts["vendor"]},
                                 performance=True, **arguments)

    def test_gsi_init(self):
        sizes = {key: self.sizes[key] for key in init.GSI_PARTS}
        events = ["PKR110_VM gsi=bundled product=system/product system_ext=system/system_ext"]
        for item in self.events:
            if item.startswith(("PKR110_VM product=", "PKR110_VM system_ext=")):
                continue
            item = item.replace("system=erofs", "system=ext4")
            events.append(item.replace("model=PKR110 board=sun project=24811",
                                       "model=GSI on ARM64 board=sun project=unset"))

        def check(lines):
            with redirect_stdout(io.StringIO()):
                init.check("\n".join(lines), "test", sizes, gsi=True)

        check(events)
        check([item.replace("system=ext4", "system=erofs") for item in events])
        check(events + [f"init: Parsing file {p}" for p in init.GSI_VIRT_RC])
        for old, new in (("gsi=bundled", "gsi=split"), ("system=ext4", "system=raw"),
                         ("debug=1", "debug=unknown"), ("tags=test-keys", "tags="),
                         ("board=sun", "board=other"), ("project=unset", "project=other"),
                         ("kernel=test enforcing=1", "kernel=test enforcing=0"),
                         ("vendor=erofs", "vendor=ext4"), ("read_only=1", "read_only=0")):
            with self.subTest(old=old), self.assertRaises(ValueError):
                check([s.replace(old, new) for s in events])
        for bad in ("init: Parsing file /apex/com.android.virt/etc/other.rc...",
                    "init: starting service 'vmnic'...", "init: Could not update logical partition",
                    "init: /system/bin/secilc exited with status 255", "avc:  denied",
                    "PKR110_VM system=ext4 bytes=4096 read_only=1",
                    "PKR110_VM system=raw bytes=4096 read_only=0",
                    "PKR110_VM product=erofs bytes=4096 read_only=1",
                    "PKR110_VM system_ext=erofs bytes=4096 read_only=1",
                    "PKR110_VM kernel=test enforcing=0", "PKR110_VM drivers=modules"):
            with self.subTest(event=bad), self.assertRaises(ValueError):
                check(events + [bad])
        with self.assertRaises(ValueError):
            self.verify(events)
        for script in init.GSI_VIRT_RC:
            with self.assertRaises(ValueError):
                check(events + [f"init: Parsing file {script}"])
        with self.assertRaises(ValueError):
            self.verify(self.events + [events[0]])

    def test_gsi_read_only_properties(self):
        warning = ("[    9.11][    T1] init: Could not set 'ro.build.type' to 'userdebug' "
                   "while loading .prop filesRead-only property was already set")
        with redirect_stderr(io.StringIO()) as captured:
            self.assertFalse(list(init.diagnostics(warning, True)))
            self.assertIn(warning, captured.getvalue())
            self.assertTrue(list(init.diagnostics(warning, False)))
            for bad in (warning.replace("ro.build.type", "ro.product.model"),
                        warning.replace("Read-only", "Unknown"), warning + "\n" + warning):
                self.assertTrue(list(init.diagnostics(bad, True)))

    def test_gsi_compiler_warning(self):
        before = "init: Compiling SELinux policy"
        after = "init: Loading SELinux policy"
        warning = ('[    9.07][    T1] init: /system/bin/secilc: linker: Warning: '
                   'failed to find generated linker configuration from "/linkerconfig/ld.config.txt"')
        valid = "\n".join([before, warning, warning.replace("linker:", "WARNING: linker:"), after])
        with redirect_stderr(io.StringIO()) as captured:
            self.assertFalse(list(init.diagnostics(valid, True)))
            self.assertIn(warning, captured.getvalue())
            self.assertTrue(list(init.diagnostics(valid, False)))
            for text in (warning, valid.replace(after, ""), valid.replace("ld.config", "other"),
                         valid + "\n" + warning, valid.replace(after, warning + "\n" + after),
                         valid.replace("WARNING: linker:", "linker:"),
                         valid + "\ninit: Failed to initialize property area"):
                with self.subTest(text=text):
                    self.assertTrue(list(init.diagnostics(text, True)))

    def test_gsi_disks(self):
        with tempfile.TemporaryDirectory() as work:
            parts = {p: Path(work) / p for p in init.GSI_PARTS}
            for p in parts.values():
                p.write_bytes(bytes(4096))
            args = init.command("kernel", "ramdisk", parts, gsi=True)
            disks = [json.loads(args[i + 1]) for i, opt in enumerate(args) if opt == "-blockdev"]
            self.assertEqual([d["node-name"] for d in disks], ["system", "vendor", "odm"])
            self.assertTrue(all(d["read-only"] and d["file"]["read-only"] for d in disks))
            for extra in ("selected", "product", "system_ext"):
                with self.subTest(extra=extra), self.assertRaises(ValueError):
                    init.command("kernel", "ramdisk", {**parts, extra: parts["system"]}, gsi=True)
            with self.assertRaises(ValueError):
                init.command("kernel", "ramdisk", parts)

    def test_memory_actions(self):
        expected = [mem.LRU + "enabled 0x0003", mem.LRU + "min_ttl_ms 1000"]
        section = "on property:sys.boot_completed=1\n" + "".join(f"    {s}\n" for s in expected)
        text = "on boot\n    start other\n\n" + section + "\n    # comment\non late-init\n    start other\n"
        self.assertEqual(mem.action(text, expected), section)
        for changed in ("", text + section, text.replace("0x0003", "1"), text.replace("1000", "0"),
                        text.replace("on late-init", "    start extra\non late-init")):
            with self.subTest(text=changed), self.assertRaises(ValueError):
                mem.action(changed, expected)

    def test_memory_boot(self):
        sizes = dict(self.sizes, selected=8192)

        def check(lines):
            init.check("\r\n".join(lines) + "\r\n", "test", sizes, memory=True)

        base = list(self.events)
        idx = base.index("apexd-bootstrap: Activated 4 packages.")
        base[idx:idx + 1] = [
            "PKR110_VM selected=erofs bytes=8192 read_only=1",
            *(f"init: Parsing file {p}..." for p in mem.IMPORTS),
            "apexd-vm: Found pre-installed APEX /system/apex/com.android.os.statsd.apex",
            "apexd-vm: Activated 7 packages.",
            *(f"init: Parsing file {p}..." for p in sorted(mem.APEX_INIT)),
        ]
        trigger = "init: processing action (sys.boot_completed=1) from ("
        actions = [
            "init: starting service 'statsd'...",
            mem.CONFIG, trigger + mem.BOARD + ":1)", trigger + mem.SYSTEM + ":20)",
            f"init: starting service '{mem.EXEC}'...",
            f"init: Service '{mem.EXEC}' (pid 96) exited with status 0 waiting",
            trigger + mem.DEVICE + ":1)", "PKR110_MEM feature=true",
            "init: starting service 'mmd_setup'...",
            "zram0: detected capacity change from 0 to 8388608",
            "Adding 4194300k swap on /dev/block/zram0.  Priority:32758 extents:1 across:4194300k SS",
            "init: Service 'mmd_setup' (pid 97) exited with status 0 oneshot",
            "PKR110_MEM service=stopped complete=true",
            "PKR110_MEM /sys/kernel/mm/lru_gen/enabled", "[   7.02][    T1] 0x0003",
            "init: starting service 'mmd'...", "init: ... started service 'mmd' has pid 99", mem.DONE,
        ]
        check(base + actions)
        for i, event in enumerate(actions):
            with self.subTest(event=event), self.assertRaises(ValueError):
                check(base + actions[:i] + actions[i + 1:])
        for old, new in (("8192 read_only=1", "8192 read_only=0"), ("0x0003", "0x0001"),
                         ("4194300", "4194296"), ("32758 extents", "0 extents"), ("8388608", "4096"),
                         ("algo=lz4", "algo=lzo"), ("backing=false", "backing=true"),
                         ("status 0 oneshot", "status 1 oneshot"), ("Activated 7", "Activated 4")):
            with self.subTest(old=old), self.assertRaises(ValueError):
                check([line.replace(old, new) for line in base + actions])
        for event in (actions[10], actions[-1], "init: Parsing file /vendor/etc/init/hw/init.qcom.rc...",
                      "init: Service 'mmd' (pid 99) exited", "init: Service 'statsd' (pid 91) exited",
                      "avc:  denied", "apexd-vm: failed to activate", "CANNOT LINK EXECUTABLE"):
            with self.subTest(extra=event), self.assertRaises(ValueError):
                check(base + actions + [event])
        with self.assertRaises(ValueError):
            check(base + actions[:2] + actions[2:4][::-1] + actions[4:])
        with self.assertRaises(ValueError):
            self.verify(base + actions)

    def test_memory_disk(self):
        with tempfile.TemporaryDirectory() as work:
            parts = {p: Path(work) / p for p in (*init.PARTS, "selected")}
            for p in parts.values():
                p.write_bytes(bytes(4096))
            args = init.command("kernel", "ramdisk", parts)
            drives = [json.loads(args[i + 1]) for i, arg in enumerate(args) if arg == "-blockdev"]
            self.assertEqual([d["node-name"] for d in drives], [*init.PARTS, "selected"])
            self.assertTrue(all(d["read-only"] and d["file"]["read-only"] for d in drives))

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
        events = "\n".join(self.events)
        cmd = [sys.executable, "-c", f"import time; print({events!r}, flush=True); time.sleep(20)"]
        self.assertEqual(init.observe(cmd, log), log.getvalue().decode())
        stopped = init.COLD + "1.0 seconds\n" + init.REPORT + "state=stopped ready=false"
        cmd = [sys.executable, "-c", f"print({stopped!r})"]
        self.assertIn("state=stopped", init.observe(cmd, log))
        with self.assertRaisesRegex(ValueError, "exited"):
            init.observe([sys.executable, "-c", "print('incomplete')"], log)
        with self.assertRaisesRegex(ValueError, "timed out"):
            init.observe([sys.executable, "-c", "import time; time.sleep(20)"], log, timeout=0.1)
        with self.assertRaisesRegex(ValueError, "timed out"):
            script = f"print({init.POWER_READY!r}, flush=True); import time; time.sleep(20)"
            init.observe([sys.executable, "-c", script], log, timeout=0.15, power=True)


if __name__ == "__main__":
    unittest.main()
