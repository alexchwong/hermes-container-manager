"""Retired maintenance plans cannot affect independent software or data."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

from hcm import maintenance


class RetiredMaintenanceTest(unittest.TestCase):
    def test_retired_plans_and_apply_leave_owner_files_alone(self):
        with TemporaryDirectory() as directory:
            home = Path(directory)
            state = home / "state"
            state.mkdir(mode=0o700)
            original = home / "owner-file"
            original.write_text("keep")
            result = state / "result.json"
            for action in ("backups", "retire-copies", "windows-key-remove", "hermes-restore",
                           "hermes-remove", "gateway-remove"):
                with self.subTest(action=action):
                    plan = {"action": action}
                    with self.assertRaises(ValueError):
                        maintenance.preview(home, state, plan)
                    maintenance.run(home, state, plan, result)
                    self.assertEqual(json.loads(result.read_text())["status"], "failed")
                    self.assertEqual(original.read_text(), "keep")
