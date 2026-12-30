import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from hcm import managed_backup as backup, managed_guard as guard
from hcm.managed_inference import policy
from hcm.managed_runtime import RuntimeRefused, VOLUMES
from hcm.privilege import managed_plan, current_plan


class MaintenanceTest(unittest.TestCase):
    def setUp(self):
        context = TemporaryDirectory()
        self.addCleanup(context.cleanup)
        self.state = Path(context.name)
        self.boundary = {"schema": 1, "roles": {"cloud": "a" * 64, "local": "b" * 64}}
        guard.durable_record(self.state / "boundary.json", self.boundary)

    @patch.object(guard.engine, "verify_daemon")
    def test_stop_and_revoke_on_drift_survives_restart(self, daemon):
        for key in ("image", "network", "roles", "volumes", "files", "owner"):
            with self.subTest(key=key), patch.object(guard, "inventory") as inventory, \
                    patch.object(guard, "halt", return_value=True) as stop:
                active = guard.Guard(Mock(owner=1000), self.state, [])
                revoked = []
                active.revoke = lambda: revoked.append(True)
                inventory.return_value = {**self.boundary, key: "changed"}
                with self.assertRaises(RuntimeRefused):
                    active.check()
                self.assertEqual(revoked, [True])
                stop.assert_called_once_with(["a" * 64, "b" * 64])
                self.assertTrue(guard.Guard(None, self.state, []).blocked)
                self.assertTrue(guard.private_record(active.incident)["stopVerified"])
                active.incident.unlink()

    def test_passive_inspection_reports_drift_without_an_incident_write(self):
        self.boundary["image"] = "sha256:" + "c"*64
        guard.durable_record(self.state / "boundary.json", self.boundary)
        guard.durable_record(self.state / "copier.json", {"id": "d"*64})
        runtime = Mock(owner=1000)
        active = guard.Guard(runtime, self.state, [])
        initial = {path.name: path.read_bytes() for path in self.state.iterdir()}
        with (patch.object(guard.engine, "verify_daemon", return_value=self.state),
              patch.object(guard, "inventory", return_value=self.boundary),
              patch.object(guard.engine, "inspect", side_effect=lambda _, ref: {"Id": ref, "State": {"Running": False}}),
              patch.object(guard.engine, "run_engine") as execute):
            self.assertEqual(active.inspect(self.state), self.state)
            self.assertEqual(active.inspect(self.state), self.state)
            runtime.verify_copier.assert_called_with(self.state, self.boundary["image"], active.worker)
            runtime.verify_copier.side_effect = RuntimeRefused("Copier policy changed")
            with self.assertRaisesRegex(RuntimeRefused, "Copier policy changed"):
                active.inspect(self.state)
            execute.assert_not_called()
        self.assertFalse(active.blocked)
        self.assertEqual({path.name: path.read_bytes() for path in self.state.iterdir()}, initial)

    def test_sigterm_during_supervised_stop_finishes_the_exact_writer_check(self):
        import signal
        from hcm import managed_service as service

        identity = self.boundary["roles"]["local"]
        receipt = self.state / service.SESSION_RECORD
        model = service.RunningModel(Mock())
        prior = signal.getsignal(signal.SIGTERM)

        def interrupt(*args, **kwargs):
            signal.raise_signal(signal.SIGTERM)
            self.assertTrue(receipt.exists())

        running = {"Id": identity, "State": {"Running": True, "Paused": False}}
        for verified in (True, False):
            with self.subTest(verified=verified), patch.object(service, "STATE", self.state), \
                    patch.object(guard.engine, "inspect", return_value=running), \
                    patch.object(guard.engine, "run_engine", side_effect=interrupt), \
                    patch.object(guard, "halt", return_value=verified) as check:
                guard.durable_record(receipt, {"role": "local"})
                model.work.callback(model.halt, identity)
                with service.service_shutdown() as stopping:
                    self.assertFalse(stopping())
                    if verified:
                        model.close()
                    else:
                        with self.assertRaises(RuntimeRefused):
                            model.close()
                    self.assertTrue(stopping())
                check.assert_called_once_with([identity])
                self.assertEqual(receipt.exists(), not verified)
                self.assertEqual(signal.getsignal(signal.SIGTERM), prior)

    def test_session_receipt_proves_only_a_clean_stop(self):
        from hcm import managed_service as service
        self.boundary.update(network="network", image="image")
        guard.durable_record(self.state / "boundary.json", self.boundary)
        guard.durable_record(self.state / "copier.json", {"id": "c" * 64})
        guard.durable_record(self.state / service.CLOUD_TABLE, {"table": "saved"})
        self.enterContext(patch.object(service, "STATE", self.state))
        route = self.state / "model-route.json"
        self.enterContext(patch.object(service, "MODEL_ROUTE", route))
        self.enterContext(patch.object(service.managed_inference, "process_start", return_value="555"))
        self.enterContext(patch.object(guard, "inventory", return_value=self.boundary))
        self.enterContext(patch.object(guard.engine, "verify_daemon"))
        self.enterContext(patch.object(service, "no_volume_writers"))
        self.enterContext(patch.object(service.cloud_boundary, "verify_stored"))
        receipt = self.state / service.SESSION_RECORD
        for case in ("cloud", "local", "paused", "wrong-process", "changed-grant", "changed-boot",
                     "failed-stop", "missing-table", "pending", "other-running", "prior-cloud", "prior-local", "prior-restarted", "prior-protection"):
            with self.subTest(case=case):
                role = "local" if case in ("local", "prior-local") else "cloud"
                active = guard.Guard(Mock(owner=1000), self.state, [])
                identity = self.boundary["roles"][role]
                original = service.session_evidence(active, role, (identity, 22, "start"))
                if case == "changed-boot":
                    original["boot"] = "old"
                prior = case.startswith("prior-")
                if prior:
                    original["boot"] = "11111111-2222-3333-4444-555555555555"
                if case == "prior-protection":
                    original["protection"] = "changed"
                guard.durable_record(receipt, original)
                if case == "changed-grant":
                    guard.durable_record(route, {"enabled": False})
                pending = self.state / "pending-folder.json"
                if case == "pending":
                    pending.touch()
                live = set() if prior else {identity, active.worker}
                if case == "other-running":
                    live.add(self.boundary["roles"]["local"])

                def inspect(kind, name):
                    if name == guard.engine.COPIER:
                        name = active.worker
                    return {"Id": name, "State": {"Running": name in live, "Paused": case == "paused",
                            "Restarting": False, "Pid": 0 if prior else 23 if case == "wrong-process" else 22,
                            "StartedAt": "new" if case == "prior-restarted" else "start"}}

                def stop(ids):
                    self.assertEqual(set(ids), set(self.boundary["roles"].values()) | {active.worker})
                    if case == "failed-stop":
                        return False
                    live.clear()
                    return True

                with patch.object(guard.engine, "inspect", side_effect=inspect), patch.object(guard, "halt", side_effect=stop):
                    service.recover_session(active, {} if case == "missing-table" else {"saved": [3]})
                failed = case not in ("cloud", "local", "prior-cloud", "prior-local")
                self.assertEqual(failed, active.blocked)
                self.assertEqual(failed, receipt.exists())
                self.assertEqual(failed, active.incident.exists())
                if failed:
                    self.assertEqual(guard.private_record(active.incident)["stopVerified"], case != "failed-stop")
                for path in (active.incident, pending, route, receipt):
                    path.unlink(missing_ok=True)

    def test_unavailable_engine_stays_blocked_without_claiming_stop(self):
        with patch.object(guard.engine, "verify_daemon", side_effect=RuntimeRefused()), \
                patch.object(guard.engine, "inspect", side_effect=RuntimeRefused()):
            active = guard.Guard(Mock(owner=1000), self.state, [])
            with self.assertRaises(RuntimeRefused):
                active.check()
            self.assertFalse(guard.private_record(active.incident)["stopVerified"])
            self.assertIsNone(active.checked)

    def test_snapshot_staged_without_touching_live_files_or_following_links(self):
        roots = {name: self.state / name for name in VOLUMES}
        for name, root in roots.items():
            root.mkdir()
            (root / "same").write_text(name)
        (roots["library"] / "link").symlink_to("/does-not-exist")
        saved = backup.snapshot(self.state, roots, self.boundary)
        (roots["safe"] / "same").write_text("newer")
        later = backup.snapshot(self.state, roots, self.boundary)
        self.assertNotEqual(saved, later)
        self.assertEqual(saved.stat().st_mode & 0o777, 0o700)
        stages = {name: self.state / ("stage-" + name) for name in roots}
        with self.assertRaises(ValueError):
            backup.stage_recovery(saved, {"schema": 2}, stages)
        backup.stage_recovery(saved, self.boundary, stages)
        for name, root in stages.items():
            self.assertEqual((root / "same").read_text(), name)
        self.assertEqual((roots["safe"] / "same").read_text(), "newer")
        self.assertTrue((stages["library"] / "link").is_symlink())
        (later / "local-home/same").write_text("broken")
        with self.assertRaisesRegex(ValueError, "changed"):
            backup.stage_recovery(later, self.boundary, stages)

    def test_incomplete_snapshot_is_never_restorable(self):
        source = self.state / "store"
        source.mkdir()
        os.mkfifo(source / "pipe")
        with self.assertRaises(ValueError):
            backup.snapshot(self.state, {"safe": source}, self.boundary)
        self.assertEqual(list(self.state.rglob("complete.json")), [])

    def test_review_uses_fixed_installed_entry_point(self):
        ref = guard.reference(self.boundary)
        plan = managed_plan(self.state, "a" * 32, "recheck", ref)
        self.assertEqual(plan, current_plan(self.state, plan))
        for unsafe in ("../path", None, "3" * 65):
            with self.assertRaises(ValueError):
                managed_plan(self.state, "a" * 32, "recheck", unsafe)

    def test_recovery_keeps_exact_role_specific_profile_inventory(self):
        from installed_lifecycle import Lifecycle
        fixture = Lifecycle.__new__(Lifecycle)
        fixture.installed = Mock(return_value=True)
        fixture.package = None
        rows = [dict(environment=role, running=False, profiles=["default"], assigned=["default"])
                for role in ("cloud", "local")]
        fixture.status = Mock(return_value={"uninstall": {"reference": "a"*64}, "environments": rows})
        fixture.check_recovery_install()
        with self.assertRaises(AssertionError):
            fixture.check_recovery_install(reviewer=True)
        rows[0].update(profiles=["default", "reviewer"], assigned=["default", "reviewer"])
        fixture.check_recovery_install(reviewer=True)
        with self.assertRaises(AssertionError):
            fixture.check_recovery_install()
        rows[1].update(profiles=["default", "reviewer"], assigned=["default", "reviewer"])
        with self.assertRaises(AssertionError):
            fixture.check_recovery_install(reviewer=True)

    def test_dispatch_never_defaults_to_another_environment(self):
        config = policy("local", {"default", "research"}, [])
        self.assertEqual(config["kanban"]["dispatch_profiles"], [])
        self.assertEqual(config["fallback_providers"], [])
        self.assertEqual(config["terminal"]["backend"], "local")
        with self.assertRaises(ValueError):
            policy("local", {"default"}, ["cloud/research"])
        self.assertNotIn("model", config)
        self.assertNotIn("auxiliary", config)
        self.assertEqual(config["providers"], {})
        with self.assertRaises(ValueError):
            policy("local", {"default"}, ["https://remote"])

    def test_policy_edit_bound_to_exact_environment_and_profile_generation(self):
        from unittest.mock import Mock
        from hcm.managed_service import dispatch_policy, dispatch_target
        runtime = Mock()
        runtime.profiles.return_value = {"default": [1], "research": [2]}
        self.boundary["image"] = "test-image"
        self.boundary["roles"] = {"cloud": "cloud-id", "local": "local-id"}
        runs = {role: {"Id": identity, "State": {"Pid": 17, "StartedAt": "first", "Running": True, "Paused": False}}
                for role, identity in self.boundary["roles"].items()}
        runtime.role.side_effect = lambda role, _: runs[role]
        target = self.state / "local/config.yaml"
        target.parent.mkdir()
        target.write_text('{"terminal":{"backend":"local"},"kanban":{"dispatch_profiles":[]}}')
        self.boundary["files"] = guard.fingerprint([target])
        _, ref = dispatch_target(runtime, self.state, "local", self.boundary)
        plan = managed_plan(self.state, "a" * 32, "dispatch", ref, "local", ["research"])
        self.assertEqual(plan, current_plan(self.state, plan))
        with patch.object(guard.engine, "POLICY", self.state):
            def review(role, names):
                return dispatch_policy(runtime, self.state, role, ref, names, self.boundary)
            path, result = review("local", ["research"])
            self.assertEqual(path, target)
            self.assertEqual(result["kanban"]["dispatch_profiles"], ["research"])
            self.assertEqual(result["terminal"], {"backend": "local"})
            self.assertEqual(review("local", [])[1]["kanban"]["dispatch_profiles"], [])
            for role in runs:
                with patch.dict(runs[role]["State"], {"Pid": 18, "StartedAt": "next"}), self.assertRaises(PermissionError):
                    review("local", ["research"])
            with patch.dict(runs["local"]["State"], {"activeWorkers": 80}):
                self.assertEqual(review("local", ["research"])[1]["kanban"]["dispatch_profiles"], ["research"])
            with self.assertRaises(PermissionError):
                review("cloud", ["research"])
            with self.assertRaises(ValueError):
                review("local", ["unknown"])
            original = target.read_bytes()
            target.write_bytes(original.replace(b'[]', b'["default"]'))
            with self.assertRaisesRegex(PermissionError, "policy changed"):
                review("local", ["research"])
            target.write_bytes(original)
            runtime.profiles.return_value["research"] = [3]
            with self.assertRaises(PermissionError):
                review("local", ["research"])

    def test_credential_review_rejects_stale_and_same_named_foreign_targets(self):
        from hcm import managed_profiles
        from unittest.mock import Mock
        runtime = Mock(installation="test")
        runtime.volume.return_value = self.state
        path = self.state / "profiles/research/.env"
        path.parent.mkdir(parents=True)
        identities = {"research": backup.identity(path.parent)}
        runtime.profiles.return_value = identities
        path.write_text("REMOVE=synthetic\nKEEP=another\n")
        with patch.object(managed_profiles, "AGENT", (os.getuid(), os.getgid())):
            entry = managed_profiles.review(runtime, None, "cloud", identities, "research", "test-key")
            self.assertEqual(entry["keys"], ["KEEP", "REMOVE"])
            self.assertNotIn("synthetic", str(entry))
            def clear(role):
                managed_profiles.clear(runtime, None, role, "research", "test-key", entry["reference"], ["REMOVE"])
            with self.assertRaises(ValueError):
                clear("local")
            before = path.read_text()
            path.write_text("REMOVE=changed")
            with self.assertRaises(ValueError):
                clear("cloud")
            path.write_text(before)
            clear("cloud")
            self.assertEqual(path.read_text(), "KEEP=another\n")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            path.unlink()
            path.symlink_to(self.state / "boundary.json")
            with self.assertRaises(OSError):
                clear("cloud")

    def test_remove_profile_checks_live_contents_without_a_copy_and_excludes_dispatch(self):
        from unittest.mock import Mock
        from hcm import managed_profiles
        runtime = Mock()
        runtime.volume.return_value = self.state / "home"
        profile = self.state / "home/profiles/research"
        profile.mkdir(parents=True)
        (profile / "state").write_text("private")
        ids = {"default": [], "research": backup.identity(profile)}
        runtime.profiles.return_value = ids
        for name, allowed in (("default", []), ("research", ["research"])):
            with self.assertRaises(ValueError):
                managed_profiles.removal_review(runtime, None, "local", ids, name, self.boundary, allowed)
        _, ref, _ = managed_profiles.removal_review(runtime, None, "local", ids, "research", self.boundary, [])
        with self.assertRaises(ValueError):
            managed_profiles.remove(runtime, None, "cloud", "research", self.boundary, [], ref)
        target = profile / "state"
        before = target.stat()
        target.write_text("changed")
        os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaises(ValueError):
            managed_profiles.remove(runtime, None, "local", "research", self.boundary, [], ref)
        self.assertEqual(target.read_text(), "changed")
        target.write_text("private")
        os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertTrue(profile.exists())
        managed_profiles.remove(runtime, None, "local", "research", self.boundary, [], ref)
        self.assertFalse(profile.exists())
        self.assertFalse((self.state / "maintenance-copies").exists())
        self.assertFalse((self.state / "backups").exists())

    def test_protected_maintenance_never_creates_a_recovery_copy(self):
        from contextlib import ExitStack
        import json
        from types import SimpleNamespace
        from hcm import managed_profiles, managed_service as service

        for action in ("profile", "keys", "dispatch"):
            for result in ("stale", "interrupted", "success"):
                with self.subTest(action=action, result=result), TemporaryDirectory(dir=self.state) as folder:
                    state = Path(folder)
                    profile = state / "home/profiles/research"
                    profile.mkdir(parents=True)
                    credentials = profile / ".env"
                    credentials.write_text("REMOVE=synthetic\nKEEP=synthetic\n")
                    policy_path = state / "local/config.yaml"
                    policy_path.parent.mkdir()
                    policy_path.write_text('{"kanban":{"dispatch_profiles":[]}}')
                    runtime = Mock(installation="test")
                    runtime.volume.return_value = state / "home"
                    identities = {"research": backup.identity(profile), "default": [1, 2]}
                    runtime.profiles.return_value = identities
                    runtime.role.side_effect = lambda role, _: {
                        "Id": role, "State": {"Pid": 0, "StartedAt": "", "Running": False, "Paused": False}}
                    owner = max(1, os.getuid())
                    config = {"owner": owner, "key": "fixture"}
                    def inventory(*_):
                        return {"roles": {"cloud": "cloud", "local": "local"}, "image": "fixture",
                                "files": guard.fingerprint([policy_path])}

                    expected = inventory()
                    broker = Mock(runtime=runtime, expected=expected, blocked=False, worker=None)
                    runs = service.environment_run_reference(runtime, expected)
                    journal = state / "pending-policy.json"
                    if action == "profile":
                        _, target, _ = managed_profiles.removal_review(
                            runtime, state, "local", identities, "research", expected, [])
                        reviewed = guard.reference([target, runs])
                        options = {"remove_profile": "research"}
                    elif action == "keys":
                        with patch.object(managed_profiles, "AGENT", (os.getuid(), os.getgid())):
                            target = managed_profiles.review(runtime, state, "local", identities, "research", config["key"])["reference"]
                        reviewed = guard.reference([target, runs])
                        options = {"credential_profile": "research", "names": ["REMOVE"]}
                    else:
                        _, reviewed = service.dispatch_target(runtime, state, "local", expected, runs=runs)
                        options = {"names": ["research"]}

                    persist = guard.durable_record
                    def record(path, data, *args):
                        persist(path, data, *args)
                        if path == journal:
                            self.assertNotIn("backup", data)
                            self.assertFalse((state / "maintenance-copies").exists())
                            if result == "interrupted":
                                raise InterruptedError("after journal")

                    def stop_key_replacement(*args, **kwargs):
                        raise InterruptedError("before atomic credential replacement")

                    with ExitStack() as stack:
                        system = Mock()
                        restart = Mock()
                        for override in (
                            patch.multiple(service, STATE=state, CODE=Path(service.__file__).resolve().parents[1]),
                            patch.object(service.pwd, "getpwuid", return_value=SimpleNamespace(pw_uid=owner)),
                            patch.object(service, "owner_configuration", return_value=config),
                            patch.object(service, "runtime_for", return_value=runtime),
                            patch.object(service, "installed_files", return_value=[policy_path]),
                            patch.object(service, "remove_setup"), patch.object(service, "no_volume_writers"),
                            patch.object(service.subprocess, "run", system),
                            patch.object(service, "start_after_review", restart),
                            patch.object(guard, "Guard", return_value=broker),
                            patch.object(guard, "inventory", side_effect=inventory),
                            patch.object(guard, "durable_record", side_effect=record),
                            patch.object(guard.engine, "verify_daemon", return_value=state),
                            patch.object(guard.engine, "mounts_below", return_value=[]),
                            patch.object(guard.engine, "POLICY", state),
                            patch.object(managed_profiles, "AGENT", (os.getuid(), os.getgid())),
                            patch.object(backup, "snapshot", side_effect=AssertionError("maintenance made a copy")),
                        ):
                            stack.enter_context(override)
                        if result == "stale":
                            with self.assertRaises((PermissionError, service.protected_engine.EngineRefused)):
                                service.maintain("old", role="local", **options)
                            system.assert_not_called()
                        elif result == "interrupted":
                            if action == "keys":
                                with patch.object(managed_profiles.os, "replace", side_effect=stop_key_replacement):
                                    with self.assertRaises(InterruptedError):
                                        service.maintain(reviewed, role="local", **options)
                            else:
                                with self.assertRaises(InterruptedError):
                                    service.maintain(reviewed, role="local", **options)
                                self.assertTrue(journal.is_file())
                            restart.assert_not_called()
                        else:
                            service.maintain(reviewed, role="local", **options)
                            restart.assert_called_once()
                            self.assertFalse(journal.exists())
                    self.assertFalse((state / "maintenance-copies").exists())
                    self.assertFalse((state / "backups").exists())
                    if action == "profile" and result == "success":
                        self.assertFalse(profile.exists())
                    else:
                        dispatch = ["research"] if action == "dispatch" and result == "success" else []
                        self.assertEqual(json.loads(policy_path.read_text())["kanban"]["dispatch_profiles"], dispatch)
                        self.assertEqual(credentials.read_text(), "KEEP=synthetic\n" if action == "keys" and result == "success"
                                         else "REMOVE=synthetic\nKEEP=synthetic\n")

    def test_incident_review_needs_original_boundary_and_preserves_evidence(self):
        active = guard.Guard(None, self.state, [])
        with patch.object(guard, "halt", return_value=True), patch.object(guard, "inventory") as inventory:
            active.trip()
            reviewed = guard.incident_reference(active)
            inventory.return_value = {**self.boundary, "changed": True}
            with self.assertRaises(PermissionError):
                guard.review_incident(active, reviewed)
            self.assertTrue(active.incident.exists())
            inventory.return_value = self.boundary
            with self.assertRaises(PermissionError):
                guard.review_incident(active, "stale")
            guard.review_incident(active, reviewed)
            self.assertFalse(guard.Guard(None, self.state, []).blocked)
            self.assertTrue((self.state / ("incident-" + reviewed + ".json")).exists())

    @unittest.skipUnless(os.getuid() == 0, "Protected service directories require root.")
    def test_new_service_directory_ignores_a_strict_umask_but_existing_modes_are_refused(self):
        from hcm import managed_service as service
        previous = os.umask(0o077)
        self.addCleanup(os.umask, previous)
        service.root_directory(self.state / "created", 0o755)
        self.assertEqual((self.state / "created").stat().st_mode & 0o777, 0o755)
        (self.state / "existing").mkdir(mode=0o700)
        with self.assertRaises(PermissionError):
            service.root_directory(self.state / "existing", 0o755)

    def test_service_package_swaps_atomically_and_returns_to_the_exact_previous_files(self):
        import base64
        from hcm import managed_service as service
        package = self.state / "service"
        installed = package / "hcm"
        installed.mkdir(parents=True)
        module, added = installed / "managed_service.py", installed / "managed_desktop.py"
        module.write_text("release = 1")
        module.chmod(0o644)
        unit = self.state / service.SERVICE
        unit.write_text(service.UNIT)
        source = {module.name: b"release = 2", added.name: b"enabled = True", service.SERVICE: service.UNIT.encode()}
        with patch("os.fchown"), patch.object(service, "CODE", package), patch.object(service, "STATE", self.state), \
                patch.object(service, "payload", return_value=source), patch.object(service, "UNIT_PATH", unit), \
                patch.object(service.subprocess, "run"):
            before = {"files": guard.fingerprint([module, unit])}
            hashes = service.digests(source)
            record = {"before": before, "package": None, "units": {
                          "before": base64.b64encode(service.UNIT.encode()).decode(),
                          "after": base64.b64encode(service.UNIT.encode()).decode()},
                      "after": {"files": {str(module): hashes[module.name], str(added): hashes[added.name],
                                          str(unit): hashes[service.SERVICE]}}}
            service.stage_package(record)
            self.assertEqual(guard.private_record(self.state / "pending-policy.json")["package"], record["package"])
            for _ in range(2):
                service.select_package(record, "after")
                self.assertEqual((module.read_text(), added.read_text(), unit.read_text()),
                                 ("release = 2", "enabled = True", service.UNIT))
            for _ in range(2):
                service.select_package(record, "before")
                self.assertEqual((module.read_text(), added.exists(), unit.read_text()),
                                 ("release = 1", False, service.UNIT))
            module.write_text("changed elsewhere")
            with self.assertRaises(service.protected_engine.EngineRefused) as refused:
                service.select_package(record, "after")
            self.assertEqual(refused.exception.code, "update-drift")
            self.assertEqual(module.read_text(), "changed elsewhere")
