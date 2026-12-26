#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Validate the diagnostic kernel's closed module set independently of daily Android."""
import argparse
import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE.parent))
import verify_dist
from ramtest import audit_platform


def stage0(load, graph, allowed):
    wanted = set(allowed)
    if not allowed or len(allowed) != len(wanted):
        raise ValueError("empty or repeated module in stage0.list")
    files = [name for name in load if name in wanted]
    if len(files) != len(allowed) or set(files) != wanted:
        raise ValueError(f"stage0 not uniquely available in vendor_boot: {sorted(wanted - set(files))}")
    if files[0] != "qcom-gki-compat.ko" or "dwc3-msm.ko" not in files:
        raise ValueError("missing early diagnostic USB prerequisites")
    excluded = audit_platform.excluded_modules(graph, graph)
    seen = set()
    for filename in files:
        if Path(filename).name != filename or not filename.endswith(".ko"):
            raise ValueError(f"unexpected module path {filename}")
        name = verify_dist.module_name(Path(filename).stem)
        if name in excluded or name in seen or name not in graph:
            raise ValueError(f"excluded, repeated or unknown diagnostic module {name}")
        deps = graph[name] - seen
        if deps:
            raise ValueError(f"{filename}: early dependency unavailable: {sorted(deps)}")
        seen.add(name)
    return files


def main():
    os.umask(0o022)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist", type=Path)
    args = parser.parse_args()
    verify_dist.verify(args.dist)
    modules = verify_dist.read_modules(sorted(args.dist.glob("*/lib/modules/*.ko")))
    load = verify_dist.lines(args.dist / "vendor_boot/lib/modules/modules.load")
    allowed = verify_dist.lines(BASE / "stage0.list")
    for filename in stage0(load, verify_dist.dependencies(modules), allowed):
        print(filename)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as error:
        sys.exit(f"Cannot assemble diagnostic stage 0: {error}")
