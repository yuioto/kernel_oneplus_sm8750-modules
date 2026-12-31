# SPDX-License-Identifier: GPL-2.0-only
"""Keep disposable module builds separate from copied kernel output trees."""
import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ramtest import check_cooling, check_cpufreq, check_eusb2


class VirtKbuildTests(unittest.TestCase):
    def test_external_output_paths(self):
        for vm, build, args in (
            (check_cooling, check_cooling.build_peer, (Path("modules"),)),
            (check_cpufreq, check_cpufreq.prepare_policy, (Path("dist"), "test")),
            (check_eusb2, check_eusb2.build_provider, ("test",)),
        ):
            with self.subTest(vm=vm.__name__), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                work, kout = root / "work", root / "copy"
                work.mkdir()
                kout.mkdir()
                (root / "common.sh").write_text(
                    'CLANG=clang\nmake() { printf "%s\\n" "$@" > make.args; return 42; }\n')
                with patch.object(vm, "BASE", root / "ramtest"), contextlib.redirect_stdout(io.StringIO()):
                    with self.assertRaises(subprocess.CalledProcessError) as stopped:
                        build(work, kout, *args)
                self.assertEqual(stopped.exception.returncode, 42)
                flags = (work / "make.args").read_text().splitlines()
                self.assertEqual(flags[flags.index("-C") + 1], str(kout))
                self.assertIn(f"O={kout}", flags)
                self.assertIn(f"M={work}", flags)
                self.assertIn(f"MO={work}", flags)
