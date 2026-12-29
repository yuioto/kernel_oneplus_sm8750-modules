# SPDX-License-Identifier: GPL-2.0-only
"""Prepare and validate the optional Android memory boot on ARM64 virt."""
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

APEXES = ("runtime", "i18n", "tzdata", "virt", "os.statsd")
CONFIG = "PKR110_MEM zram=true capacity=4294967296 algo=lz4 priority=32758 backing=false"
DONE = "PKR110_MEM daemon=running"
EXEC = "exec 1 (/system/bin/mmd --set-property)"
SERVICES = ["statsd", EXEC, "mmd_setup", "mmd"]
BOARD = "/vendor/etc/init/hw/init.target.rc"
DEVICE = "/vendor/etc/init/init.hummer.rc"
SYSTEM = "/system/etc/init/mmd.rc"
LRU = "write /sys/kernel/mm/lru_gen/"
IMPORTS = [BOARD, SYSTEM, DEVICE]
APEX_INIT = {
    "/apex/com.android.hardware.biometrics.fingerprint.virtual/etc/fingerprint-virtual.rc",
    "/apex/com.android.hardware.cas/etc/cas-default.rc",
    "/apex/com.android.os.statsd/etc/init.rc",
}


def action(text, expected):
    """Keep just the reviewed boot-completed section of a board script."""
    trigger = "on property:sys.boot_completed=1"
    lines = [s.partition("#")[0].rstrip() for s in text.splitlines()]
    if lines.count(trigger) != 1:
        raise ValueError("expected one board boot-completed action")
    commands = []
    for line in lines[lines.index(trigger) + 1:]:
        if not line:
            continue
        if not line[0].isspace():
            break
        commands.append(" ".join(line.split()))
    if commands != expected:
        raise ValueError(f"unexpected MGLRU commands: {commands}")
    return trigger + "\n" + "".join(f"    {line}\n" for line in commands)


def prepare(parts, work, tools):
    """Use the input EROFS images themselves, including their platform file contexts."""
    for name in ("system", "vendor"):
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            root = Path(tmp) / name
            subprocess.run([tools / "fsck.erofs", "--no-preserve", f"--extract={root}", parts[name]],
                           timeout=180, check=True)
            if name == "vendor":
                etc = root / "etc/init"
                if "import " + BOARD not in (etc / "hw/init.qcom.rc").read_text().splitlines():
                    raise ValueError("missing init.target.rc import")
                for path, dest, commands in (
                    ("hw/init.target.rc", "board.rc", [LRU + "enabled 1"]),
                    ("init.hummer.rc", "hummer.rc", [LRU + "enabled 0x0003", LRU + "min_ttl_ms 1000"]),
                ):
                    (work / dest).write_text(action((etc / path).read_text(), commands))
                continue

            boot = (root / "system/etc/init/hw/init.rc").read_text().splitlines()
            if "import /vendor/etc/init/hw/init.${ro.hardware}.rc" not in boot:
                raise ValueError("missing hardware init import")
            # VM-mode apexd expects uncompressed packages. Keep the four bootstrap
            # APEXes and the stats provider used by mmd in their original format.
            selected = work / "apex"
            selected.mkdir()
            for package in APEXES:
                src = root / "system/apex" / f"com.android.{package}.apex"
                if src.is_symlink() or not src.is_file():
                    raise ValueError(f"expected uncompressed {src.name}")
                shutil.copyfile(src, selected / src.name)
            contexts = root / "system/etc/selinux/plat_file_contexts"
            subprocess.run([tools / "mkfs.erofs", "-T0", "--all-root", "--mount-point=/system/apex",
                            f"--file-contexts={contexts}", "--quiet", work / "selected.img", selected],
                           timeout=60, check=True)
    return work / "selected.img"


def check(text, scripts):
    if (scripts[:4] != ["/init.environ.rc", *IMPORTS] or len(scripts) != 4 + len(APEX_INIT)
            or set(scripts[4:]) != APEX_INIT):
        raise ValueError("unexpected memory boot scripts")
    if re.search(r"avc:\s+denied|CANNOT LINK|Fatal signal|Could not find 'aidl/|"
                 r"Service '(?:statsd|mmd)' \(pid |apexd-vm: .*\b(?i:failed|fatal|error)\b", text):
        raise ValueError("Android memory service diagnostic")
    if re.findall(r"Adding (\d+)k swap on (\S+)\.\s+Priority:(-?\d+)", text) != [
            ("4194300", "/dev/block/zram0", "32758")]:
        raise ValueError("expected one 4 GiB swap with a 4 KiB header and priority 32758")
    if not re.search(r"PKR110_MEM /sys/kernel/mm/lru_gen/enabled\r?\n"
                     r"(?:\[[^\r\n]+?\]\s*)*0x0003\r?\n", text):
        raise ValueError("unexpected effective MGLRU value")

    def trigger(path):
        return re.escape(f"init: processing action (sys.boot_completed=1) from ({path}:")

    def success(service):
        return re.escape(f"init: Service '{service}'") + r" \(pid \d+\) exited with status 0\b"

    events = (
        r"apexd-vm: Found pre-installed APEX /system/apex/com\.android\.os\.statsd\.apex",
        r"apexd-vm: Activated 7 packages\.", "PKR110_INIT property event state=running ready=true",
        "init: starting service 'statsd'", CONFIG, trigger(BOARD), trigger(SYSTEM), success(EXEC),
        trigger(DEVICE), "PKR110_MEM feature=true", "init: starting service 'mmd_setup'",
        "zram0: detected capacity change from 0 to 8388608", "Adding 4194300k swap on /dev/block/zram0",
        success("mmd_setup"), "PKR110_MEM service=stopped complete=true",
        "PKR110_MEM /sys/kernel/mm/lru_gen/enabled", "init: starting service 'mmd'", r"init: \.\.\. started service 'mmd' has pid \d+\b", DONE,
    )
    pos = 0
    for event in events:
        matches = list(re.finditer(event, text))
        if len(matches) != 1 or matches[0].start() < pos:
            raise ValueError(f"missing, repeated or misplaced memory boot event: {event}")
        pos = matches[0].end()
