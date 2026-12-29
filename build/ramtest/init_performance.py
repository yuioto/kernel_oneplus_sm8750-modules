# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the Sun perf2 HAL with its packaged Binder provider on ARM64 virt."""
import re

from ramtest import check_cpufreq

SNAP = "vendor.qti.snapdragonServices"
PERF = "perf2-hal-1-0"
PROBE = "hummer-perf-check"
SERVICES = [SNAP, "vendor.power", PERF, PROBE]
INSTANCE = SNAP + ".ISnapdragonServices/default"
PERF_INSTANCE = "vendor.qti.hardware.perf2.IPerf/default"
POLICIES = "PKR110_VM cpufreq=0,6 votes=min,max"
FINISHED = f"init: Service '{PROBE}' (pid "


def declaration(path, expected):
    lines = [" ".join(line.partition("#")[0].split()) for line in path.read_text().splitlines()]
    services = [i for i, line in enumerate(lines) if line.startswith("service ")]
    if len(services) != 1:
        raise ValueError(f"expected one performance service in {path.name}")
    body = []
    for line in lines[services[0]:]:
        if line.startswith(("on ", "import ")):
            break
        if line:
            body.append(line)
    if body != expected:
        raise ValueError(f"unexpected performance service in {path.name}")
    return body[0] + "\n" + "".join(f"    {line}\n" for line in body[1:])


def script(directory, power):
    snap = declaration(directory / "snapdragon_services.rc", [
        f"service {SNAP} /vendor/bin/snapdragon_services", "class hal",
        f"interface aidl {INSTANCE}", "user system", "group system",
    ])
    perf = declaration(directory / "vendor.qti.hardware.perf2-hal-service.rc", [
        f"service {PERF} /vendor/bin/hw/vendor.qti.hardware.perf2-hal-service", "class hal",
        "user root", "group root system readproc oem_2907", "interface aidl vendor.qti.hardware.perf2",
    ])
    # The service tool returns zero for missing instances too. Compare its whole output line.
    check = " && ".join(f"/system/bin/service check {name} | /system/bin/grep -Fxq 'Service {name}: found'"
                        for name in (INSTANCE, "android.hardware.power.IPower/default", PERF_INSTANCE))
    starts = "".join(f"    start {service}\n" for service in SERVICES)
    return ("""    mkdir /data/vendor 0771 root root
    mkdir /data/vendor/perfd 0770 root system
    chmod 2770 /data/vendor/perfd
""" + starts + "\n" + snap + "\n" + power + "\n" + perf + f"""
service {PROBE} /system/bin/sh -c "/system/bin/sleep 2 && {check} && /system/bin/sleep 3 && {check}"
    disabled
    oneshot
    user shell
    group shell
    seclabel u:r:shell:s0
""")


def check(console, ready):
    if console.count(check_cpufreq.NOTICE) != 1:
        raise ValueError("expected the CPUFreq client module notice exactly once")
    if re.search(r"Control message: Could not find|could not be found|: not found|KASAN:|UBSAN:", console):
        raise ValueError("performance guest reported a lookup or kernel error")
    last = console.find(ready)
    end = console.find(FINISHED)
    if last < 0 or console.count(FINISHED) != 1:
        raise ValueError("missing readiness event or unique Binder probe result")
    pids = {}
    for service in SERVICES:
        start = console.find(f"init: starting service '{service}'")
        pattern = r"init: \.\.\. started service '" + re.escape(service) + r"' has pid ([1-9]\d*)\b"
        runs = list(re.finditer(pattern, console))
        if len(runs) != 1 or not last < start < runs[0].start() < end:
            raise ValueError(f"missing, repeated or misplaced start of {service}")
        pid = runs[0][1]
        if pid in pids.values():
            raise ValueError("expected distinct performance processes")
        pids[service] = pid
        last = runs[0].start()
    if not re.search(re.escape(FINISHED) + pids[PROBE] + r"\) exited with status 0\b", console):
        raise ValueError("the Binder probe did not find all three running services")
    for service, uid, domain, instance in (
            (SNAP, 1000, "vendor_hal_snapx_default", INSTANCE),
            (PERF, 0, "vendor_hal_perf_default", PERF_INSTANCE)):
        if f"init: Service '{service}' (pid " in console:
            raise ValueError(f"performance provider {service} exited")
        found = (f"servicemanager: Caller(pid={pids[service]},uid={uid},sid=u:r:{domain}:s0) "
                 f"Found {instance} in device VINTF manifest.")
        start = console.index(f"init: starting service '{service}'")
        if console.count(found) != 1 or not start < console.index(found) < end:
            raise ValueError(f"missing or misplaced VINTF lookup for {service}")
