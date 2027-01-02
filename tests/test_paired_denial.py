import io
import unittest
from unittest.mock import Mock, patch

import installed_boundary as boundary


def record(**changes):
    return {"Id": "cloud", "RestartCount": 0,
            "State": dict({"Running": True, "Paused": False, "Restarting": False,
                           "StartedAt": "initial", "Pid": 12}, **changes)}


class PairedDenialTest(unittest.TestCase):
    def setUp(self):
        self.remote = Mock()
        self.remote.child.poll.return_value = None
        self.remote.got.return_value = []
        self.inspect = self.enterContext(patch.object(boundary.managed_runtime, "inspect", return_value=record()))
        self.reach = self.enterContext(patch.object(boundary, "reach", return_value="TimeoutError"))
        self.journal = self.enterContext(patch.object(boundary.subprocess, "check_output", return_value=b"private"))
        self.output = self.enterContext(patch("sys.stdout", new_callable=io.StringIO))

    def probe(self):
        with boundary.paired_denial("cloud", self.remote):
            pass

    def test_live_denial_and_failed_controls(self):
        self.probe()
        self.reach.assert_called_once_with("cloud", boundary.proof.SERVER, boundary.proof.PORT, "unapproved")
        for result in ("", "unexpected", "connected", "ConnectionRefusedError"):
            self.reach.return_value = result
            self.assertRaises(AssertionError, self.probe)
        self.reach.return_value = "TimeoutError"
        self.remote.got.return_value = ["unapproved"]
        self.assertRaises(AssertionError, self.probe)
        self.remote.got.return_value = []
        self.remote.child.poll.return_value = 1
        self.assertRaises(AssertionError, self.probe)

    def test_cloud_must_survive_the_probe(self):
        for changed in (record(Running=False), record(Paused=True), record(Restarting=True),
                        record(StartedAt="later"), dict(record(), Id="other"), dict(record(), RestartCount=1)):
            self.inspect.side_effect = [record(), record(), changed, changed]
            self.assertRaises(AssertionError, self.probe)

    def test_diagnostic_is_bounded_and_preserves_failure(self):
        self.reach.side_effect = RuntimeError("execution failed")
        self.inspect.side_effect = [record(), record(), record(Running=False, ExitCode=1,
                                                               FinishedAt="private", Error="private")]
        self.assertRaisesRegex(RuntimeError, "execution failed", self.probe)
        self.assertIn('"ExitCode": 1', self.output.getvalue())
        self.assertNotIn("private", self.output.getvalue())
        self.inspect.side_effect = [record(), record(), OSError("private")]
        self.journal.return_value = b"Cloud supervision stopped the runtime (role-inspection, PermissionError).\n"
        self.assertRaisesRegex(RuntimeError, "execution failed", self.probe)
        self.assertIn("role-inspection", self.output.getvalue())
        self.assertNotIn("private", self.output.getvalue())
