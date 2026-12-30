from pathlib import Path
import os
import tempfile
import unittest

from hcm.agents import publish


class ConfinementTest(unittest.TestCase):
    def test_publish_preserves_competing_target(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            new = parent / "staged"
            live = parent / "published"
            new.mkdir()
            live.mkdir()
            owner = os.stat(live).st_ino
            with self.assertRaises(FileExistsError):
                publish(new, live)
            self.assertEqual(os.stat(live).st_ino, owner)
            self.assertTrue(new.is_dir())
