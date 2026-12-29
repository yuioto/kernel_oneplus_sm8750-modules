# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the QEMU batch selection and the expected partial-transfer responses."""
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, call

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ramtest.hummer import check_stream, ram_sign


def sample(version=b"one", name="panel_event_notifier"):
    return ram_sign.Batch(b"list" + bytes([1]) * ram_sign.SIG_LEN, [
        ("buildvariant", b"a", b"base"), (name, b"b", version)])


class StreamVM(unittest.TestCase):
    def test_selection(self):
        self.assertEqual(check_stream.changed_providers(sample(), sample(b"two")),
                         ["panel_event_notifier"])
        for name in ("oplus_project", "ipclite", "btpower"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                check_stream.changed_providers(sample(name=name), sample(b"two", name))

    def test_require_payload_change_and_fixed_set(self):
        changed_signature = sample()
        changed_signature.entries[1] = ("panel_event_notifier", b"new signature", b"one")
        single = ram_sign.Batch(b"one", sample().entries[:1])
        for a, b in ((sample(), changed_signature), (single, sample()),
                     (sample(), single), (sample(), sample(b"two", "sync_fence"))):
            with self.assertRaises(ValueError):
                check_stream.changed_providers(a, b)

    def test_manifest_rejection(self):
        link = Mock()
        check_stream.send_negative(link, "id", sample(), "unsigned-manifest")
        self.assertEqual(link.mock_calls, [call.send(b"H73/id/s\n"),
                                           call.send(b"list" + bytes(ram_sign.SIG_LEN)),
                                           call.expect("REJECT manifest")])

    def test_last_module_rejection(self):
        for mode in ("unsigned-module", "changed-module"):
            link = Mock()
            check_stream.send_negative(link, "id", sample(), mode)
            self.assertEqual(link.expect.call_args_list,
                             [call("READY id 2"), call("VERIFIED 0 buildvariant 4"),
                              call("REJECT 1")])
            sent = [args[0][0] for args in link.send.call_args_list]
            self.assertEqual(sent[:4], [b"H73/id/s\n", sample().manifest, b"a", b"base"])
            self.assertEqual(len(sent), 6)
            if mode == "unsigned-module":
                self.assertEqual(sent[4:], [bytes(ram_sign.SIG_LEN), b"one"])
            else:
                self.assertEqual(sent[4], b"b")
                self.assertNotEqual(sent[5], b"one")


if __name__ == "__main__":
    unittest.main()
