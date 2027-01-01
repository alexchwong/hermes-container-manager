import hashlib
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from contextlib import nullcontext
from unittest.mock import patch

from hcm.desktop_client import desktop_lock, locked_packages, menu_entry, register_managed_entries


ROOT = Path(__file__).resolve().parents[1]


class ManagedToolsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.owner = os.getuid()
        self.source = self.root / "source"
        self.home = self.root / "home"
        self.home.mkdir(mode=0o700)
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        self.bootstrap = runpy.run_path(str(ROOT / "packaging/hcm-managed-tools"))
        self.publish = self.bootstrap["publish"]
        files = dict.fromkeys(("hcm/desktop_client.py", "hcm/managed_service.py", "hcm/privilege.py",
                               "hcm/managed_tools_cli.py", "hcm/icons/hermes-cloud-blue-256.png",
                               "hcm/icons/hermes-local-red-256.png"), b"fixture")
        files["VERSION"] = b"1.2.3\n"
        for name, data in files.items():
            member = self.source / name
            member.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            member.write_bytes(data)
        self.evidence = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
        self.enterContext(patch.dict(self.publish.__globals__, {"official_manifest": lambda _: self.evidence}))

    def activate(self, tools):
        self.assertEqual(self.bootstrap["active_tree"](self.home, self.owner), tools)
        for role in ("cloud", "local"):
            entry = menu_entry(Path("/var/lib/hcm-package/hcm-desktop-role"), role, tools=tools)
            self.assertIn(f'Exec="/var/lib/hcm-package/hcm-desktop-role" {role}', entry)
            self.assertIn(str(tools / "hcm/icons"), entry)

    def test_publication_requires_both_roles_and_survives_source_removal(self):
        for role in ("local", "cloud"):
            with self.subTest(role=role), desktop_lock(self.state, role), self.assertRaises(PermissionError):
                self.publish(self.source, self.home, self.owner, lambda: locked_packages(self.state), self.activate)
            self.assertFalse((self.home / ".local").exists())
        tools = self.publish(self.source, self.home, self.owner, lambda: locked_packages(self.state), self.activate)
        self.source.rename(self.root / "removed-source")
        self.assertEqual(self.bootstrap["verified_tree"](tools, self.owner)[0], "1.2.3")
        self.activate(tools)

    def test_user_writable_manifest_or_changed_modules_do_not_authorize_use(self):
        tools = self.publish(self.source, self.home, self.owner, nullcontext, self.activate)
        (tools / "hcm/managed_service.py").write_bytes(b"changed")
        (tools / "checksums.json").write_text(json.dumps(self.evidence))
        with self.assertRaises(ValueError):
            self.bootstrap["verified_tree"](tools, self.owner)
        (tools / "checksums.json").unlink()
        with self.assertRaises(ValueError):
            self.bootstrap["verified_tree"](tools, self.owner)

    def test_managed_entries_preserve_an_unrelated_target_with_a_copied_marker(self):
        tools = self.publish(self.source, self.home, self.owner, nullcontext, self.activate)
        directory = self.home / ".local/share/applications"
        directory.mkdir()
        foreign = directory / "hcm-hermes-cloud.desktop"
        original = menu_entry(self.home / "unrelated-desktop", "cloud")
        foreign.write_text(original)
        legacy = directory / "hcm-hermes-local.desktop"
        legacy.write_text(menu_entry(self.home / ".local/share/hermes-config-manager/hermes-config-manager", "local"))
        with patch.dict(os.environ, {"XDG_DATA_HOME": ""}):
            register_managed_entries(self.home, tools)
        self.assertEqual(foreign.read_text(), original)
        self.assertIn('hcm-desktop-role" local', legacy.read_text())

    def test_legacy_extraction_refuses_to_bypass_a_present_or_redirected_guard(self):
        check = self.bootstrap["verify_no_package_guard"]
        guard = self.home / ".local/state/hcm-package"
        guard.parent.mkdir(parents=True, mode=0o700)
        with patch("os.uname") as machine:
            machine.return_value.release = "fixture-standard-WSL2"
            check(self.home, self.owner)
            guard.mkdir(mode=0o700)
            with self.assertRaises(ValueError):
                check(self.home, self.owner)
            guard.rmdir()
            guard.symlink_to(self.home / "missing-guard")
            with self.assertRaises(ValueError):
                check(self.home, self.owner)
