import contextlib
from pathlib import Path
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]


class DebTransactionTest(unittest.TestCase):
    def setUp(self):
        guard = (ROOT / "packaging/hcm-package-guard").read_text().split("\ndef main():", 1)[0]
        transaction = (ROOT / "packaging/hcm-deb-transaction.py").read_text()
        self.module = {"__name__": "test_maintainer", "PACKAGE_VERSION": "1.2.3"}
        exec(compile(guard + "\n" + transaction, "test-maintainer.py", "exec"), self.module)

    def test_failed_upgrade_cannot_bypass_missing_preflight(self):
        wrote = Mock()
        with patch.dict(self.module, package_guard=lambda *_, **__: contextlib.nullcontext(),
                        record_read=lambda _: None, record_write=wrote):
            with self.assertRaises(self.module["GuardRefused"]):
                self.module["begin"]("upgrade", "1.2.2", "1.2.3", fallback=True)
        wrote.assert_not_called()

    def test_abort_fast_path_only_accepts_known_absence_with_matching_refusal(self):
        acquire = Mock(side_effect=AssertionError("abort fast path attempted to take a guard"))
        wrote = Mock()
        current = self.module["TRANSACTION"]
        proof = {"caller": [1, "12345"], "kind": "remove", "from": "1.2.3", "to": None}
        for value, accepted in ((proof, True), (None, False), ({**proof, "from": "1.2.2"}, False)):
            with self.subTest(value=value), patch.dict(
                self.module, package_guard=acquire, record_read=lambda name: None if name == current else value,
                record_write=wrote, caller=lambda: [1, "12345"],
            ):
                if accepted:
                    self.module["configure"]("abort-remove")
                else:
                    with self.assertRaises(self.module["GuardRefused"]):
                        self.module["configure"]("abort-remove")
        acquire.assert_not_called()
        wrote.assert_not_called()

    def test_abort_never_interprets_an_unreadable_marker_as_absence(self):
        acquire = Mock()
        error = self.module["GuardRefused"]("Unreadable transaction")
        with patch.dict(self.module, package_guard=acquire, record_read=Mock(side_effect=error)):
            with self.assertRaisesRegex(self.module["GuardRefused"], "Unreadable"):
                self.module["configure"]("abort-upgrade")
        acquire.assert_not_called()
