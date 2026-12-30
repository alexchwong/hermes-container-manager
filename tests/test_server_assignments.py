"""Private server review and durable publication with synthetic Linux listeners."""
from contextlib import ExitStack, redirect_stdout
import io
import json
import os
import secrets
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from hcm import managed_guard, managed_service as service, privilege
from test_vendor_model_route import VendorRouteTest as _VendorFixtures
from vendor_api_fixture import TOKEN


class AssignmentTest(unittest.TestCase):
    vendor = _VendorFixtures.vendor

    def setUp(self):
        stack = self.enterContext(ExitStack())
        self.output = stack.enter_context(redirect_stdout(io.StringIO()))
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.route = root / "model-route.json"
        self.policy = root / "config.yaml"
        self.journal = root / "pending-policy.json"
        managed_guard.durable_record(self.policy, {"kanban": {"dispatch_profiles": ["default"]}}, 0o644)
        self.owner = os.getuid()
        runtime = Mock(owner=self.owner)
        runtime.role.return_value = {"State": {"Running": False}}
        runtime.profiles.return_value = ["default"]
        runtime.inspect_role_config.return_value = b'["missing"]'
        self.guard = Mock(runtime=runtime, blocked=False, expected={
            "owner": self.owner, "installation": "test", "image": "pinned",
            "files": managed_guard.fingerprint([self.policy]),
        })
        self.stop, self.start = Mock(), Mock()
        for name, value in dict(STATE=root, MODEL_ROUTE=self.route, CODE=Path(service.__file__).resolve().parents[1],
                                owner_runtime=lambda: ({"owner": self.owner}, runtime), installed_files=lambda: [],
                                policy_paths=lambda: {"local": self.policy}, quiesce=self.stop, start_after_review=self.start,
                                getpass=Mock(return_value=TOKEN)).items():
            stack.enter_context(patch.object(service, name, value))
        stack.enter_context(patch.object(managed_guard, "Guard", return_value=self.guard))
        stack.enter_context(patch.object(managed_guard, "inventory", side_effect=lambda *args: {
            **self.guard.expected, "files": managed_guard.fingerprint([self.policy])}))
        stack.enter_context(patch.object(service.managed_runtime, "verify_daemon"))
        stack.enter_context(patch.object(service.managed_inference, "linux_link_disabled", return_value=True))
        stack.enter_context(patch.object(service.managed_inference, "observed_link_digest", return_value="b" * 64))
        stack.enter_context(patch.object(service.sys.stdin, "isatty", return_value=True))
        self.one = stack.enter_context(self.vendor("lmstudio"))
        self.two = stack.enter_context(self.vendor("lmstudio"))
        Path(str(self.two.received) + "-anonymous").touch()
        self.candidates = service.server_candidates(self.owner)
        self.keys = [key for key, row in self.candidates.items() if row["pid"] in (self.one.server.pid, self.two.server.pid)]
        self.assertEqual(len(self.keys), 2)
        self.changes = dict.fromkeys(self.keys, "local")

    def reference(self):
        old = managed_guard.private_record(self.route) if self.route.exists() else None
        return service.assignment_reference(self.guard.expected, old, self.owner, service.server_candidates(self.owner))

    def apply(self, changes, ref=None):
        service.review_assignments(ref or self.reference(), changes, int(time.monotonic()) + 600)

    def test_linux_cli_review_records_the_observed_digest_without_asking(self):
        reference = self.reference()
        observed = service.managed_inference.observed_link_digest
        with patch.object(service.managed_inference, "observed_link_digest", return_value="c" * 64):
            with self.assertRaises(service.AssignmentRefused) as refused:
                self.apply(self.changes, reference)
            self.assertEqual(refused.exception.code, "assignment-stale")
        # The CLI changes after the click, just before the approval is saved.
        with patch.object(service.managed_inference, "observed_link_digest", side_effect=["b" * 64, "c" * 64]):
            with self.assertRaises(service.AssignmentRefused) as refused:
                self.apply(self.changes, reference)
            self.assertEqual(refused.exception.code, "assignment-stale")
        with patch.object(service.managed_inference, "observed_link_digest", return_value=None):
            with self.assertRaisesRegex(PermissionError, "LM Link could not be verified"):
                self.apply(self.changes, self.reference())
        self.stop.assert_not_called()
        self.assertFalse(self.route.exists() or self.journal.exists())
        service.getpass.reset_mock()
        self.apply(self.changes, reference)
        self.assertEqual([call.args[0] for call in service.getpass.call_args_list], ["Dedicated vendor API token: "])
        saved = managed_guard.private_record(self.route)["servers"]
        self.assertEqual({item["authority"]["linkDigest"] for item in saved.values()}, {observed.return_value})
        self.assertNotIn("b" * 64, self.output.getvalue())
        self.assertGreaterEqual(service.managed_inference.linux_link_disabled.call_count, 2)

    def test_assignment_terminal_reports_cancel_stale_recovery_and_success(self):
        from contextlib import redirect_stderr
        from types import SimpleNamespace
        args = ["managed_service.py", "assign-servers", self.reference(), "--assignments",
                json.dumps(self.changes), "--review-until", str(int(time.monotonic()) + 600)]
        with (patch.object(service, "os", SimpleNamespace(**{**vars(os), "geteuid": lambda: 0})),
              patch.object(service.sys, "argv", args)):
            for code in ("assignment-cancelled", "assignment-stale", "assignment-recovery"):
                args[2] = "0"*64 if code == "assignment-stale" else self.reference()
                with (self.subTest(code=code), redirect_stderr(io.StringIO()) as err,
                      patch.object(service, "pending_maintenance", return_value=code == "assignment-recovery"),
                      patch.object(service, "getpass", side_effect=EOFError), self.assertRaises(SystemExit) as exit):
                    service.main()
                self.assertIn("HCM-FAILURE:" + code, err.getvalue())
                self.assertEqual(service.protected_engine.ASSIGNMENT_EXITS[code], exit.exception.code)
                self.assertFalse(self.route.exists() or self.journal.exists())
                self.stop.assert_not_called()
            with redirect_stderr(io.StringIO()) as err:
                service.main()
            self.assertEqual(err.getvalue(), "")
            self.assertEqual(set(managed_guard.private_record(self.route)["servers"]), set(self.keys))

    def test_assignment_outcomes_before_during_and_after_commit(self):
        import errno
        import subprocess
        from contextlib import redirect_stderr
        from types import SimpleNamespace

        def terminal(changes, reason):
            args = ["hcm", "assign-servers", self.reference(), "--assignments", json.dumps(changes),
                    "--review-until", str(int(time.monotonic()) + 600)]
            with (patch.object(service, "os", SimpleNamespace(**{**vars(os), "geteuid": lambda: 0})),
                  patch.object(service.sys, "argv", args), redirect_stderr(io.StringIO()) as err,
                  self.assertRaises(SystemExit) as end):
                service.main()
            self.assertIn("HCM-FAILURE:" + reason, err.getvalue())
            self.assertNotIn("private-canary", err.getvalue())
            self.assertEqual(service.protected_engine.ASSIGNMENT_EXITS[reason], end.exception.code)

        for reason, error in (*[(code, service.protected_engine.EngineRefused("private-canary", code))
                                for code in ("docker-socket", "docker-policy", "docker-tcp")],
                              ("docker-operation", service.managed_runtime.RuntimeRefused("private-canary")),
                              ("storage-full", OSError(errno.ENOSPC, "private-canary")),
                              ("cloud-boundary", service.cloud_boundary.BoundaryRefused("private-canary"))):
            with patch.object(self.guard, "check", side_effect=error):
                terminal(self.changes, reason)
            self.assertFalse(self.journal.exists())
            self.stop.side_effect = error
            terminal(self.changes, "assignment-" + reason)
            self.stop.side_effect = None
            service.recover_servers(self.guard, service.interrupted_change())
            self.assertFalse(managed_guard.private_record(self.route)["servers"])
        self.start.side_effect = subprocess.CalledProcessError(1, "private-canary")
        terminal(self.changes, "assignment-saved")
        self.assertFalse(self.journal.exists())
        self.assertEqual(set(managed_guard.private_record(self.route)["servers"]), set(self.keys))
        self.start.side_effect = subprocess.TimeoutExpired("private-canary", 1)
        terminal(dict.fromkeys(self.keys, "neither"), "assignment-saved")
        self.assertFalse(self.journal.exists())
        self.assertFalse(json.loads(self.policy.read_text())["providers"])

    def test_paused_writer_recovery_keeps_server_approvals_and_checks_stopped_identity(self):
        self.apply(self.changes)
        before = self.route.read_bytes(), self.policy.read_bytes()
        binding = managed_guard.private_record(self.route)
        runtime = self.guard.runtime
        self.guard.expected["roles"] = {"local": "one", "cloud": "two"}
        config = {"owner": self.owner, "installation": "test"}
        with patch.dict(os.environ, SUDO_UID=str(self.owner)), patch.object(
                service, "owner_configuration", return_value=config), patch.object(
                service, "runtime_for", return_value=runtime), patch.object(
                managed_guard, "inventory", return_value=self.guard.expected), patch.object(
                service.subprocess, "run") as stop:
            for role, identity in self.guard.expected["roles"].items():
                paused = {"Id": identity, "State": {"Paused": True, "Running": True, "Pid": 42, "StartedAt": "first"}}
                peer = next(key for key in self.guard.expected["roles"] if key != role)
                idle = {"Id": self.guard.expected["roles"][peer], "State": {
                    "Paused": False, "Running": False, "Pid": 0, "StartedAt": "earlier"}}
                runtime.role.side_effect = lambda name, _: paused if name == role else idle
                reviewed = service.paused_writer_reference(self.guard, binding, role)
                stop.reset_mock()
                self.start.reset_mock()
                with self.assertRaisesRegex(PermissionError, "paused process"):
                    service.recover_paused_writer("0" * 64, role)
                stop.assert_not_called()
                stopped = {"Running": False, "Paused": False}
                for observed in (paused, {"Id": "other", "State": stopped}):
                    evidence = iter((paused, observed))
                    runtime.role.side_effect = lambda name, _: next(evidence) if name == role else idle
                    with self.assertRaisesRegex(PermissionError, "verified stopped"):
                        service.recover_paused_writer(reviewed, role)
                self.start.assert_not_called()
                evidence = iter((paused, {"Id": identity, "State": stopped}))
                runtime.role.side_effect = lambda name, _: next(evidence) if name == role else idle
                service.recover_paused_writer(reviewed, role)
                self.start.assert_called_once()
                self.assertEqual(before, (self.route.read_bytes(), self.policy.read_bytes()))

    def test_conflicting_profile_blocks_new_grant_but_never_prevents_withdrawal(self):
        self.apply({self.keys[0]: "local"})
        before = self.route.read_bytes(), self.policy.read_bytes()
        self.stop.reset_mock()
        inspect = self.guard.runtime.inspect_role_config
        for cause in ("collision", "alias", "auxiliary", "fallback", "environment", "unknown"):
            inspect.return_value = json.dumps([cause])
            with self.assertRaisesRegex(PermissionError, cause):
                self.apply({self.keys[1]: "local"})
            self.assertEqual(before, (self.route.read_bytes(), self.policy.read_bytes()))
            self.stop.assert_not_called()
        self.apply({self.keys[0]: "neither"})
        self.assertFalse(managed_guard.private_record(self.route)["enabled"])

    def test_conflict_in_proposed_merged_settings_never_opens_access(self):
        self.guard.runtime.inspect_role_config.side_effect = ['["missing"]', '["collision"]']
        with self.assertRaisesRegex(PermissionError, "collision"):
            self.apply(self.changes)
        self.assertFalse(managed_guard.private_record(self.route)["enabled"])
        self.assertTrue(self.journal.exists())
        self.start.assert_not_called()

    def test_restore_closes_saved_model_access_and_discards_tuning(self):
        self.apply(self.changes)
        route = managed_guard.private_record(self.route)
        self.assertTrue(route["enabled"])
        service.disable_route()
        restored = managed_guard.private_record(self.route)
        self.assertFalse(restored["enabled"])
        self.assertNotIn("servers", restored)
        self.assertEqual(restored, {"role": "local", "enabled": False, **service.used_ports(route)})
        local = json.loads(service.fresh_policies()["local"])
        self.assertEqual(local.get("providers", {}), {})
        self.assertEqual(local["kanban"]["dispatch_profiles"], [])

    def test_stale_tuning_is_refused_at_review(self):
        from hcm import privilege
        with self.assertRaises(ValueError):
            privilege.managed_plan(self.route.parent, "nonce", "local-generation", "a" * 64, "local", generation={"seed": 0})

    def test_migration_private_handoff_survives_interruption_without_reopening(self):
        legacy = {"role": "local", "source": "windows-lmstudio", "enabled": True, "secret": TOKEN,
                  "generation": {"temperature": 0, "seed": 0, "top_p": 0.75, "top_k": 21, "repeat_penalty": 1.2},
                  "evidence": {"nativePort": 1234, "model": "approved"}}
        managed_guard.durable_record(self.route, legacy)
        record = {"transaction": secrets.token_hex(16), "boundary": self.guard.expected, "profiles": {"local": ["default"]}}
        with self.assertRaisesRegex(PermissionError, "update transaction"):
            service.migrate_model_access(self.guard, dict(record, transaction=record["transaction"][:16]))
        self.assertFalse(list(self.route.parent.glob("legacy-model-*.json")))
        self.assertEqual(managed_guard.private_record(self.route), legacy)
        original = managed_guard.durable_record

        def interrupt(path, *args):
            if path == self.policy:
                raise InterruptedError()
            return original(path, *args)

        terminal = self.route.parent / "tty"
        with (patch("builtins.open", side_effect=lambda _, *a, **kw: terminal.open(*a, **kw)),
              patch.object(managed_guard, "durable_record", side_effect=interrupt), self.assertRaises(InterruptedError)):
            service.migrate_model_access(self.guard, record)
        self.assertFalse(managed_guard.private_record(self.route)["enabled"])
        self.assertIn("seed = 0", terminal.read_text())
        self.assertIn("temperature = 0", terminal.read_text())
        self.assertNotIn(TOKEN, terminal.read_text() + self.output.getvalue())
        self.assertNotIn("0.75", self.output.getvalue())
        self.assertEqual(legacy, managed_guard.private_record(next(self.route.parent.glob("legacy-model-*.json"))))
        with patch.object(service, "tuning_handoff") as show:
            service.migrate_model_access(self.guard, managed_guard.private_record(self.journal))
            show.assert_not_called()
        self.assertNotIn("model", json.loads(self.policy.read_text()))
        self.assertEqual(json.loads(self.policy.read_text())["providers"], {})
        self.assertIn(1234, service.reserved_ports())
        self.assertFalse(managed_guard.private_record(self.route)["enabled"])

    def test_old_generation_rollback_closes_approval_and_keeps_private_copy(self):
        import base64
        self.guard.worker = None
        home = self.route.parent / "home"
        home.mkdir()
        self.guard.runtime.volume.return_value = home
        policy = self.policy.read_bytes()
        record = {"operation": "local-generation", "previousConfig": None, "before": self.guard.expected,
                  "policy": base64.b64encode(policy).decode(), "binding": {"source": "windows-lmstudio",
                  "enabled": True, "role": "local", "evidence": {"nativePort": 1240}, "generation": {"seed": 0}}}
        managed_guard.durable_record(self.journal, record)
        with patch.object(service, "no_volume_writers"), patch.object(service, "tuning_handoff") as display:
            service.recover_model_policy(self.guard, record)
            display.assert_called_once_with(record["binding"])
        self.assertFalse(managed_guard.private_record(self.route)["enabled"])
        self.assertIn(1240, service.reserved_ports())
        self.assertNotIn("extra_body", self.policy.read_text())
        self.assertFalse(self.journal.exists())

    def test_no_saved_tuning_needs_no_private_display(self):
        with patch("builtins.open") as terminal:
            service.tuning_handoff({})
            service.tuning_handoff({"generation": {}})
            terminal.assert_not_called()

    def test_active_assignment_review_is_bound_to_session_workers_and_deadline(self):
        self.apply(self.changes)
        self.stop.reset_mock()
        self.guard.worker = None
        self.guard.expected["roles"] = {"local": "agent", "cloud": "other"}
        running = {"Id": "agent", "State": {"Running": True, "Pid": os.getpid(), "StartedAt": "now"}}
        self.guard.runtime.role.side_effect = lambda role, image: (
            running if role == "local" else {"State": {"Running": False}})
        receipt = service.STATE / service.SESSION_RECORD
        managed_guard.durable_record(receipt, service.session_evidence(self.guard, "local", ("agent", os.getpid(), "now")))
        before = managed_guard.private_record(self.route)
        changes = {self.keys[0]: "neither"}
        with patch.object(service, "gateway_workers", return_value=(2, "a"*64)) as workers:
            session = service.assignment_session(self.guard)
            ref = service.assignment_reference(self.guard.expected, before, self.owner, self.candidates, session)
            workers.side_effect = [(2, "a"*64), (2, "b"*64)]
            with self.assertRaisesRegex(PermissionError, "session, workers"):
                self.apply(changes, ref)
            workers.side_effect = None
            with self.assertRaises(service.AssignmentRefused) as expired:
                service.review_assignments(ref, changes, int(time.monotonic()) - 1)
            self.assertEqual(expired.exception.code, "assignment-stale")
            self.stop.assert_not_called()
            self.assertFalse(self.journal.exists())
            self.assertEqual(managed_guard.private_record(self.route), before)
            def stop(guard):
                self.assertTrue(guard.approved_running(running))
                receipt.unlink()
                running["State"]["Running"] = False

            self.stop.side_effect = stop
            self.apply(changes, ref)
            self.stop.assert_called_once()
            self.assertIn("2 active Kanban tasks", self.output.getvalue())
            self.assertNotIn(self.keys[0], managed_guard.private_record(self.route)["servers"])
            with self.assertRaises(PermissionError):
                self.apply(changes, ref)
            self.stop.assert_called_once()

    def test_cancel_stale_and_ambiguous_grants_have_no_effect(self):
        with patch.object(service, "getpass", side_effect=KeyboardInterrupt), self.assertRaises(service.AssignmentRefused) as cancelled:
            self.apply(self.changes)
        self.assertEqual(cancelled.exception.code, "assignment-cancelled")
        for changes, ref in [(self.changes, "0" * 64), ({self.keys[0]: "cloud"}, None),
                             ({self.keys[1]: "neither"}, None)]:
            with self.assertRaises((PermissionError, ValueError)):
                self.apply(changes, ref)
        ref = self.reference()
        self.one.server.terminate()
        self.one.server.wait(timeout=5)
        with self.assertRaises(PermissionError):
            self.apply({self.keys[1]: "local"}, ref)
        self.stop.assert_not_called()
        self.assertFalse(self.route.exists() or self.journal.exists())

    def test_single_model_windows_review_stays_closed_after_full_withdrawal(self):
        self.apply(self.changes)
        for withdraw in (False, True):
            if withdraw:
                self.apply(dict.fromkeys(self.keys, "neither"))
            before = managed_guard.private_record(self.route)
            reference = service.model_reference(self.guard.expected, before)
            with self.assertRaises(ValueError):
                privilege.managed_plan(self.route.parent, "fixture", "model-bind", reference, "local",
                                       model_vendor="windows-lmstudio")
            self.assertEqual(managed_guard.private_record(self.route), before)
            self.assertIn(self.two.authority[4], service.reserved_ports())

    def test_mixed_review_reserves_native_ports_and_withdraws_unpaired(self):
        helper = Mock()
        helper.state.return_value = "connected"
        server = dict(source="windows-lmstudio", path=r"C:\Apps\LM Studio.exe", sha256="a"*64,
                      started="123", pid=555, port=1234, principal="host/S-1-5-21-1001",
                      listeners=["127.0.0.1"], linkDigest="b"*64)
        helper.report.return_value = {"servers": [server]}
        helper.link.return_value = True
        helper.evidence.return_value = {"launch": {"treeComplete": True, "members": [{"pid": 555, "started": "123"}]}}
        key = service.server_key(self.owner, 1234, server["sha256"], server["source"])
        with (patch.object(service.cloud_boundary, "network_mode", return_value="nat"),
              patch.object(service, "HelperClient", return_value=helper),
              patch.object(service.managed_inference.WindowsStudio, "listing", return_value={"data": [], "models": []})):
            self.apply({self.keys[0]: "local", key: "local"})
            record = managed_guard.private_record(self.route)
            self.assertEqual(set(service.checked_assignments(record, self.owner)), {key, self.keys[0]})
            self.assertEqual(service.RunningModel(self.guard).windows_targets(), [1234])
            self.assertIn(1234, service.reserved_ports())
            helper.link.assert_called_once()
            server["principal"] = "different/S-1-5-21-1001"
            with self.assertRaises(ValueError):
                service.assigned_target(self.owner, record["servers"][key], helper)
            helper.state.return_value = "closed"
            self.apply({key: "neither"})
            self.assertEqual(service.RunningModel(self.guard).windows_targets(), [1234])
            self.assertNotIn(key, managed_guard.private_record(self.route)["servers"])
            model = service.RunningModel(self.guard)
            self.guard.lock = helper.lock = service.threading.RLock()
            model.helper = helper
            helper.compare_workers.return_value = {"principal": "host/S-1-5-21-1001", "survivor": True}
            self.assertEqual(model.settle_windows(), [1234])
            helper.compare_workers.assert_called_with([[555, "123"]])
            helper.compare_workers.return_value["survivor"] = False
            self.assertEqual(model.settle_windows(), [])
            self.assertNotIn(1234, service.reserved_ports())
            self.assertNotIn(key, managed_guard.private_record(self.route)["servers"])

    def test_windows_move_requires_worker_exit_even_if_wsl_rebooted(self):
        helper = Mock()
        helper.state.return_value = "connected"
        server = dict(source="windows-ollama", path=r"C:\Apps\ollama.exe", sha256="a"*64,
                      started="123", pid=555, port=11434, principal="host/S-1-5-21-1001",
                      listeners=["127.0.0.1"], linkDigest=None)
        helper.report.return_value = {"servers": [server]}
        snapshot = dict(observed="234", survivor=False, launch={"mode": "serve", "treeComplete": True, "members": [
            {"pid": 555, "started": "123"}, {"pid": 556, "started": "124"}]})
        helper.evidence.return_value = snapshot
        key = service.server_key(self.owner, server["port"], server["sha256"], server["source"])
        with (patch.object(service.cloud_boundary, "network_mode", return_value="nat"),
              patch.object(service, "HelperClient", return_value=helper),
              patch.object(service.managed_inference.WindowsNative, "ollama_disabled", return_value=True),
              patch.object(service.managed_inference.WindowsNative, "listing", return_value={"models": []})):
            self.apply({key: "local"})
            self.assertIn(key, managed_guard.private_record(self.route)["pendingServers"])
            helper.disable_cloud.assert_not_called()
            server.update(started="345", pid=557)
            snapshot["survivor"] = True
            with patch.object(service.managed_inference, "BOOT_ID", "c"*36), self.assertRaises(PermissionError):
                self.apply({key: "local"})
            snapshot["survivor"] = False
            snapshot["launch"]["members"] = [{"pid": 557, "started": "345"}]
            self.apply({key: "local"})
            self.assertIn(key, managed_guard.private_record(self.route)["servers"])
            snapshot["observed"] = "456"
            self.apply({key: "cloud"})
            self.assertFalse(managed_guard.private_record(self.route)["enabled"])
            self.assertIn(11434, service.reserved_ports())
            with self.assertRaises(PermissionError):
                self.apply({key: "cloud"})
            server.update(started="567", pid=558)
            snapshot["launch"]["members"] = [{"pid": 558, "started": "567"}]
            self.apply({key: "cloud"})
            self.assertEqual(managed_guard.private_record(self.route)["servers"][key]["authority"]["role"], "cloud")
            self.assertNotIn(11434, service.reserved_ports())

    def test_linux_worker_published_during_stop_survives_recovery(self):
        from copy import deepcopy
        self.apply(self.changes)
        original = managed_guard.private_record(self.route)
        policy = json.loads(self.policy.read_bytes())
        key = service.server_key(self.owner, 11434, "a"*64, "ollama")
        self.guard.expected["roles"] = {"local": "a"*64, "cloud": "b"*64}
        self.guard.worker = None
        boot = service.managed_inference.BOOT_ID
        child = [os.getpid(), service.managed_inference.process_start(os.getpid())]
        for role, destination in (("cloud", "local"), ("local", "cloud")):
            for action in ("withdraw", "interrupt", "other", "incident", "legacy", "journal", "policy", "boundary"):
                with self.subTest(role=role, action=action):
                    record = deepcopy(original)
                    authority = dict(owner=self.owner, source="ollama", role=role, port=11434,
                                     executable="/tmp/ollama", sha256="a"*64, launch="b"*64, linkDigest=None)
                    live = dict(boot=boot, pid=22222222, start="123", workers=[[22222222, "123"]])
                    item = dict(authority=authority, authenticated=False, secret=None, live=live)
                    record["servers"][key] = item
                    managed_guard.durable_record(self.route, record)
                    managed_guard.durable_record(self.policy, policy, 0o644)
                    def drain(guard):
                        self.assertTrue(self.journal.exists())
                        live["workers"].append(child)
                        managed_guard.durable_record(self.route, record)
                        if action not in ("withdraw", "other"):
                            raise InterruptedError
                    self.stop.side_effect = drain
                    if action not in ("withdraw", "other"):
                        with self.assertRaises(InterruptedError):
                            self.apply({key: "neither"})
                        self.stop.side_effect = None
                        intent = service.interrupted_change()
                        self.guard.blocked = action == "incident"
                        if self.guard.blocked:
                            self.guard.incident = service.STATE / "incident.json"
                            managed_guard.durable_record(self.guard.incident, {"scope": "both"})
                        if action in ("legacy", "journal", "policy", "boundary"):
                            write = managed_guard.durable_record
                            stop_at = {"legacy": self.route, "journal": self.journal, "policy": self.policy,
                                       "boundary": service.STATE / "boundary.json"}[action]
                            def interrupt(path, *args):
                                write(path, *args)
                                if path == stop_at:
                                    raise InterruptedError
                            with patch.object(managed_guard, "durable_record", side_effect=interrupt), self.assertRaises(InterruptedError):
                                service.recover_servers(self.guard, intent)
                            if action == "legacy":
                                # v13 wrote the richer closed record with the original intent still on disk.
                                write(self.journal, intent)
                            elif action == "journal":
                                self.assertIn([role, boot, [child]], service.interrupted_change()["closed"]["priorWorkers"])
                            else:
                                self.assertEqual(service.interrupted_change()["closed"], managed_guard.private_record(self.route))
                        with patch.object(managed_guard, "halt", return_value=True):
                            service.recover_servers(self.guard, service.interrupted_change())
                        if self.guard.blocked:
                            self.assertTrue(self.guard.incident.exists())
                            self.guard.blocked = False
                            self.guard.incident.rename(service.STATE / ("reviewed-" + role))
                    else:
                        self.apply({self.keys[0] if action == "other" else key: "neither"})
                    saved = managed_guard.private_record(self.route)
                    self.assertFalse(self.journal.exists())
                    self.assertEqual(self.keys[1] in saved["servers"], action in ("withdraw", "other"))
                    if action == "other":
                        self.assertIn(child, saved["servers"][key]["live"]["workers"])
                        continue
                    self.assertIn([role, boot, [child]], saved.get("priorWorkers", []))
                    args = (saved, {key: item}, {}, {key: destination}, {key: {"port": 11434}})
                    with self.assertRaisesRegex(PermissionError, "retain context"):
                        service.assignment_history(*args)
                    with patch.object(service.managed_inference, "process_start", return_value=None):
                        self.assertNotIn("priorWorkers", service.assignment_history(*args))

    def test_repeated_recovery_keeps_windows_worker_and_gaps(self):
        self.apply(self.changes)
        self.stop.side_effect = InterruptedError
        with self.assertRaises(InterruptedError):
            self.apply(dict.fromkeys(self.keys, "neither"))
        self.stop.side_effect = None
        principal = "host/S-1-5-21-1001"
        intent = service.interrupted_change()
        first = [[556, "200"]]
        both = first + [[777, "222"]]
        def history(workers):
            return dict(workerProof=True, priorWorkers=[["local", "windows", workers]],
                        withdrawnWindows=[11434], windowsHistory={"11434": dict(
                            principal=principal, workers=workers, complete=False)})
        intent["closed"].update(history(first))
        managed_guard.durable_record(self.journal, intent)
        managed_guard.durable_record(self.route, dict(intent["closed"], **history(both), windowsGaps={principal: {}}))
        with patch.object(service, "publish_server_boundary", side_effect=InterruptedError), self.assertRaises(InterruptedError):
            service.recover_servers(self.guard, service.interrupted_change())
        service.recover_servers(self.guard, service.interrupted_change())
        saved = managed_guard.private_record(self.route)
        self.assertFalse(saved["servers"])
        self.assertEqual(saved["windowsGaps"], {principal: {}})
        for field, value in history(both).items():
            self.assertEqual(saved[field], value)
        for role in ("local", "cloud"):
            with self.assertRaises(service.AssignmentRefused) as refused:
                service.assignment_history(saved, {"new": {"authority": {"source": "windows-ollama"}}},
                                           {}, {"new": role}, {"new": {"server": {}}})
            self.assertEqual(refused.exception.code, "assignment-history")

    def test_recovery_checks_combined_journal_before_replacing_evidence(self):
        self.apply(self.changes)
        self.stop.side_effect = InterruptedError
        with self.assertRaises(InterruptedError):
            self.apply(dict.fromkeys(self.keys, "neither"))
        self.stop.side_effect = None
        intent = service.interrupted_change()

        def snapshot(port, count, principal):
            proof = dict(principal=principal, complete=False,
                         workers=[[i + 2, "123456789012345678"] for i in range(count)])
            return dict(intent["closed"], withdrawnWindows=[port], windowsHistory={str(port): proof},
                        cloudPorts=[port + 2], withdrawnUbuntu=[[port + 4, "a"*36, 10, "100"]])

        for case, count in (("overflow", 9000), ("account", 1), ("merge", 7000)):
            with self.subTest(case=case):
                closed = snapshot(1235, count, "pc/S-1-5-21-1001")
                current = (snapshot(1235, count, "pc/S-1-5-21-1002") if case == "account"
                           else snapshot(1236, count, "pc/S-1-5-21-1001"))
                managed_guard.durable_record(self.journal, dict(intent, closed=closed))
                managed_guard.durable_record(self.route, current)
                if case != "merge":
                    before = {p: p.read_bytes() for p in (self.journal, self.route, self.policy)}
                    for _ in range(2):
                        with self.assertRaises(service.AssignmentRefused) as refusal:
                            service.recover_servers(self.guard, service.interrupted_change())
                        self.assertEqual(refusal.exception.code, "assignment-recovery")
                        self.assertTrue(all(p.read_bytes() == data for p, data in before.items()))
                    continue
                service.recover_servers(self.guard, service.interrupted_change())
                saved = managed_guard.private_record(self.route)
                self.assertFalse(saved["enabled"] or saved["servers"] or self.journal.exists())
                self.assertEqual(saved["windowsHistory"], closed["windowsHistory"] | current["windowsHistory"])
                for field in ("withdrawnWindows", "cloudPorts", "withdrawnUbuntu"):
                    self.assertEqual(saved[field], closed[field] + current[field])

    def windows_ollama(self):
        self.guard.lock = service.threading.RLock()
        helper = Mock(lock=service.threading.RLock(), code=object())
        helper.state.return_value = "connected"
        server = dict(source="windows-ollama", path=r"C:\Apps\ollama.exe", sha256="a"*64,
                      started="100", pid=555, port=11434, principal="host/S-1-5-21-1001",
                      listeners=["127.0.0.1"], linkDigest=None)
        key = service.server_key(self.owner, 11434, server["sha256"], server["source"])
        helper.report.return_value = {"servers": [server]}
        def sample(instance, previous=()):
            return dict(observed=str(int(server["started"]) + 1), survivor=False, launch={"mode": "serve", "treeComplete": True,
                        "members": [{"pid": server["pid"], "started": server["started"]}]})
        helper.evidence.side_effect = sample
        self.enterContext(patch.object(service.cloud_boundary, "network_mode", return_value="nat"))
        self.enterContext(patch.object(service, "HelperClient", return_value=helper))
        self.enterContext(patch.object(service.managed_inference.WindowsNative, "ollama_disabled", return_value=True))
        self.enterContext(patch.object(service.managed_inference.WindowsNative, "listing", return_value={"models": []}))
        return helper, server, key

    def test_windows_ollama_confirmation_after_publication(self):
        helper, _, key = self.windows_ollama()
        keep = self.keys[0]
        self.apply({keep: "local"})
        initial = managed_guard.private_record(self.route)
        for case in ("expired", "error", "confirmed"):
            with self.subTest(case=case), patch.object(service, "time", wraps=time) as clock, \
                    patch.object(service.managed_inference.WindowsNative, "ollama_disabled", return_value=False):
                managed_guard.durable_record(self.route, initial)
                helper.disable_cloud.reset_mock()
                helper.disable_cloud.side_effect = OSError("private-canary") if case == "error" else None
                helper.disable_cloud.return_value = True
                deadline = int(time.monotonic()) + 600
                self.start.side_effect = (lambda: setattr(clock.monotonic, "return_value", deadline)) if case == "expired" else None
                if case == "confirmed":
                    service.review_assignments(self.reference(), {key: "local"}, deadline)
                else:
                    with self.assertRaises(service.AssignmentRefused) as outcome:
                        service.review_assignments(self.reference(), {key: "local"}, deadline)
                    self.assertEqual(outcome.exception.code, "assignment-ollama")
                self.assertEqual(helper.disable_cloud.call_count, int(case != "expired"))
                saved = managed_guard.private_record(self.route)
                self.assertEqual(saved["pendingServers"][key]["role"], "local")
                self.assertEqual(saved["servers"], initial["servers"])
                self.assertEqual(list(json.loads(self.policy.read_bytes())["providers"]), [keep])
                self.assertFalse(self.journal.exists())
                self.assertNotIn("private-canary", self.output.getvalue())

    def test_active_windows_batch_preserves_independent_approvals(self):
        helper, server, key = self.windows_ollama()
        sample = helper.evidence.side_effect
        keep, new = self.keys
        with (patch.object(service.managed_inference.WindowsNative, "ollama_disabled", return_value=False),
              self.assertRaises(service.AssignmentRefused) as refusal):
            self.apply({key: "local"}, "0" * 64)
        self.assertEqual(refusal.exception.code, "assignment-stale")
        self.stop.assert_not_called()
        helper.disable_cloud.assert_not_called()
        self.assertFalse(self.journal.exists() or self.route.exists())
        with (patch.object(service.managed_inference.WindowsNative, "ollama_disabled", return_value=False),
              self.assertRaises(service.AssignmentRefused) as outcome):
            helper.disable_cloud.return_value = False
            service.review_assignments(self.reference(), {key: "local"}, int(time.monotonic()) + 600)
        self.assertEqual(outcome.exception.code, "assignment-ollama")
        helper.disable_cloud.assert_called_once()
        self.assertFalse(self.journal.exists())
        saved = managed_guard.private_record(self.route)
        self.assertIn(key, saved["pendingServers"])
        self.assertFalse(saved["servers"])
        server.update(pid=556, started="200")
        self.apply({key: "local", keep: "local"})
        initial = managed_guard.private_record(self.route)
        policy = json.loads(self.policy.read_bytes())
        for case in ("combined", "withdraw", "add", "stopped", "missing", "unpaired", "detached", "earlier",
                     "replace-withdraw", "unknown-withdraw", "gap", "gap-withdraw", "gap-other", "extra", "extra-withdraw", "extra-gap",
                     "changed", "interrupt", "revision", "identity", "lost-worker", "duplicate"):
            with self.subTest(case=case):
                managed_guard.durable_record(self.route, initial)
                managed_guard.durable_record(self.policy, policy, 0o644)
                helper.evidence.side_effect = sample
                helper.code = object()
                model = service.RunningModel(self.guard)
                model.helper, model.role = helper, "local"
                record = managed_guard.private_record(self.route)
                target = model.server_routes("local", record, record["servers"], model.work, True)[key][0]
                model.channels[key] = Mock(assignment=record["servers"][key], revision=record["revision"], target=target)
                if case in ("lost-worker", "replace-withdraw"):
                    record["servers"][key]["live"]["workers"].append([777, "222"])
                    managed_guard.durable_record(self.route, record)
                if case == "unknown-withdraw":
                    record["servers"][key]["live"]["coverage"] = "unknown"
                    managed_guard.durable_record(self.route, record)
                if case == "earlier":
                    # The ambiguous worker disappears before the last sample.
                    earlier = sample(server)
                    earlier["launch"]["treeComplete"] = False
                    helper.evidence.side_effect = [earlier]
                    target.launch_identity()
                    helper.evidence.side_effect = sample
                def drain(_):
                    if case in ("missing", "lost-worker"):
                        helper.evidence.side_effect = OSError("offline")
                    if case == "unpaired":
                        helper.code = None
                    if case == "detached":
                        final = sample(server)
                        final["launch"]["treeComplete"] = False
                        helper.evidence.side_effect = None
                        helper.evidence.return_value = final
                    if case == "changed":
                        final = sample(server)
                        final["launch"]["members"].append({"pid": 777, "started": "222"})
                        helper.evidence.side_effect = None
                        helper.evidence.return_value = final
                    model.approval = ("gateway", 77, "now")
                    receipt = {"grants": managed_guard.reference(record)}
                    managed_guard.durable_record(service.STATE / service.SESSION_RECORD, receipt)
                    model.work.callback(service.retire_session)
                    with patch.object(service, "session_evidence", return_value=receipt):
                        if case.startswith(("gap", "extra", "replace", "unknown")):
                            # A scheduled sample publishes after intent, before Stop cancels inspections.
                            self.assertTrue(self.journal.exists())
                            late = sample(server)
                            if case.startswith("extra"):
                                late["launch"]["members"].append({"pid": 777, "started": "222"})
                            if case.startswith(("replace", "unknown")):
                                late["launch"]["members"].extend(dict(pid=n, started=str(n)) for n in (888, 999))
                            late["launch"]["treeComplete"] = "gap" not in case
                            helper.evidence.side_effect = [late, {"survivor": False}]
                            model.remember_workers(key, model.channels[key])
                            receipt["grants"] = managed_guard.reference(managed_guard.private_record(self.route))
                            helper.evidence.side_effect = OSError("final sample missed")
                        model.close()
                    if case in ("revision", "identity", "lost-worker", "duplicate"):
                        altered = managed_guard.private_record(self.route)
                        if case == "revision":
                            altered["revision"] = "b" * 16
                        elif case == "duplicate":
                            live = altered["servers"][key]["live"]
                            live["workers"].append(live["workers"][0])
                            live["coverage"] = "open"
                        elif case == "lost-worker":
                            live = altered["servers"][key]["live"]
                            live["workers"].pop()
                            live["coverage"] = "unknown"
                        else:
                            altered["servers"][key]["authority"]["principal"] = "other/S-1-5-21-1001"
                        managed_guard.durable_record(self.route, altered)
                    helper.evidence.side_effect = AssertionError("helper unavailable after drain")
                self.stop.side_effect = drain
                changes = {key: "neither", new: "local"}
                if case.endswith("withdraw"):
                    del changes[new]
                if case == "gap-other":
                    changes = {keep: "neither"}
                if case == "add":
                    del changes[key]
                if case == "stopped":
                    drain(None)
                    self.stop.side_effect = None
                if case in ("changed", "interrupt", "extra", "extra-gap", "revision", "identity", "lost-worker", "duplicate"):
                    if case in ("revision", "identity", "lost-worker", "duplicate"):
                        with self.assertRaisesRegex(PermissionError, "review recovery"):
                            self.apply(changes)
                    elif case != "interrupt":
                        with self.assertRaisesRegex(PermissionError, "Worker evidence changed"):
                            self.apply(changes)
                    else:
                        with patch.object(service, "publish_server_boundary", side_effect=InterruptedError), self.assertRaises(InterruptedError):
                            self.apply(changes)
                    self.stop.side_effect = None
                    service.recover_servers(self.guard, service.interrupted_change())
                    recovered = managed_guard.private_record(self.route)
                    self.assertFalse(recovered["servers"])
                    proof = recovered["windowsHistory"]["11434"]
                    if case in ("changed", "extra", "extra-gap", "lost-worker"):
                        self.assertIn([777, "222"], proof["workers"])
                        self.assertIn(["local", "windows", proof["workers"]], recovered["priorWorkers"])
                        self.assertEqual(proof["complete"], case == "changed")
                    elif case == "interrupt":
                        self.assertTrue(proof["complete"])
                else:
                    self.apply(changes)
                    saved = managed_guard.private_record(self.route)
                    if case == "gap-other":
                        self.assertEqual(set(saved["servers"]), {key})
                        self.assertEqual(saved["servers"][key]["live"]["coverage"], "unknown")
                    else:
                        self.assertEqual(saved["servers"][keep], initial["servers"][keep])
                        self.assertEqual(key in saved["servers"], case == "add")
                        self.assertEqual(new in saved["servers"], new in changes)
                    if key in changes:
                        proof = saved["windowsHistory"]["11434"]
                        self.assertEqual(proof["complete"], case in ("combined", "withdraw", "stopped"))
                        workers = [[556, "200"]] + ([[777, "222"]] if case == "extra-withdraw" else [])
                        if case.startswith(("replace", "unknown")):
                            workers.extend([[888,"888"], [999,"999"]])
                            if case.startswith("replace"):
                                workers.append([777,"222"])
                        self.assertCountEqual(proof["workers"], workers)
                        self.assertIn(["local", "windows", sorted(proof["workers"])], saved["priorWorkers"])
                    current = json.loads(self.policy.read_bytes())
                    self.assertEqual(current["kanban"], policy["kanban"])
                    self.assertEqual(set(current["providers"]), set(saved["servers"]))
                self.assertFalse(self.journal.exists())
                self.assertFalse((service.STATE / service.SESSION_RECORD).exists())

    def test_final_worker_observation_covers_both_moves_and_via_neither(self):
        self.guard.lock = service.threading.RLock()
        helper = Mock(lock=service.threading.RLock(), code=object())
        helper.state.return_value = "connected"
        server = dict(source="windows-ollama", path=r"C:\Apps\ollama.exe", sha256="a"*64,
                      started="100", pid=555, port=11434, principal="host/S-1-5-21-1001",
                      listeners=["127.0.0.1"], linkDigest=None)
        key = service.server_key(self.owner, 11434, server["sha256"], server["source"])
        helper.report.return_value = {"servers": [server]}
        state = {"late": False, "alive": False}
        def sample(instance, previous=()):
            rows = [{"pid": server["pid"], "started": server["started"]}]
            if state["late"]:
                rows.append({"pid": 777, "started": "222"})
            return dict(observed=str(int(server["started"]) + 1), survivor=state["alive"] and [777, "222"] in previous,
                        launch={"mode": "serve", "treeComplete": True, "members": rows})
        helper.evidence.side_effect = sample
        def restart():
            server.update(pid=server["pid"] + 1, started=str(int(server["started"]) + 100))
            state["late"] = False
        with (patch.object(service.cloud_boundary, "network_mode", return_value="nat"),
              patch.object(service, "HelperClient", return_value=helper),
              patch.object(service.managed_inference.WindowsNative, "ollama_disabled", return_value=True),
              patch.object(service.managed_inference.WindowsNative, "listing", return_value={"models": []})):
            self.apply({key: "local"})
            restart()
            self.apply({key: "local"})
            for role, destination, missed, via_neither in (
                    ("local", "cloud", False, False), ("cloud", "local", False, True),
                    ("local", "cloud", True, False), ("cloud", "local", True, False),
                    ("local", "cloud", True, True), ("cloud", "local", True, True)):
                session = service.RunningModel(self.guard)
                session.helper, session.role = helper, role
                record = managed_guard.private_record(self.route)
                target = session.server_routes(role, record, record["servers"], session.work, True)[key][0]
                active = managed_guard.private_record(self.route)
                self.assertEqual(active["servers"][key]["live"]["coverage"], "open")
                channel = Mock(assignment=active["servers"][key], revision=active["revision"], target=target)
                session.channels[key] = channel
                def drain(_):
                    state.update(late=True, alive=True)
                    session.approval = ("gateway", 77, "now")
                    receipt = {"grants": managed_guard.reference(active)}
                    managed_guard.durable_record(service.STATE / service.SESSION_RECORD, receipt)
                    session.work.callback(service.retire_session)
                    with patch.object(service, "session_evidence", return_value=receipt):
                        if missed:
                            session.remember_workers(key, channel)
                            receipt["grants"] = managed_guard.reference(managed_guard.private_record(self.route))
                            helper.evidence.side_effect = OSError("missed final sample")
                        session.close()
                        helper.evidence.side_effect = sample
                self.stop.side_effect = drain
                write = managed_guard.durable_record
                recovery = []
                def observe(path, value, *args):
                    if path == self.route and not value["enabled"] and self.journal.exists():
                        recovery.append(managed_guard.private_record(self.journal)["closed"])
                    write(path, value, *args)
                with patch.object(managed_guard, "durable_record", side_effect=observe):
                    self.apply({key: "neither" if via_neither else destination})
                self.assertTrue(recovery)
                for closed in recovery:
                    self.assertFalse(closed["enabled"])
                    self.assertIn([777, "222"], closed["priorWorkers"][0][2])
                self.stop.side_effect = None
                withdrawn = managed_guard.private_record(self.route)
                self.assertFalse(withdrawn["enabled"])
                self.assertIn([777, "222"], withdrawn["priorWorkers"][0][2])
                if not via_neither:
                    self.assertIn([777, "222"], withdrawn["pendingServers"][key]["processes"])
                if role == "local":
                    self.assertIn([777, "222"], withdrawn["windowsHistory"]["11434"]["workers"])
                    self.assertEqual(withdrawn["windowsHistory"]["11434"]["complete"], not missed)
                else:
                    self.assertEqual(bool(withdrawn.get("windowsGaps")), missed)
                if via_neither:
                    restart()
                    self.apply({key: destination})
                restart()
                with self.assertRaises(PermissionError):
                    self.apply({key: destination})
                self.assertFalse(managed_guard.private_record(self.route)["enabled"])
                state["alive"] = False
                if missed:
                    with self.assertRaisesRegex(service.AssignmentRefused, "history is incomplete"):
                        self.apply({key: destination})
                    self.assertFalse(managed_guard.private_record(self.route)["enabled"])
                    self.apply({key: "neither"})
                    for boot in (1, 2):
                        helper.compare_workers.return_value = dict(principal=server["principal"], survivor=False,
                            boot="a"*32 + "/" + str(boot)*32 + f"/{boot}/0")
                        self.assertEqual(bool(session.settle_windows()), boot == 1)
                    self.apply({key: destination})
                    restart()
                self.apply({key: destination})
                approved = managed_guard.private_record(self.route)["servers"][key]
                self.assertEqual(approved["authority"]["role"], destination)
                self.assertEqual(approved["live"]["coverage"], "complete")

    def test_incomplete_windows_use_cannot_be_repaired_by_a_lone_replacement(self):
        principal = "host/S-1-5-21-1001"
        helper = Mock(lock=service.threading.RLock(), code=object())
        self.guard.lock = service.threading.RLock()
        helper.evidence.return_value = {"survivor": False}
        for role, destination in (("local", "cloud"), ("cloud", "local")):
            auth = dict(principal=principal, role=role, source="windows-ollama", port=11434)
            for failure in ("legacy", "lost", "interrupt", "replaced", "unknown"):
                item = {"authority": auth, "live": {"pid": 55, "start": "123", "workers": [[55, "123"]]}}
                if failure != "legacy":
                    item["live"]["coverage"] = "unknown" if failure == "unknown" else "open"
                record = {"version": 2, "revision": "a"*16, "role": "local", "enabled": True, "servers": {"old": item}}
                managed_guard.durable_record(self.route, record)
                model = service.RunningModel(self.guard)
                model.helper, model.role = helper, role
                channel = Mock(assignment=item, revision=record["revision"])
                channel.target.pairing = helper.code
                model.channels["old"] = channel
                channel.fenced = False
                rows = [dict(id="old", windows=True, role=role, listening=True)]
                active, = model.assignment_status(rows, record)["localServers"]
                self.assertTrue(active["active"])
                self.assertEqual(active.get("historyIncomplete", False), failure in ("legacy", "unknown"))
                if failure == "interrupt":
                    model.work.callback(Mock(side_effect=InterruptedError()))
                    with self.assertRaises(InterruptedError):
                        model.close()
                else:
                    def final():
                        if failure == "replaced":
                            helper.code = object()
                            return {**item, "live": dict(item["live"])}
                        raise OSError("offline")
                    channel.target.server_record.side_effect = final
                    model.approval = ("gateway", 77, "now")
                    receipt = {"grants": managed_guard.reference(record)}
                    managed_guard.durable_record(service.STATE / service.SESSION_RECORD, receipt)
                    model.work.callback(service.retire_session)
                    with patch.object(service, "session_evidence", return_value=receipt):
                        model.close()
                    self.assertEqual(channel.target.server_record.called, failure not in ("legacy", "unknown"))
                self.assertEqual(managed_guard.private_record(self.route), record)
                stopped, = model.assignment_status(rows, record)["localServers"]
                self.assertFalse(stopped["active"])
                self.assertTrue(stopped["historyIncomplete"])
                service.disable_route()
                withdrawn = managed_guard.private_record(self.route)
                self.assertTrue(model.assignment_status([], withdrawn)["windowsRecheck"])
                self.assertEqual(withdrawn["priorWorkers"], [[role, "windows", [[55, "123"]]]])
                args = ({"new": item}, {}, {"new": destination}, {"new": {"server": {}}})
                with patch.object(service, "HelperClient", return_value=helper):
                    with self.assertRaisesRegex(PermissionError, "incomplete"):
                        service.assignment_history(withdrawn, *args)
                    for i in (1, 1, 2):
                        helper.compare_workers.return_value = dict(principal=principal, survivor=False,
                            boot="a"*32 + "/" + str(i)*32 + f"/{i}/0")
                        self.assertEqual(bool(model.settle_windows()), i == 1)
                        status = model.assignment_status([], managed_guard.private_record(self.route))
                        self.assertEqual(status["windowsRecheck"], i == 1)
                    cleared = managed_guard.private_record(self.route)
                    self.assertFalse(cleared["enabled"])
                    self.assertEqual(service.assignment_history(cleared, *args), {})

    def test_batch_preserves_dispatch_and_withdraws_offline(self):
        ref = self.reference()
        self.apply(self.changes, ref)
        self.assertEqual([call.args[0] for call in service.getpass.call_args_list].count("Dedicated vendor API token: "), 1)
        record = managed_guard.private_record(self.route)
        self.assertEqual(set(service.checked_assignments(record, self.owner)), set(self.keys))
        self.assertNotIn(TOKEN, self.policy.read_text() + self.output.getvalue())
        self.assertEqual(json.loads(self.policy.read_text())["kanban"]["dispatch_profiles"], ["default"])
        self.assertFalse(self.journal.exists())
        with self.assertRaises(PermissionError):
            self.apply(dict.fromkeys(self.keys, "neither"), ref)
        self.one.server.terminate()
        self.one.server.wait(timeout=5)
        self.apply(dict.fromkeys(self.keys, "neither"))
        withdrawn = managed_guard.private_record(self.route)
        self.assertFalse(withdrawn["enabled"])
        rows = service.assignment_rows(withdrawn, service.server_candidates(self.owner), self.owner)
        self.assertEqual({row["port"]: row["role"] for row in rows if row["id"] in self.keys},
                         {self.two.authority[4]: "neither"})
        self.assertEqual(json.loads(self.policy.read_text())["providers"], {})
        self.assertIn(self.two.authority[4], service.reserved_ports())

    def test_launch_keeps_unavailable_address_and_rechecks_live_grant(self):
        self.apply(self.changes)
        self.one.server.terminate()
        self.one.server.wait(timeout=5)
        record = managed_guard.private_record(self.route)
        self.guard.expected["roles"] = {"local": "a" * 64}
        self.guard.expected["files"] = managed_guard.fingerprint([self.policy])
        session = service.RunningModel(self.guard)
        session.role = "local"
        with ExitStack() as work:
            routes = session.local_routes(record, work)
            self.assertEqual({row[1] for row in routes.values()}, {self.one.authority[4], self.two.authority[4]})
            key, = [key for key, row in routes.items() if row[0] is not None]
            current = {"Id": "a" * 64, "State": dict(Running=True, Paused=False, Restarting=False, Pid=20, StartedAt="now")}
            verify = session.grant_check(record, key, current["State"], current["Id"])
            with patch.object(service.managed_runtime, "inspect", return_value=current):
                verify()
                managed_guard.durable_record(self.journal, {"operation": "assign-servers"})
                with self.assertRaises(PermissionError):
                    verify()
                self.journal.unlink()
                current["State"]["Pid"] = 21
                with self.assertRaises(PermissionError):
                    verify()
                current["State"]["Pid"] = 20
                managed_guard.durable_record(self.route, {**record, "revision": "5" * 16})
                with self.assertRaises(PermissionError):
                    verify()
                managed_guard.durable_record(self.route, record)
                self.policy.write_text("{}")
                with self.assertRaises(PermissionError):
                    verify()

    def test_cloud_grant_refuses_changed_profile_before_next_delivery(self):
        home = self.one.home
        self.guard.runtime.cloud_home.return_value = home
        self.guard.expected["roles"] = {"cloud": "a" * 64}
        self.guard.expected["files"] = managed_guard.fingerprint([self.policy])
        session = service.RunningModel(self.guard)
        session.role = "cloud"
        session.cloud_fingerprint = service.managed_runtime.cloud_policy_fingerprint(home)
        current = {"Id": "a" * 64, "State": dict(Running=True, Paused=False, Restarting=False, Pid=20, StartedAt="now")}
        record = {"enabled": True, "revision": "a" * 16, "servers": {"test": {"authority": {"role": "cloud"}}}}
        managed_guard.durable_record(self.route, record)
        with (patch.object(service, "policy_paths", return_value={"cloud": self.policy}),
              patch.object(service.managed_runtime, "inspect", return_value=current)):
            verify = session.grant_check(record, "test", current["State"], current["Id"])
            verify()
            config = home / "config.yaml"
            original = session.cloud_fingerprint
            with (patch.object(service.managed_runtime, "ManagedDocker") as reader,
                  patch.object(service, "review_cloud_provider") as review):
                config.write_text('{"model":{"provider":"lmstudio"}}')
                fingerprint = service.managed_runtime.cloud_policy_fingerprint(home)
                review.return_value = (fingerprint, "blocked", "model")
                with self.assertRaises(PermissionError):
                    verify()
                config.write_text('{}')
                fresh = service.managed_runtime.cloud_policy_fingerprint(home)
                review.return_value = (fresh, "absent", None)
                verify()
                review.assert_called_with(reader.return_value)
                self.assertEqual(session.cloud_fingerprint, original)
                config.write_text('{"model":{"provider":"lmstudio"}}')
                with self.assertRaises(PermissionError):
                    verify()
                self.assertEqual(review.call_count, 3)

                # The gateway can finish initialising a newer settings file
                # while the offline reader is inspecting the previous one.
                def initialise(_reader):
                    if config.read_text() == "{}":
                        config.write_text('{"model": {}}')
                    return service.managed_runtime.cloud_policy_fingerprint(home), "absent", None

                config.write_text('{}')
                review.side_effect = initialise
                with patch.object(service, "check_restored_cloud") as restored:
                    verify()
                    self.assertEqual(restored.call_count, 2)

                def unstable(_reader):
                    config.write_text(config.read_text() + " ")
                    return service.managed_runtime.cloud_policy_fingerprint(home), "absent", None

                review.side_effect = unstable
                with self.assertRaises(PermissionError):
                    verify()
                self.assertEqual(review.call_count, 7)

                # Another startup file can appear just after the offline read.
                def second_file(_reader):
                    snapshot = service.managed_runtime.cloud_policy_fingerprint(home)
                    if not (home / ".env").exists():
                        (home / ".env").write_text("")
                    return snapshot, "absent", None

                review.side_effect = second_file
                config.write_text("{}")
                with patch.object(service, "check_restored_cloud") as restored:
                    verify()
                    self.assertEqual(restored.call_count, 2)

    def test_ollama_change_preserves_other_fields_and_refuses_races(self):
        home = self.two.home
        folder = home / ".ollama"
        folder.mkdir(mode=0o700)
        path = folder / "server.json"
        for initial in (None, {"other": ["retained"], "disable_ollama_cloud": False}):
            if initial:
                path.write_text(json.dumps(initial))
                path.chmod(0o600)
            with service.ollama_directory(self.owner) as directory:
                original = service.ollama_settings(directory, self.owner)[1]
            service.write_disabled(self.owner, original)
            self.assertEqual(json.loads(path.read_text()), {**(initial or {}), "disable_ollama_cloud": True})
            with self.assertRaises(PermissionError):
                service.write_disabled(self.owner, original)
        path.write_text('{"before":1}')
        with service.ollama_directory(self.owner) as directory:
            original = service.ollama_settings(directory, self.owner)[1]
            path.write_text('{"other":2}')
            with self.assertRaises(PermissionError):
                service.write_disabled(self.owner, original)
            self.assertEqual(path.read_text(), '{"other":2}')
            path.chmod(0o666)
            with self.assertRaises(PermissionError):
                service.ollama_settings(directory, self.owner)
            path.unlink()
            path.symlink_to(self.two.settings)
            with self.assertRaises(OSError):
                service.ollama_settings(directory, self.owner)

    def test_worker_started_after_grant_survives_withdrawal_in_history(self):
        boot = service.managed_inference.BOOT_ID
        item = {"authority": {"source": "ollama", "role": "cloud"},
                "live": {"boot": boot, "pid": 22, "start": "10", "workers": [[22, "10"]]}}
        record = {"version": 2, "revision": "a"*16, "servers": {"key": item}}
        managed_guard.durable_record(self.route, record)
        session = service.RunningModel(self.guard)
        session.role = "cloud"
        session.approval = ("agent", 123, "now")
        self.guard.runtime.role.return_value = {"Id": "agent", "State": {"Running": True, "Pid": 123, "StartedAt": "now"}}
        channel = Mock(assignment=item, revision=record["revision"], lease=None, fenced=False)
        session.channels["key"] = channel
        channel.target.server_record.return_value = {**item, "live": {**item["live"], "workers": [[22, "10"], [23, "11"]]}}
        self.guard.expected["roles"] = {"cloud": "agent"}
        self.guard.worker = None
        managed_guard.durable_record(service.STATE / service.CLOUD_TABLE, {"table": "saved"})
        receipt = service.STATE / service.SESSION_RECORD
        with patch.object(session, "check_boundary"), patch.object(
                service.managed_inference, "process_start", return_value="555"):
            managed_guard.durable_record(receipt, service.session_evidence(self.guard, "cloud", session.approval))
            self.guard.lock = service.threading.RLock()
            with self.guard.lock:
                session.check()
                thread = session.inspections["key"][0]
            thread.join(2)
            self.assertFalse(thread.is_alive())
            channel.interrupt.assert_not_called()
            self.assertEqual(managed_guard.private_record(receipt),
                             service.session_evidence(self.guard, "cloud", session.approval))
        updated = managed_guard.private_record(self.route)
        self.assertEqual(updated["servers"]["key"], item)
        with patch.object(service.managed_inference, "process_start", side_effect=lambda pid: {23: "11"}.get(pid)):
            self.assertEqual(service.used_ports(updated)["priorWorkers"], [["cloud", boot, [[23, "11"]]]])
        managed_guard.durable_record(self.route, {**updated, "revision": "b"*16, "servers": {}})
        channel.target.server_record.return_value = {
            **item, "live": {**item["live"], "workers": [*item["live"]["workers"], [24, "12"]]}}
        with self.assertRaises(PermissionError):
            session.remember_workers("key", channel)
        self.assertEqual(managed_guard.private_record(self.route)["servers"], {})

    def test_detached_worker_needs_proven_exit_on_both_hosts(self):
        target = Mock()
        for host in ({}, {"boot": service.managed_inference.BOOT_ID}):
            live = {**host, "pid": 22, "start": "10"}
            before = {"live": {**live, "workers": [[22, "10"], [23, "11"]]}}
            after = {"live": {**live, "workers": [[22, "10"]]}}
            with self.subTest(host=host), patch.object(service.managed_inference, "process_start") as start:
                start.return_value = "11"
                target.helper.evidence.return_value = {"survivor": True}
                with self.assertRaises(PermissionError):
                    service.check_departed_workers(before, after, target)
                start.return_value = "13"
                target.helper.evidence.return_value = {"survivor": False}
                service.check_departed_workers(before, after, target)
        target.helper.evidence.assert_called_with(target.server, [[23, "11"]])

    def test_withdrawal_and_changed_port_do_not_clear_a_surviving_worker(self):
        boot = service.managed_inference.BOOT_ID
        item = {"authority": {"source": "ollama", "role": "cloud"},
                "live": {"boot": boot, "pid": 22, "start": "10", "workers": [[22, "10"], [23, "11"]]}}
        old = {"version": 2, "servers": {"old": item}}
        with patch.object(service.managed_inference, "process_start", side_effect=lambda pid: {23: "11"}.get(pid)):
            withdrawn = service.used_ports(old)
            self.assertEqual(withdrawn["priorWorkers"], [["cloud", boot, [[23, "11"]]]])
            with self.assertRaisesRegex(PermissionError, "retain context"):
                service.assignment_history(withdrawn, {"new": item}, {}, {"new": "local"}, {"new": {"port": 8080}})
        with patch.object(service.managed_inference, "process_start", return_value="12"):
            self.assertEqual(service.assignment_history(withdrawn, {"new": item}, {}, {"new": "local"},
                                                        {"new": {"port": 8080}}), {})

    def test_cancelled_windows_move_retains_native_workers_across_wsl_restart(self):
        previous = {"pendingServers": {"old": {"principal": "host/SID", "processes": [[55, "100"]]}}}
        withdrawn = service.used_ports(previous)
        item = {"authority": {"source": "windows-ollama"}}
        args = (withdrawn, {"new": item}, {}, {"new": "cloud"}, {"new": {"server": {"port": 11434}}})
        with patch.object(service, "HelperClient") as helper:
            helper.return_value.evidence.return_value = {"survivor": True}
            with self.assertRaisesRegex(PermissionError, "retain context"):
                service.assignment_history(*args)
            helper.return_value.evidence.assert_called_once_with({"port": 11434}, [[55, "100"]])
            helper.return_value.evidence.return_value = {"survivor": False}
            self.assertEqual(service.assignment_history(*args), {})

    def test_restart_requires_all_recorded_workers_to_exit(self):
        previous = {"boot": service.managed_inference.BOOT_ID, "after": 120, "processes": [[22, "10"], [23, "11"]]}
        with patch.object(service.managed_inference, "process_start", side_effect=lambda pid: {23: "11"}.get(pid)):
            self.assertFalse(service.restart_proven(previous, {"start": "121"}))
        with patch.object(service.managed_inference, "process_start", return_value=None):
            self.assertFalse(service.restart_proven(previous, {"start": "120"}))
            self.assertTrue(service.restart_proven(previous, {"start": "121"}))

    def test_ollama_access_stays_closed_until_restart_and_fresh_review(self):
        from contextlib import closing
        import shutil
        import socket
        import subprocess
        import sys
        import threading
        from hcm.managed_files import UnixConnection
        from vendor_api_fixture import OLLAMA

        home = self.two.home
        binary = home / "ollama"
        shutil.copyfile(sys.executable, binary)
        binary.chmod(0o700)
        (home / "serve").write_text(OLLAMA)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        def start():
            process = self.enterContext(subprocess.Popen(
                [binary, "serve"], cwd=home, stdout=subprocess.PIPE, text=True,
                env={"HOME": str(home), "PYTHONHOME": sys.base_prefix, "OLLAMA_KV_CACHE_DISK_SIZE": "0",
                     "OLLAMA_HOST": f"127.0.0.1:{port}"}))
            self.addCleanup(process.terminate)
            self.assertEqual(process.stdout.readline().strip(), "ready")
            return process

        process = start()
        key, = [key for key, item in service.server_candidates(self.owner).items() if item["pid"] == process.pid]
        (home / ".ollama").mkdir(mode=0o700)
        (home / "enabled").touch()
        with self.assertRaises(service.AssignmentRefused) as refusal:
            self.apply({key: "local"}, "0" * 64)
        self.assertEqual(refusal.exception.code, "assignment-stale")
        self.stop.assert_not_called()
        self.assertFalse(self.journal.exists() or self.route.exists() or (home / ".ollama/server.json").exists())
        (home / "enabled").unlink()
        self.start.side_effect = OSError("private-canary")
        with self.assertRaises(service.AssignmentRefused) as refusal:
            self.apply({key: "local"})
        self.assertEqual(refusal.exception.code, "assignment-saved")
        self.start.side_effect = None
        record = managed_guard.private_record(self.route)
        self.assertFalse(record["enabled"])
        self.assertIn(key, record["pendingServers"])
        self.assertTrue(service.server_mode(record, self.owner))
        with self.assertRaises(PermissionError):
            self.apply({key: "local"})
        process.terminate()
        process.wait(timeout=5)
        time.sleep(.05)
        start()
        self.apply({key: "local"})
        record = managed_guard.private_record(self.route)
        self.assertNotIn("pendingServers", record)
        target = self.enterContext(closing(service.assigned_target(self.owner, record["servers"][key])))
        path = home / "test.sock"
        channel = self.enterContext(service.managed_inference.Channel(
            path, target, target.model, None, Path("/proc/self/ns/pid").stat().st_ino, uid=self.owner))
        thread = threading.Thread(target=channel.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(channel.shutdown)

        def ask(model=None):
            with closing(UnixConnection(path, self.owner)) as client:
                if model is None:
                    client.request("GET", "/v1/models")
                else:
                    client.request("POST", "/v1/embeddings", json.dumps({"model": model, "input": "private"}),
                                   {"Content-Type": "application/json"})
                with client.getresponse() as result:
                    return result.status, json.load(result)
        self.assertEqual(ask()[1]["data"], [{"id": "small:7b", "object": "model"}])
        self.assertEqual(ask("small:7b")[0], 200)
        for name in ("remote", "new:cloud", "unlisted"):
            self.assertNotEqual(ask(name)[0], 200)
        (home / "enabled").touch()
        self.assertNotEqual(ask("small:7b")[0], 200)
        self.assertNotEqual(ask()[0], 200)
        self.assertEqual((home / "delivery").read_text(), "small:7b\n")
        self.apply({key: "cloud"})
        self.assertFalse(managed_guard.private_record(self.route)["enabled"])
        self.assertEqual(json.loads(self.policy.read_text())["providers"], {})

    def test_interrupted_drain_cannot_resume_a_gateway_or_clear_its_incident(self):
        self.apply(self.changes)
        self.guard.expected["roles"] = {"local": "a" * 64, "cloud": "b" * 64}
        self.guard.worker = None
        self.guard.incident = service.STATE / "incident.json"
        self.stop.side_effect = OSError("lost terminal during drain")
        with self.assertRaises(OSError):
            self.apply(dict.fromkeys(self.keys, "neither"))
        intent = service.interrupted_change()
        managed_guard.durable_record(service.STATE / service.SESSION_RECORD, {"role": "local"})
        with patch.object(service, "owner_configuration", return_value={"owner": self.owner, "installation": "test"}), \
                patch.object(service, "runtime_for", return_value=self.guard.runtime):
            with self.assertRaisesRegex(PermissionError, "Interrupted maintenance"):
                service.serve()
            self.guard.trip.assert_called_once()
        self.guard.blocked = True
        incident = {"time": 1, "scope": "both", "stopVerified": False}
        managed_guard.durable_record(self.guard.incident, incident)
        self.stop.side_effect = None
        with patch.object(managed_guard, "halt", side_effect=[False, True]):
            with self.assertRaises(PermissionError):
                service.recover_servers(self.guard, intent)
            self.assertTrue(self.journal.exists())
            self.assertFalse(managed_guard.private_record(self.route)["enabled"])
            service.recover_servers(self.guard, intent)
        self.assertFalse(self.journal.exists())
        self.assertTrue(self.guard.blocked)
        self.assertEqual(managed_guard.private_record(self.guard.incident), incident)
        self.assertEqual(managed_guard.private_record(self.route)["servers"], {})
        self.assertEqual(json.loads(self.policy.read_text())["providers"], {})

    def test_interrupted_publication_recovers_closed(self):
        with patch.object(service, "publish_server_boundary", side_effect=OSError):
            with self.assertRaises(OSError):
                self.apply(self.changes)
        self.start.assert_not_called()
        intent = service.interrupted_change()
        self.assertNotIn(TOKEN, self.journal.read_text())
        service.recover_servers(self.guard, intent)
        self.assertFalse(self.journal.exists())
        self.assertFalse(managed_guard.private_record(self.route)["servers"])
        self.assertEqual(json.loads(self.policy.read_text())["providers"], {})


del _VendorFixtures
