"""Replay and interruption at the retired model boundaries."""
from contextlib import redirect_stderr
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from hcm import confinement, discovery, maintenance, managed_service, models, privilege


class Retirement(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.state = self.home / "state"
        self.state.mkdir()
        self.route = self.state / "model-route.json"
        self.enterContext(patch.multiple(managed_service, STATE=self.state, MODEL_ROUTE=self.route))

    def test_replay(self):
        for vendor in ("llmster", "windows-llmster"):
            for operation in ("model-bind", "model-reconnect"):
                with self.assertRaisesRegex(ValueError, "supported Local"):
                    privilege.current_plan(self.state, dict(kind="managed", operation=operation, modelVendor=vendor))
        for operation in ("model-bind", "model-reconnect", "model-stop"):
            args = ["managed_service", operation, "a" * 64, "--environment", "local"]
            with (patch.object(sys, "argv", args), redirect_stderr(io.StringIO()) as error,
                  self.assertRaises(SystemExit) as refused):
                managed_service.main()
            self.assertEqual(refused.exception.code, 2)
            self.assertIn("invalid choice", error.getvalue())
        for action in ("watchdog", "start", "restart", "repair"):
            result = subprocess.run([sys.executable, "-m", "hcm.models", str(self.state), action],
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("retired", result.stderr)
        self.assertFalse(list(self.state.iterdir()))

    def test_retired_user_units_are_not_read_or_changed(self):
        files = {}
        for legacy in (False, True):
            for name, contents in models.unit_files(self.state, legacy=legacy).items():
                path = models.unit_path(self.home, name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(contents)
                files[path] = contents
            command = {"action": "retire-model-units"}
            with (patch.object(discovery, "query") as query,
                  patch.object(confinement, "private_text") as read,
                  self.assertRaisesRegex(ValueError, "retired")):
                maintenance.preview(self.home, self.state, command)
            query.assert_not_called()
            read.assert_not_called()
            self.assertEqual({path: path.read_text() for path in files}, files)
