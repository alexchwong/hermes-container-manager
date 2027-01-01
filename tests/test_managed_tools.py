import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from contextlib import nullcontext, redirect_stdout
from unittest.mock import patch

from hcm import managed_tools_cli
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

    def test_standalone_preflight_leaves_no_pending_record(self):
        for display in ("", ":99"):
            with patch.dict(os.environ, DISPLAY=display), patch.object(
                    managed_tools_cli, "sudo_terminal", side_effect=ValueError("missing terminal")):
                with self.assertRaises(ValueError):
                    managed_tools_cli.execute(self.state, self.source, self.root, {}, legacy_extraction=False)
                self.assertFalse(list(self.state.iterdir()))

    def test_offline_signed_staging_and_tamper(self):
        stage = runpy.run_path(str(ROOT / "tools/build-deb.py"))["stage_backend"]
        root = self.root / "stage"
        stage(root, disposable=True)
        backend = root / "backend"
        tool = runpy.run_path(str(backend / "packaging/hcm-managed-tools"))
        source = backend / "managed-tools"
        version, files = tool["verified_tree"](source, self.owner)
        proof = backend / "packaging/managed-tools-sha256.json"
        raw = proof.read_bytes()
        keys = tool["TRUSTED_KEYS"]
        verify = tool["authenticate"]
        self.assertEqual(verify(raw, keys, version)["files"], files)
        for pin, release, revision in (({}, version, None), (keys, "9.8.7", None), (keys, version, "0"*40)):
            with self.assertRaises(ValueError):
                verify(raw, pin, release, revision)
        altered = json.loads(raw)
        del altered["inventory"]["files"]["hcm/privilege.py"]
        with self.assertRaises(ValueError):
            verify(json.dumps(altered).encode(), keys, version)
        target = source / "hcm/privilege.py"
        target.write_bytes(b"changed")
        altered["inventory"]["files"]["hcm/privilege.py"] = hashlib.sha256(target.read_bytes()).hexdigest()
        proof.write_text(json.dumps(altered))
        with self.assertRaises(ValueError):
            tool["verified_tree"](source, self.owner)
        with self.assertRaises(ValueError):
            self.bootstrap["official_manifest"](version)

    def test_disposable_rotation_requires_trusted_signer_and_exact_inventory(self):
        stage = runpy.run_path(str(ROOT / "tools/build-deb.py"))["stage_backend"]
        def candidate(name):
            root = self.root / name
            stage(root, disposable=True)
            package = root / "backend/packaging"
            return runpy.run_path(str(package / "hcm-managed-tools")), (package / "managed-tools-sha256.json").read_bytes()

        old, first = candidate("old")
        new, second = candidate("new")
        verify = new["authenticate"]
        version = new["CANDIDATE"]["inventory"]["version"]
        pins = new["TRUSTED_KEYS"] | old["TRUSTED_KEYS"]
        self.assertEqual(len(pins), 2)
        self.assertEqual(verify(first, pins, version), verify(second, pins, version))
        for raw, untrusted in ((first, new), (second, old)):
            with self.assertRaises(ValueError):
                verify(raw, untrusted["TRUSTED_KEYS"], version)
        for field, value in (("project", "another/project"), ("service", "f"*64), ("version", "9.9.9")):
            changed = json.loads(first)
            changed["inventory"][field] = value
            with self.assertRaises(ValueError):
                verify(json.dumps(changed).encode(), pins, changed["inventory"]["version"])
        swapped = json.loads(second)
        swapped["signature"] = json.loads(first)["signature"]
        with self.assertRaises(ValueError):
            verify(json.dumps(swapped).encode(), pins, version)

    def test_reviewed_repair_keeps_damaged_release_until_replacement_verifies(self):
        publish = lambda **kw: self.publish(self.source, self.home, self.owner,
                                            lambda: locked_packages(self.state), self.activate, **kw)
        tools = publish()
        module = tools / "hcm/privilege.py"
        module.write_bytes(b"damaged")
        with self.assertRaises(ValueError):
            publish()
        self.assertEqual(module.read_bytes(), b"damaged")
        other = tools / "owner-notes"
        other.write_bytes(b"keep")
        pointer = tools.parent.parent / "current"
        before = pointer.stat()
        with patch("shutil.copyfileobj", side_effect=OSError("staging interrupted")), self.assertRaises(OSError):
            publish(repair=True)
        self.assertTrue(os.path.samestat(before, pointer.stat()))
        self.assertEqual(module.read_bytes(), b"damaged")
        self.assertEqual(other.read_bytes(), b"keep")
        publish(repair=True)
        self.assertEqual(module.read_bytes(), b"fixture")
        preserved, = tools.parent.glob(".preserved-*")
        self.assertEqual((preserved / "owner-notes").read_bytes(), b"keep")
        self.assertEqual((preserved / "hcm/privilege.py").read_bytes(), b"damaged")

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
        with patch("os.uname") as machine:
            machine.return_value.release = "fixture-standard-WSL2"
            # A legacy account may store HCM state in a custom XDG directory.
            check(self.home, self.owner)
            guard.parent.mkdir(parents=True, mode=0o700)
            check(self.home, self.owner)
            guard.mkdir(mode=0o700)
            with self.assertRaises(ValueError):
                check(self.home, self.owner)
            guard.rmdir()
            guard.symlink_to(self.home / "missing-guard")
            with self.assertRaises(ValueError):
                check(self.home, self.owner)


    def test_standalone_removal_rechecks_review_and_only_requests_keep(self):
        reference = "f" * 64
        reviewed = {"reference": reference, "running": []}
        bootstrap = self.root / "bootstrap"
        for changed in (False, True):
            visible = io.StringIO()
            later = {**reviewed, "reference": "e" * 64} if changed else reviewed
            with (self.subTest(changed=changed), redirect_stdout(visible),
                  patch.object(managed_tools_cli, "service_review", side_effect=[(reviewed, None), (later, None)]),
                  patch.object(managed_tools_cli, "confirmed", return_value=True),
                  patch.object(managed_tools_cli.privilege, "managed_plan", return_value={"mode": "keep"}) as plan,
                  patch.object(managed_tools_cli, "execute", return_value={"status": "verified"}) as execute):
                self.assertEqual(managed_tools_cli.remove(self.state, self.source, bootstrap), int(changed))
                self.assertEqual(plan.call_args.args[2:], ("remove-managed", reference))
                self.assertEqual(plan.call_args.kwargs, {"mode": "keep"})
                if changed:
                    execute.assert_not_called()
                    self.assertIn("changed", visible.getvalue())
                else:
                    execute.assert_called_once_with(self.state, self.source, bootstrap, {"mode": "keep"},
                                                    legacy_extraction=False)

    def test_standalone_recovery_reviews_again_or_reports_completed_keep_removal(self):
        reference = "c" * 64
        bootstrap = self.root / "bootstrap"
        for completed in (False, True):
            visible = io.StringIO()
            recovery = {"state": "removed" if completed else "removing", "mode": "keep", "reference": reference}
            with (self.subTest(completed=completed), redirect_stdout(visible),
                  patch.object(managed_tools_cli, "service_review", side_effect=FileNotFoundError),
                  patch.object(managed_tools_cli, "confirmed", return_value=True) as confirm,
                  patch.object(managed_tools_cli, "desktop_removal_target", return_value=None),
                  patch.object(managed_tools_cli.privilege, "managed_plan", side_effect=lambda *a, **k: a[2:]) as plan,
                  patch.object(managed_tools_cli, "execute", side_effect=[
                      {"status": "verified", "recovery": recovery}, {"status": "verified"}]) as execute):
                self.assertEqual(managed_tools_cli.remove(self.state, self.source, bootstrap, legacy_extraction=True), 0)
                self.assertEqual(plan.call_args_list[0].args[2:], ("inspect-recovery",))
                self.assertEqual(execute.call_args_list[0].args[3], ("inspect-recovery",))
                self.assertTrue(all(call.kwargs["legacy_extraction"] for call in execute.call_args_list))
                self.assertEqual(confirm.call_count, 1 if completed else 2)
                if completed:
                    self.assertEqual(execute.call_count, 1)
                    self.assertIn("removal is complete", visible.getvalue())
                else:
                    self.assertEqual(execute.call_args.args[3], ("resume-removal", reference))
                    self.assertEqual(plan.call_args.kwargs, {"mode": "keep"})
