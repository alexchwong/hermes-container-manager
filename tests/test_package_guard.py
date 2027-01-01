"""Exercise the fixed Linux package guard through its executable entry."""

import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
GUARD = ROOT / "packaging" / "hcm-package-guard"


@unittest.skipUnless(sys.platform == "linux" and os.geteuid() != 0, "ordinary Linux account required")
class PackageGuardTest(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory(dir=ROOT))
        self.environment = {**os.environ, "HOME": home}
        self.directory = Path(home) / ".local/state/hcm-package"
        self.directory.mkdir(parents=True, mode=0o700)
        self.lock = self.directory / "package.lock"
        self.lock.touch(mode=0o600)

    def command(self, executable="/usr/bin/true", *args, maintenance=False):
        return [
            str(GUARD), "--private", *(["--maintenance"] if maintenance else []),
            "--", executable, *args,
        ]

    def run_guard(self, **options):
        return subprocess.run(
            self.command(**options), env=self.environment, capture_output=True,
            text=True, timeout=10,
        )

    def provision(self):
        return subprocess.run(
            [str(GUARD), "--private", "--provision"], env=self.environment,
            capture_output=True, text=True, timeout=10,
        )

    def test_provision_publishes_one_stable_inode_and_refuses_to_recreate_it(self):
        self.lock.unlink()
        self.assertEqual(self.provision().returncode, 1)
        self.assertFalse(self.lock.exists())
        self.directory.rmdir()

        result = self.provision()
        self.assertEqual(result.returncode, 0, result.stderr)
        identity = self.lock.stat()
        self.assertEqual(self.provision().returncode, 0)
        self.assertTrue(os.path.samestat(identity, self.lock.stat()))
        self.assertEqual(self.run_guard().returncode, 0)
        self.assertEqual(list(self.directory.parent.iterdir()), [self.directory])

    def test_readers_coexist_and_exclude_maintenance_through_surviving_entry(self):
        with subprocess.Popen(
            self.command(sys.executable, "-c", "import sys; print('ready', flush=True); sys.stdin.readline()"),
            env=self.environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        ) as reader:
            try:
                ready, _, _ = select.select([reader.stdout], [], [], 10)
                self.assertTrue(ready, "Guarded entry did not signal readiness within 10 seconds")
                self.assertEqual(reader.stdout.readline(), "ready\n")
                self.assertEqual(self.run_guard().returncode, 0)
                reader.terminate()
                reader.wait(timeout=10)
                result = self.run_guard(maintenance=True)
                self.assertEqual(result.returncode, 1)
                self.assertIn("in use", result.stderr)
            finally:
                reader.stdin.close()
                # The child closes the inherited stdout on exit, along with the lock.
                self.assertEqual(reader.stdout.read(), "")
        self.assertEqual(self.run_guard(maintenance=True).returncode, 0)

    def test_marker_blocks_launch_even_when_dangling(self):
        marker = self.directory / "package-transaction.json"
        marker.symlink_to("missing")
        result = self.run_guard()
        self.assertEqual(result.returncode, 1)
        self.assertIn("transaction is incomplete", result.stderr)
        self.assertEqual(self.run_guard(maintenance=True).returncode, 0)
        self.assertTrue(marker.is_symlink())

    def test_failed_launch_releases_exclusion(self):
        result = self.run_guard(executable=str(self.directory / "missing-entry"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("start the entry", result.stderr)
        self.assertEqual(self.run_guard(maintenance=True).returncode, 0)

    def test_missing_or_unsafe_guard_is_preserved(self):
        self.lock.unlink()
        self.assertEqual(self.run_guard().returncode, 1)
        self.assertFalse(self.lock.exists())

        real_lock = self.directory / "other.lock"
        real_lock.touch(mode=0o600)
        self.lock.symlink_to(real_lock)
        self.assertEqual(self.run_guard().returncode, 1)
        self.assertTrue(self.lock.is_symlink())
        self.lock.unlink()

        os.link(real_lock, self.lock)
        self.assertEqual(self.run_guard().returncode, 1)
        self.assertEqual(real_lock.stat().st_nlink, 2)
