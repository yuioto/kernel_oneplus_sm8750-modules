#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Offline inventory for a temporary system. Never start or alter vendor services."""
import argparse
import json
import os
import re
import shlex
import sys
from pathlib import Path
from xml.etree import ElementTree

HARDWARE = re.compile(
    r"weaver|strongbox|secure[._-]?element|omapi|nfc|sn100|soter|"
    r"gatekeeper|keymint|keymaster|sharedsecret|authsecret|secureclock|"
    r"qsee|smcinvoke|spcom|spss|rpmb|cryptoeng|(?:^|[._/-])eid(?:$|[.@_-])|"
    r"esepmdaemon|secureprocessor|ssgtzd|qesdk-sec|biometrics[.]fingerprint|"
    r"/dev/(?:nq[-_]nci|p73|bsg/ufs-bsg[0-9]+)", re.IGNORECASE)
OPERATIONS = frozenset(("service", "interface", "import", "exec", "exec_background", "exec_start",
                        "start", "enable", "restart", "insmod", "load_modules", "modprobe",
                        "onrestart", "write", "chmod", "chown", "symlink", "copy", "wait"))
DIRECT = frozenset(("nxp_nci", "nfc", "spcom", "qcom_spss", "spss_utils", "qcom_glink_spss",
                    "qseecom_dlkm", "smcinvoke_dlkm", "qseecom_proxy", "hdcp_qseecom_dlkm",
                    "ufs_qcom"))


def statements(text):
    """Join Android init continuations and retain the original line numbers."""
    pending = None
    start = 1
    for index, raw in enumerate(text.splitlines(), 1):
        if pending is None:
            if raw.lstrip().startswith("#"):
                continue
            start = index
            pending = ""
        if (len(raw) - len(raw.rstrip("\\"))) % 2:
            pending += raw[:-1]
            continue
        line = pending + raw
        pending = None
        if line.lstrip().startswith("#") or not line.strip():
            continue
        tokens = shlex.split(line, comments=True)
        if tokens:
            yield start, tokens
    if pending is not None:
        raise ValueError(f"truncated continuation at line {start}")


def init_inventory(text):
    service = None
    for line, words in statements(text):
        action, *args = words
        if action in ("service", "import", "on"):
            service = args[0] if action == "service" and args else None
        if ((action == "service" and len(args) < 2) or
                (action == "import" and len(args) != 1)):
            raise ValueError(f"incomplete {action} declaration at line {line}")
        if action not in OPERATIONS:
            continue
        if any(HARDWARE.search(token) for token in args):
            yield {"line": line, "operation": action, "service": service, "kind": "hardware"}
        elif action == "import" and "$" in args[0]:
            yield {"line": line, "operation": action, "kind": "dynamic import"}


def declarations(text):
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", text, re.IGNORECASE):
        raise ValueError("unexpected VINTF XML declaration")
    root = ElementTree.fromstring(text)
    if root.tag == "compatibility-matrix":
        return
    if root.tag != "manifest":
        raise ValueError(f"unknown VINTF root {root.tag}")
    for hal in root.findall("hal"):
        name = (hal.findtext("name") or "").strip()
        if not name:
            raise ValueError("unnamed VINTF HAL")
        instances = [item.text.strip() for item in hal.findall("fqname") + hal.findall("interface/instance")
                     if item.text]
        interfaces = [item.text.strip() for item in hal.findall("interface/name") if item.text]
        if any(HARDWARE.search(item) for item in (name, *interfaces)) or any(HARDWARE.search(entry) or
                                        re.search(r"(^|/)eSE[0-9]*$", entry, re.IGNORECASE) for entry in instances):
            yield {"kind": "hardware HAL", "name": name, "instances": instances}


def inspect_tree(base):
    findings = []
    scanned = {"init": 0, "vintf": 0}
    for part in ("vendor", "odm"):
        etc = base / part / "etc"
        for folder in (base / part, etc, etc / "init", etc / "vintf"):
            if folder.is_symlink() or not folder.is_dir():
                raise ValueError(f"missing or linked directory {folder}")
        before = scanned.copy()
        for path in sorted(walk_files(etc)):
            rel = path.relative_to(base)
            is_init = path.suffix == ".rc"
            is_manifest = path.suffix == ".xml" and "vintf" in rel.parts
            link = path.is_symlink()
            if not is_init and not is_manifest and not (link and rel.parts[2] in ("init", "vintf")):
                continue
            if link or not path.is_file():
                findings.append({"file": str(rel), "kind": "unresolved file"})
                continue
            category = "init" if is_init else "vintf"
            scanned[category] += 1
            try:
                content = path.read_text()
                for entry in (init_inventory if is_init else declarations)(content):
                    findings.append({"file": str(rel), **entry})
            except (ElementTree.ParseError, ValueError) as error:
                findings.append({"file": str(rel), "kind": "unparsed", "reason": str(error)})
        for category, count in scanned.items():
            if count == before[category]:
                raise ValueError(f"no {category} files in {etc}")
    return {"scanned": scanned, "findings": findings}


def walk_files(base):
    # Never traverse links into the running host. Propagate directory read failures.
    for path in base.iterdir():
        if not path.is_symlink() and path.is_dir():
            yield from walk_files(path)
        else:
            yield path


def excluded_modules(modules, graph):
    # An omitted device can still be pulled in by a consumer or a softdep.
    excluded = DIRECT.intersection(modules)
    while True:
        consumers = {name for name in modules if graph[name].intersection(excluded)}
        if consumers <= excluded:
            return sorted(excluded)
        excluded = excluded.union(consumers)


def inventory(platform, dist):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import verify_dist

    verified = verify_dist.verify(dist)
    modules = verify_dist.read_modules(sorted(dist.glob("*/lib/modules/*.ko")))
    graph = verify_dist.dependencies(modules)
    report = inspect_tree(platform)
    report["module_count"] = verified["modules"]
    report["excluded_modules"] = excluded_modules(modules, graph)
    report["direct_exclusions"] = sorted(DIRECT.intersection(modules))
    report["physical_handoff"] = False
    return report


def main():
    os.umask(0o022)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, required=True)
    parser.add_argument("--platform", type=Path, required=True,
                        help="offline platform tree containing vendor/ and odm/")
    args = parser.parse_args()
    report = inventory(args.platform, args.dist)
    print(json.dumps(report, sort_keys=True, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as error:
        sys.exit(f"Platform inspection incomplete: {error}")
