#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Verify the generated initramfs against the staged filesystem without extracting it."""
import argparse
import gzip
import os
import stat
import sys
from pathlib import Path


def verify(ok, why):
    if not ok:
        raise ValueError(why)


def exact(stream, size):
    data = stream.read(size)
    verify(len(data) == size, "short newc entry")
    return data


def audit(stream, root):
    expected = {str(p.relative_to(root)) for p in root.rglob("*")}
    seen = set()
    while True:
        header = exact(stream, 110)
        verify(header[:6] == b"070701", "expected newc")
        fields = [int(header[pos:pos + 8], 16) for pos in range(6, 110, 8)]
        _, mode, uid, gid, _, _, size, _, _, _, _, length, _ = fields
        verify(0 < length <= 4096, "invalid path length")
        raw = exact(stream, length)
        verify(raw[-1:] == b"\0" and b"\0" not in raw[:-1], "invalid path")
        name = os.fsdecode(raw[:-1])
        exact(stream, -(110 + length) % 4)
        if name == "TRAILER!!!":
            verify(size == 0 and not stream.read(4096).strip(b"\0") and not stream.read(1),
                   "trailing data or extra archive")
            break
        name = name.removeprefix("./")
        verify(name not in seen and (name == "." or name in expected), f"unexpected entry {name}")
        seen.add(name)
        verify(uid == gid == 0, f"not owned by root: {name} {uid}:{gid}")
        path = root / name
        st = path.lstat()
        verify(mode == st.st_mode, f"wrong mode for {name}: {oct(mode)} / {oct(st.st_mode)}")
        if stat.S_ISREG(mode):
            verify(size == st.st_size, f"wrong file size for {name}")
            with path.open("rb") as source:
                left = size
                while left:
                    chunk = min(left, 1024 * 1024)
                    verify(exact(stream, chunk) == exact(source, chunk), f"content mismatch for {name}")
                    left -= chunk
        elif stat.S_ISLNK(mode):
            verify(size <= 4096 and exact(stream, size) == os.fsencode(os.readlink(path)),
                   f"wrong link target for {name}")
        else:
            verify(stat.S_ISDIR(mode) and not size, f"unexpected file type for {name}")
        exact(stream, -size % 4)
    verify(not expected - seen, f"missing entries: {sorted(expected - seen)[:4]}")
    return len(expected), sum(name.endswith(".ko") for name in expected)


def main():
    os.umask(0o022)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    with gzip.open(args.archive) as stream:
        count, nmods = audit(stream, args.root)
    print(f"Verified {count} entries including {nmods} modules and root ownership")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, EOFError) as exc:
        sys.exit(f"Bad diagnostic ramdisk: {exc}")
