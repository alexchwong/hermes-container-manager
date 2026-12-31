"""CI tests of the real filesystem exchanges and maintenance review binding."""
from contextlib import ExitStack, contextmanager, nullcontext
import base64
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import zipfile
from unittest.mock import Mock, call, patch

from hcm import managed_backup, managed_guard, managed_runtime, managed_service, protected_engine
from hcm.privilege import current_plan, managed_plan


class AgentSwitchTest(unittest.TestCase):
    def setUp(self):
        self.volume_digests = dict.fromkeys(managed_runtime.VOLUMES, "a" * 64)
        self.enterContext(patch.object(managed_backup, "tree_digest", return_value="a" * 64))

    def test_stale_and_non_newer_upgrade_requests_leave_workloads_running(self):
        from test_guided_setup import agent_candidate

        service = managed_service
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = directory / "owner.json"
        receipt = agent_candidate()
        owner = {"owner": 1000, "installation": "a"*32, "key": "fixture", "agent": receipt}
        config.write_text(json.dumps(owner))
        observed = {"files": {str(config): hashlib.sha256(config.read_bytes()).hexdigest()}}
        with (patch.multiple(service, STATE=directory, CONFIG=config, RETAINED=directory / "retained"),
              patch.object(service.sys.stdin, "isatty", return_value=True),
              patch.object(service, "owner_runtime", return_value=(owner, Mock())),
              patch.object(managed_guard, "Guard") as guard,
              patch.object(service, "agent_switch_reference", return_value=("reviewed", receipt["version"], None)),
              patch.object(service.agent_release, "review", return_value=receipt) as review,
              patch.object(service, "quiesce") as stop):
            guard.return_value.expected = observed
            deadline = int(time.monotonic()) + 45
            with self.assertRaisesRegex(PermissionError, "changed"):
                service.change_agent("agent-upgrade", "stale", deadline, receipt)
            review.assert_not_called()
            with self.assertRaisesRegex(ValueError, "verified newer"):
                service.change_agent("agent-upgrade", "reviewed", deadline, receipt)
            stop.assert_not_called()
        self.assertFalse((directory / service.DATA_JOURNAL).exists())

    def test_switch_preflight_leaves_workloads_and_journal_unchanged(self):
        from test_guided_setup import agent_candidate

        service = managed_service
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = directory / "owner.json"
        receipt = agent_candidate()
        runtime = Mock(owner=1000, installation="a" * 32)
        owner = {"owner": runtime.owner, "installation": runtime.installation, "key": "fixture", "agent": receipt}
        config.write_text(json.dumps(owner))
        observed = {"files": {str(config): hashlib.sha256(config.read_bytes()).hexdigest()}}
        predecessor = {"owner": base64.b64encode(config.read_bytes()).decode(), "version": receipt["version"],
                       "boundary": {}, "snapshot": "a" * 32}
        with (patch.multiple(service, STATE=directory, CONFIG=config, RETAINED=directory / "retained"),
              patch.object(service.sys.stdin, "isatty", return_value=True),
              patch.object(service, "owner_runtime", return_value=(owner, runtime)),
              patch.object(managed_guard, "Guard") as guard,
              patch.object(service, "agent_switch_reference") as reference,
              patch.object(service.agent_release, "review", return_value=receipt),
              patch.object(service, "quiesce") as stop,
              patch("builtins.input", side_effect=AssertionError("Unexpected terminal approval")),
              patch.object(managed_runtime.ManagedDocker, "image", side_effect=managed_runtime.ImageMissing("missing predecessor"))):
            guard.return_value.expected = observed
            deadline = int(time.monotonic()) + 45
            reference.return_value = ("reviewed", "1.0.0", None)
            with self.assertRaisesRegex(PermissionError, "verified predecessor"):
                service.change_agent("agent-rollback", "reviewed", deadline)
            reference.return_value = ("reviewed", "1.3.0", predecessor)
            with self.assertRaises(managed_runtime.ImageMissing):
                service.change_agent("agent-rollback", "reviewed", deadline)
            stop.assert_not_called()
        self.assertFalse((directory / service.DATA_JOURNAL).exists())

    def test_interrupted_pair_recovery_preserves_exact_owner_bytes(self):
        service = managed_service
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        owner = directory / "owner.json"
        pending = directory / service.DATA_JOURNAL
        self.enterContext(patch.multiple(service, STATE=directory, CONFIG=owner))
        original_owner = b'{ "owner": 1000, "installation": "original", "key": "fixture" }\n'
        changed_owner = b'{"owner":1000,"installation":"original","key":"fixture","agent":{}}'
        old = {"owner": 1000, "installation": "original", "image": "old",
               "files": {str(owner): hashlib.sha256(original_owner).hexdigest()},
               "roles": {"cloud": "old-cloud", "local": "old-local"}}
        after = {**old, "image": "new", "files": {str(owner): hashlib.sha256(changed_owner).hexdigest()}}
        transaction = "f"*32
        originals = {**old["roles"], "copier": "old-copier"}
        archive = "hcm-agent-" + transaction + "-cloud"
        resources = {service.AGENT_RESOURCES[role]: identity for role, identity in originals.items()}
        cloud = service.AGENT_RESOURCES["cloud"]
        resources.update({archive: resources[cloud], cloud: "replacement"})
        owner.write_bytes(changed_owner)
        managed_guard.durable_record(directory / "boundary.json", old)
        pending.write_bytes(b"intent")
        before_runtime = Mock()
        before_runtime.volume_inventory.return_value = {}
        runtime = {"before": before_runtime, "after": Mock()}
        record = {"phase": "switching", "before": old, "after": after, "originals": originals,
                  "beforeOwner": base64.b64encode(original_owner).decode(),
                  "afterOwner": base64.b64encode(changed_owner).decode(),
                  "root": str(directory), "transaction": transaction, "volumes": {}, "volumeDigests": self.volume_digests}

        def engine(kind, *args):
            if kind == "container":
                return "\n".join(resources).encode()
            if kind == "rm":
                self.assertEqual(args, ("replacement",))
                del resources[cloud]
            elif kind == "rename":
                self.assertEqual(args, ("old-cloud", cloud))
                resources[cloud] = resources.pop(archive)
            else:
                self.fail(f"Unexpected engine action {kind}")

        def container(_, role, name, image, identity=None):
            observed = resources[name]
            self.assertEqual(image, "new" if observed == "replacement" else "old")
            if identity:
                self.assertEqual(identity, observed)
            return {"Id": observed, "Config": {"Labels": {"io.hermes-config-manager.migration": transaction}}}

        with (patch.object(service, "agent_switch_runtime", side_effect=lambda _, side: runtime[side]),
              patch.object(service, "agent_switch_container", side_effect=container),
              patch.object(service, "no_volume_writers"),
              patch.object(managed_runtime, "verify_daemon", return_value=directory),
              patch.object(managed_runtime, "run_engine", side_effect=engine),
              patch.object(managed_guard, "Guard") as guard):
            service.finish_agent_switch(record)
        self.assertEqual(owner.read_bytes(), original_owner)
        self.assertEqual(managed_guard.private_record(directory / "boundary.json"), old)
        self.assertEqual(managed_guard.private_record(directory / "copier.json"), {"id": "old-copier"})
        self.assertEqual(resources[cloud], "old-cloud")
        self.assertFalse(pending.exists())
        guard.return_value.inspect.assert_called_once()

    def test_committed_recovery_retains_original_containers_until_boundary_verification(self):
        service = managed_service
        transaction = "f" * 32
        roles = {name: "new-" + name for name in managed_runtime.ROLES}
        originals = {name: "old-" + name for name in service.AGENT_RESOURCES}
        archives = ["hcm-agent-" + transaction + "-" + name for name in originals]
        record = {"phase": "committed", "volumeDigests": self.volume_digests, "transaction": transaction, "originals": originals,
                  "before": {"image": "old"}, "after": {"image": "new", "roles": roles},
                  "root": "/docker", "volumes": {}, "newCopier": "new-copier", "afterOwner": "e30="}
        runtime = Mock()
        runtime.volume_inventory.return_value = {}
        with (patch.object(service, "agent_switch_runtime", return_value=runtime),
              patch.object(service, "agent_switch_container", return_value={"Id": "archive"}),
              patch.object(service, "agent_switch_pair"), patch.object(service, "no_volume_writers"),
              patch.object(managed_runtime, "verify_daemon", return_value=Path("/docker")),
              patch.object(managed_runtime, "run_engine", return_value="\n".join(archives).encode()) as engine,
              patch.object(managed_guard, "Guard") as guard):
            guard.return_value.inspect.side_effect = PermissionError("The protected boundary changed.")
            with self.assertRaisesRegex(PermissionError, "boundary changed"):
                service.finish_agent_switch(record)
        engine.assert_called_once_with("container", "ls", "--all", "--format", "{{.Names}}")

    def test_recovery_refuses_changed_mounts_network_copier_and_generation(self):
        service = managed_service
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        journal = directory / service.DATA_JOURNAL
        journal.write_bytes(b"recorded switch")
        roles = {name: "new-" + name for name in managed_runtime.ROLES}
        originals = {name: "old-" + name for name in service.AGENT_RESOURCES}
        for change in ("mount", "network", "copier", "generation"):
            with self.subTest(change=change):
                runtime = Mock(owner=1000)
                runtime.volume_inventory.return_value = {"cloud-home": "data"}
                record = {"phase": "committed", "volumeDigests": self.volume_digests, "transaction": "f" * 32, "originals": originals,
                          "before": {"image": "old"}, "after": {"image": "new", "roles": roles},
                          "root": str(directory), "volumes": runtime.volume_inventory.return_value,
                          "newCopier": "new-copier", "afterOwner": "e30="}
                if change == "generation":
                    runtime.volume_inventory.return_value = {"cloud-home": "replacement"}

                def role(name, image, *, name_override=None, **options):
                    container = options.get("name", name_override)
                    if name == "cloud" and change in ("mount", "network"):
                        raise PermissionError("Changed " + change)
                    return {"Id": roles[name], "Name": "/" + container, "State": {"Running": False}}
                # Validate the real recovery sequencing with a simulated protected engine.
                runtime.role.side_effect = lambda role_name, image, *, name: role(role_name, image, name_override=name)
                runtime.verify_copier.side_effect = PermissionError("Changed copier") if change == "copier" else (
                    lambda _code, _image, identity, *, name: {
                        "Id": identity, "Name": "/" + name, "State": {"Running": False}})
                with (patch.object(service, "STATE", directory),
                      patch.object(service, "agent_switch_runtime", return_value=runtime),
                      patch.object(service, "no_volume_writers"),
                      patch.object(service, "agent_switch_pair") as publish,
                      patch.object(managed_runtime, "verify_daemon", return_value=directory),
                      patch.object(managed_runtime, "run_engine", return_value=b"") as engine):
                    for _ in range(2):
                        with self.assertRaises(PermissionError):
                            service.finish_agent_switch(record)
                        self.assertEqual(journal.read_bytes(), b"recorded switch")
                    publish.assert_not_called()
                    self.assertTrue(all(call.args[:2] == ("container", "ls") for call in engine.call_args_list))

    def test_switch_checks_protected_contents_before_touching_containers(self):
        service = managed_service
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        runtime = Mock(owner=1000, installation="fixture")
        volumes = {}
        for key in managed_runtime.VOLUMES:
            volumes[key] = root / key
            volumes[key].mkdir()
        runtime.volume.side_effect = lambda docker_root, name: volumes[name]
        runtime.volume_inventory.return_value = {key: managed_backup.identity(path) for key, path in volumes.items()}
        journal = root / service.DATA_JOURNAL
        for phase in ("switching", "committed"):
            for digests, code in ((None, "recovery-changed"), ({}, "recovery-changed"),
                                  ({**self.volume_digests, "safe": "b" * 64}, None)):
                with self.subTest(phase=phase, digests=bool(digests), code=code):
                    record = dict(phase=phase, root=str(root), volumes=runtime.volume_inventory.return_value,
                                  before={}, after={}, volumeDigests=digests)
                    managed_guard.durable_record(journal, record)
                    with (patch.object(service, "STATE", root),
                          patch.object(service, "agent_switch_runtime", return_value=runtime),
                          patch.object(service, "no_volume_writers"),
                          patch.object(managed_runtime, "verify_daemon", return_value=root),
                          patch.object(managed_runtime, "run_engine") as docker):
                        if code:
                            with self.assertRaises(protected_engine.EngineRefused) as refused:
                                service.finish_agent_switch(record)
                            self.assertEqual(refused.exception.code, code)
                        else:
                            with self.assertRaisesRegex(PermissionError, "Protected data changed"):
                                service.finish_agent_switch(record)
                        docker.assert_not_called()
                    self.assertEqual(managed_guard.private_record(journal), record)
                    self.assertFalse((root / "maintenance-copies").exists())

    def test_current_portable_source_must_name_an_approved_repository(self):
        reference = "docker.io/nousresearch/hermes-agent@sha256:" + "f" * 64
        header = managed_backup.portable_header(reference)
        self.assertEqual(header, {"kind": "hcm-portable", "format": 4, "layout": 1, "runtime": reference})
        with self.assertRaises(ValueError):
            managed_runtime.portable_header({**header, "runtime": "docker.io/other/image@sha256:" + "f"*64})


class CombinedBackupTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(directory)
        self.marker = self.root / "retained.json"
        self.unit = self.root / "managed.service"
        self.output = io.TextIOWrapper(io.BytesIO())
        self.addCleanup(self.output.close)
        self.events = []
        self.record = {"id": "a" * 32, "name": "portable.zip", "size": 3, "digest": "b" * 64, "summary": {}}
        self.key = managed_backup.backup_envelope.ensure_key(self.root)
        self.review = {"reference": "c" * 64, "running": ["cloud"]}
        self.observed = {role: {"State": {"Running": role == "cloud", "Paused": False}}
                         for role in managed_runtime.ROLES}
        self.active = {"role": "cloud", "workers": 0, "approval": ("cloud", 10, "now"), "digest": "d" * 64}
        self.binding = managed_service.backup_stop_impact(self.review, self.observed, self.active)["binding"]
        runtime = Mock()
        runtime.role.side_effect = lambda role, image: self.observed[role]
        runtime.volume.return_value = self.root
        runtime.stores.return_value = nullcontext({})
        guard = Mock(blocked=False, expected={"files": {}, "image": "image"}, files=[])
        stack = self.enterContext(ExitStack())
        for name, replacement in dict(STATE=self.root, RETAINED=self.marker, UNIT_PATH=self.unit).items():
            stack.enter_context(patch.object(managed_service, name, replacement))
        self.quiet = stack.enter_context(patch.object(managed_service, "quiet_volumes"))
        self.retained_record = {"mode": "keep", "phase": "kept"}
        self.verify_kept = stack.enter_context(patch.object(managed_service, "verify_kept"))
        self.session = stack.enter_context(patch.object(managed_service, "assignment_session", side_effect=lambda *_: self.active))
        self.start = stack.enter_context(patch.object(managed_service, "start_after_review", side_effect=lambda: self.events.append("start")))
        self.quiesce = stack.enter_context(patch.object(managed_service, "quiesce", side_effect=lambda _: self.events.append("stop")))
        self.real_create, self.real_checked = managed_backup.create_portable, managed_backup.checked_portable
        self.create = stack.enter_context(patch.object(managed_backup, "create_portable", side_effect=self.create_backup))
        self.checked = stack.enter_context(patch.object(managed_backup, "checked_portable", side_effect=self.checked_archive))
        stack.enter_context(patch.object(managed_backup, "owner_backup_key", return_value=self.key))
        stack.enter_context(patch("sys.stdout", self.output))
        stack.enter_context(patch.object(managed_runtime, "verify_daemon", return_value=self.root))
        stack.enter_context(patch.object(managed_guard, "Guard", return_value=guard))
        stack.enter_context(patch.object(managed_guard, "inventory", return_value=guard.expected))
        for name, options in dict(
                state_lock=dict(side_effect=nullcontext), owner_runtime=dict(return_value=({"owner": 1000}, runtime)),
                pending_maintenance=dict(return_value=False), archive_binding=dict(return_value={"binding": "install"}),
                installed_payload_matches=dict(return_value=True), removal_review=dict(side_effect=lambda _: (self.review, {})),
                retention_record=dict(return_value=self.retained_record), no_volume_writers={},
                home_roots=dict(return_value={}), discard_sockets={}, held_controls=dict(return_value=None),
        ).items():
            stack.enter_context(patch.object(managed_service, name, **options))

    def create_backup(self, state, binding, roots, profiles, stores, records, approve, held, *, classify, key, versions):
        self.assertTrue(callable(classify))
        self.assertEqual(self.key, key)
        if not approve(self.record, {}):
            raise managed_backup.rejected("cancelled or changed")
        self.events.append("saved")
        return dict(self.record)

    def checked_archive(self, state, identifier, binding, *, classify, key):
        self.assertTrue(callable(classify))
        self.assertEqual(self.key, key)
        self.assertEqual(identifier, self.record["id"])
        self.assertEqual(binding, {"binding": "install"})
        self.events.append("verified")
        return nullcontext((io.BytesIO(b"ZIP"), self.record, {}, {}))

    def run_backup(self, retained=False, *, combined=True):
        return managed_service.portable_backup(combined=combined,
                                               reference=managed_service.removal_reference(self.retained_record) if retained else "c" * 64,
                                               stop_binding=None if retained else self.binding,
                                               review_until=int(time.monotonic()) + 600)

    def test_retained_creation_uses_recorded_image_through_reopen_and_export(self):
        from types import SimpleNamespace
        from test_guided_setup import agent_candidate

        agent = agent_candidate()
        binding = dict(owner=os.getuid(), installation="a"*32, runtime=agent["image"])
        runtime = managed_runtime.ManagedDocker(os.getuid(), binding["installation"], identity=agent)
        self.marker.touch()
        roots = {key: self.root / key for key in managed_backup.PORTABLE_SOURCES}
        stores = {}
        for key, path in roots.items():
            if key in managed_runtime.ORIGINAL_VOLUMES:
                path = path / "files"
                staging = path.parent / ".staging"
                staging.mkdir(parents=True)
                stores[key] = SimpleNamespace(root=path, staging=staging)
            path.mkdir()
            roots[key] = path
        note = roots["cloud-home"] / "note"
        note.write_bytes(b"fixture")

        def classify(paths, *, image):
            self.assertEqual(image, agent["image"])
            return [False] * len(paths)

        with (patch.object(managed_service, "owner_runtime", return_value=(binding, runtime)),
              patch.object(managed_service, "archive_binding", return_value=binding),
              patch.object(managed_service, "home_roots", side_effect=lambda *_: dict(roots)),
              patch.object(managed_runtime, "AGENT", (os.getuid(), os.getgid())),
              patch.object(managed_runtime, "private_path_batch", side_effect=classify),
              patch.object(runtime, "verify_runtime_image"),
              patch.object(runtime, "profiles", return_value=["default"]),
              patch.object(runtime, "volume_inventory", return_value={}),
              patch.object(runtime, "volume", side_effect=lambda _, key: self.root / key),
              patch.object(runtime, "stores", side_effect=lambda **kw: nullcontext(stores)),
              patch.object(managed_backup, "create_portable", self.real_create),
              patch.object(managed_backup, "checked_portable", self.real_checked)):
            # This fixture has one ordinary file. Fail its reader on each ZIP pass after planning.
            for combined in (False, True):
                for passed in (0, 1):
                    answers = [[False]] * (1 + passed) + [managed_runtime.RuntimeRefused("offline")]
                    with (self.subTest(combined=combined, passed=passed),
                          patch.object(managed_runtime, "private_path_batch", side_effect=answers),
                          self.assertRaisesRegex(managed_runtime.RuntimeRefused, "offline")):
                        self.run_backup(retained=True, combined=combined)
                    self.assertFalse(list((self.root / "backups").iterdir()))
            checks = iter((False, True))
            def change_source(*_):
                if next(checks):
                    note.write_bytes(b"changed")
            self.quiet.side_effect = change_source
            with self.assertRaises(managed_backup.BackupRejected):
                self.run_backup(retained=True)
            self.assertFalse(list((self.root / "backups").iterdir()))
            self.quiet.side_effect = None
            self.run_backup(retained=True, combined=False)
            self.run_backup(retained=True)
            self.output.flush()
            first, second, digest, data = self.output.buffer.getvalue().split(b"\n", 3)
            self.assertEqual(hashlib.sha256(data).hexdigest(), digest.decode())
            for line in (first, second):
                saved = json.loads(line)
                with self.real_checked(self.root, saved["id"], binding,
                                       classify=managed_service.portable_classifier(runtime)) as (stream, _, manifest, _):
                    self.assertEqual(manifest["runtime"], agent["image"])
                    self.assertEqual(hashlib.sha256(stream.read()).hexdigest(), saved["digest"])

    def test_stop_evidence_is_revalidated_before_any_effect(self):
        for change in ("reference", "paused", "running", "session", "workers", "lost-zero"):
            with self.subTest(change=change):
                with patch.dict(self.review), patch.dict(self.active), patch.dict(self.observed["cloud"]["State"]):
                    if change == "reference":
                        self.review["reference"] = "e" * 64
                    elif change == "paused":
                        self.observed["cloud"]["State"]["Paused"] = True
                    elif change == "running":
                        self.observed["cloud"]["State"]["Running"] = False
                    elif change == "session":
                        self.active["approval"] = ("cloud", 99, "later")
                    elif change == "workers":
                        self.active["workers"] = 1
                    else:
                        self.session.side_effect = PermissionError("count unavailable")
                    with self.assertRaises(protected_engine.EngineRefused) as refusal:
                        self.run_backup()
                    self.assertEqual(refusal.exception.code, "backup-unstarted")
                self.quiesce.assert_not_called()
                self.create.assert_not_called()
                self.start.assert_not_called()

    def test_installed_send_starts_after_service_restart(self):
        self.run_backup()
        self.assertEqual(self.events, ["stop", "saved", "start", "verified"])
        self.output.flush()
        receipt, digest, data = self.output.buffer.getvalue().split(b"\n", 2)
        self.assertEqual((json.loads(receipt), digest.decode(), data), (self.record, self.record["digest"], b"ZIP"))

    def test_restart_failure_sends_receipt_only(self):
        self.start.side_effect = OSError("service start failed")
        with self.assertRaises(OSError):
            self.run_backup()
        self.checked.assert_not_called()
        self.assertEqual(json.loads(self.output.buffer.getvalue()), self.record)

    def test_installed_source_and_reopen_drift_follow_quiesce(self):
        self.quiet.side_effect = [None, PermissionError("storage in use")]
        with self.assertRaises(PermissionError):
            self.run_backup()
        self.assertEqual(self.events, ["stop", "start"])
        self.assertFalse(self.output.buffer.getvalue())

        self.events.clear()
        self.quiet.side_effect = None
        self.checked.side_effect = lambda *args, classify, key: protected_engine.refuse("recovery-changed")
        with self.assertRaises(protected_engine.EngineRefused) as refusal:
            self.run_backup()
        self.assertEqual(refusal.exception.code, "recovery-changed")
        self.assertEqual(self.events, ["stop", "saved", "start"])
        self.assertEqual(json.loads(self.output.buffer.getvalue()), self.record)

    def test_retained_success_and_stale_review_start_no_service(self):
        self.marker.touch()
        with self.assertRaises(protected_engine.EngineRefused):
            managed_service.portable_backup(reference="d" * 64, review_until=int(time.monotonic()) + 600)
        self.assertFalse(self.output.buffer.getvalue())
        self.run_backup(retained=True)
        self.assertEqual(self.events, ["saved", "verified"])
        self.verify_kept.assert_called_once()
        self.quiesce.assert_not_called()
        self.start.assert_not_called()

    def test_unverified_retained_state_and_installed_drift_refuse(self):
        self.marker.touch()
        self.verify_kept.side_effect = PermissionError("retained evidence changed")
        with self.assertRaises(PermissionError):
            self.run_backup(retained=True)
        self.unit.touch()
        with self.assertRaises(protected_engine.EngineRefused) as refusal:
            self.run_backup(retained=True)
        self.assertEqual(refusal.exception.code, "backup-unstarted")
        self.verify_kept.assert_called_once()
        self.create.assert_not_called()
        self.quiesce.assert_not_called()
        self.start.assert_not_called()


class GenerationTest(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.volumes = {}
        for name in managed_runtime.VOLUMES:
            path = self.root / name / "_data"
            path.mkdir(parents=True)
            (path / "marker").write_text(name + "/saved")
            self.volumes[name] = path
        installation = self.root / "installation"
        installation.mkdir()
        self.boundary = {"schema": 1, "installation": "ab" * 16, "owner": 1000, "image": "original",
                         "network": "original", "files": {"/state/owner.json": "key",
                         "/code/managed_service.py": "old", "/system/hermes-config-manager.service": "unit"}}
        self.snapshot = managed_backup.snapshot(self.root, {**self.volumes, "installation": installation}, self.boundary)
        self.record = managed_backup.backup_record(self.root, self.snapshot.name)
        for path in self.volumes.values():
            (path / "marker").write_text("current")

    def test_partial_exchange_can_be_reversed_after_process_loss(self):
        transaction = secrets.token_hex(16)
        generation = managed_backup.stage_generations(self.snapshot, self.record, self.volumes, transaction)
        exchange = managed_backup.exchange_generation

        def interrupt(live, held):
            exchange(live, held)
            raise RuntimeError("simulated process loss")

        with patch.object(managed_backup, "exchange_generation", side_effect=interrupt):
            with self.assertRaisesRegex(RuntimeError, "process loss"):
                managed_backup.activate_generations(self.volumes, transaction, generation)
        self.assertEqual((self.volumes["library"] / "marker").read_text(), "library/saved")
        self.assertEqual((self.volumes["safe"] / "marker").read_text(), "current")
        managed_backup.activate_generations(self.volumes, transaction, generation, rollback=True)
        managed_backup.activate_generations(self.volumes, transaction, generation, rollback=True)
        for volume in self.volumes.values():
            self.assertEqual((volume / "marker").read_text(), "current")

    def test_unknown_generation_is_refused_before_any_exchange(self):
        transaction = secrets.token_hex(16)
        generation = managed_backup.stage_generations(self.snapshot, self.record, self.volumes, transaction)
        volume = self.volumes["safe"]
        volume.rename(volume.with_name("unrelated"))
        volume.mkdir()
        with self.assertRaises(PermissionError):
            managed_backup.activate_generations(self.volumes, transaction, generation)
        self.assertEqual((self.volumes["library"] / "marker").read_text(), "current")

    def test_corrupted_snapshot_prevents_staging_every_volume(self):
        (self.snapshot / "local-home" / "marker").write_text("corrupt")
        with self.assertRaises(managed_backup.BackupRejected) as rejected:
            managed_backup.stage_generations(self.snapshot, self.record, self.volumes, secrets.token_hex(16))
        self.assertEqual(rejected.exception.code, "backup-changed")
        self.assertFalse(list(self.root.rglob(".hcm-*")))

    def test_prior_code_generation_allowed_but_other_installations_and_storage_layouts_refused(self):
        fresh_code = {**self.boundary, "files": {**self.boundary["files"], "/code/managed_service.py": "new"}}
        self.assertTrue(managed_backup.compatible(self.boundary, fresh_code))
        for key, changed in (("schema", 2), ("installation", "cd" * 16), ("image", "different")):
            with self.subTest(key=key):
                self.assertFalse(managed_backup.compatible(self.boundary, {**fresh_code, key: changed}))

    def test_storage_inspection_is_read_only_and_counts_physical_files_once(self):
        plan = managed_plan(self.root, "a" * 32, "inspect-storage")
        self.assertEqual(plan, current_plan(self.root, plan))
        self.assertEqual(plan["actions"][0][-1], "inspect-storage")
        for invalid in ({"mode": "delete"}, {"reference": "a" * 64}, {"choice": "fresh"}):
            with self.assertRaises(ValueError):
                managed_plan(self.root, "a" * 32, "inspect-storage", **invalid)
        first, second = self.volumes["safe"], self.volumes["library"]
        data = first / "extra"
        data.write_bytes(b"shared")
        os.link(data, second / "link")
        (first / "alias").symlink_to(self.snapshot, target_is_directory=True)
        usage = managed_backup.StorageUsage()
        for key, path in (("safe", first), ("library", second)):
            usage.scan(key, path)
        result = usage.result()
        self.assertEqual(result["logicalBytes"], 6 + (first / "alias").lstat().st_size + sum((p / "marker").stat().st_size for p in (first, second)))
        self.assertEqual(result["sharedBytes"], 6)
        self.assertFalse(result["lowerBound"])
        self.assertEqual(result["incomplete"], [])
        self.assertIsNone(result["reclaimableBytes"])

    def test_portable_tuple_and_private_batch_fail_closed(self):
        header = dict(kind="hcm-portable", format=4, layout=1, runtime="docker.io/nousresearch/hermes-agent@sha256:" + "a" * 64)
        managed_runtime.portable_header(header)
        for key, value in (("kind", "uninstall"), ("format", True), ("layout", 1.0),
                           ("runtime", "unknown"), ("layout", 2), ("format", None)):
            with self.assertRaises(ValueError):
                managed_runtime.portable_header({**header, key: value})
        with patch.object(managed_runtime, "run_engine") as engine:
            for path in ("/absolute", "other/../profile", "./alias", "a//b"):
                with self.assertRaises(ValueError):
                    managed_runtime.private_path_batch([path], image=header["runtime"])
            engine.assert_not_called()
            engine.return_value = b"[true, false]"
            names = ["auth.json", "private-name.txt"]
            self.assertEqual(managed_runtime.private_path_batch(names, image=header["runtime"]), [True, False])
            self.assertNotIn("private-name.txt", str(engine.call_args.args))
            self.assertNotIn("--mount", engine.call_args.args)
            self.assertEqual(json.loads(engine.call_args.kwargs["payload"]), names)
            for reply in (b"not JSON", b"[]", b"[0,1]", b"[true]", b"null"):
                engine.return_value = reply
                with self.assertRaises(managed_runtime.RuntimeRefused):
                    managed_runtime.private_path_batch(names, image=header["runtime"])

    def test_snapshot_owner_unit_and_verified_predecessor(self):
        units = managed_service.SUPPORTED_UNITS
        unit = "/system/hermes-config-manager.service"
        owner = "/state/owner.json"

        def revision(data):
            return {**self.boundary, "files": {unit: hashlib.sha256(data).hexdigest(), owner: "binding"}}

        current = revision(units[0])
        self.assertIn("FileDescriptorStorePreserve=yes", managed_service.UNIT)
        # An orderly stop must not kill ss or Docker helpers while guard.check
        # still needs their result. Keep the final group-wide forced stop.
        self.assertEqual([line for line in managed_service.UNIT.splitlines() if line.startswith("KillMode=")],
                         ["KillMode=mixed"])
        self.assertNotIn("SendSIGKILL=no", managed_service.UNIT)
        self.assertTrue(managed_backup.compatible(current, current, units))
        self.assertFalse(managed_backup.compatible(revision(b"older unit"), current, units))
        self.assertFalse(managed_backup.compatible(current, revision(b"unknown"), units))
        for changed in ("drift", None):
            other = revision(units[0])
            if changed:
                other["files"][owner] = changed
            else:
                del other["files"][owner]
            self.assertFalse(managed_backup.compatible(other, current, units))

    def test_backup_inspection_rehashes_snapshot_and_never_mutates_it(self):
        def scan():
            usage = managed_backup.StorageUsage()
            items = managed_backup.inspect_backups(self.root, usage, self.boundary, set(), self.volumes, ())
            return items, usage.result()

        items, totals = scan()
        self.assertTrue(items[0]["compatible"])
        self.assertGreater(totals["categories"]["snapshot"], 0)
        changed = self.snapshot / "safe/marker"
        changed.write_bytes(b"changed")
        items, totals = scan()
        self.assertEqual(items, [])
        self.assertTrue(totals["lowerBound"])
        self.assertEqual(changed.read_bytes(), b"changed")

    def test_maintenance_copy_cleanup_waits_for_recovery_and_preserves_unknown_data(self):
        service = managed_service
        temporary = managed_backup.snapshot(self.root, self.volumes, self.boundary, temporary=True)
        unknown = temporary.parent / ("a" * 32)
        unknown.mkdir(mode=0o700)
        (unknown / "marker").write_text("keep")
        installation = self.boundary["installation"]
        journal = self.root / service.DATA_JOURNAL
        with patch.object(service, "STATE", self.root):
            managed_guard.durable_record(journal, {"phase": "stopped"})
            service.clear_maintenance_copies(installation)
            self.assertTrue(temporary.is_dir())
            copies, unrecognized = managed_backup.maintenance_copies(self.root, installation)
            self.assertEqual(set(copies), {temporary.name})
            self.assertEqual(unrecognized, 1)
            journal.unlink()
            service.clear_maintenance_copies(installation)
        self.assertFalse(temporary.exists())
        self.assertEqual((unknown / "marker").read_text(), "keep")
        self.assertTrue(self.snapshot.is_dir())

    def test_interrupted_maintenance_copy_cleanup_keeps_ownership_until_retry(self):
        service = managed_service
        temporary = managed_backup.snapshot(self.root, self.volumes, self.boundary, temporary=True)
        installation = self.boundary["installation"]
        listdir, unlink = os.listdir, os.unlink

        def marker_first(path):
            return sorted(listdir(path), key=lambda name: (name != "temporary.json", name))

        def interrupt_with_private_data_left(path, *args, **kwargs):
            if path == "marker" and kwargs.get("dir_fd") is not None:
                raise InterruptedError("maintenance cleanup stopped")
            return unlink(path, *args, **kwargs)

        with patch.object(service, "STATE", self.root):
            with (patch.object(os, "listdir", side_effect=marker_first),
                  patch.object(os, "unlink", side_effect=interrupt_with_private_data_left),
                  self.assertRaisesRegex(InterruptedError, "maintenance cleanup stopped")):
                service.clear_maintenance_copies(installation)
            copies, unknown = managed_backup.maintenance_copies(self.root, installation)
            self.assertEqual(set(copies), {temporary.name})
            self.assertEqual(unknown, 0)
            self.assertEqual((temporary / "cloud-home/marker").read_text(), "current")
            service.clear_maintenance_copies(installation)
        self.assertFalse(temporary.exists())
        self.assertTrue(self.snapshot.is_dir())
        self.assertTrue(all((path / "marker").read_text() == "current" for path in self.volumes.values()))

    def test_keep_envelope_refuses_old_reinstall_and_removal_choices(self):
        retained = self.root / "retained.json"
        with (patch.object(managed_service, "STATE", self.root),
              patch.object(managed_service, "RETAINED", retained),
              patch.object(managed_service, "owner_runtime", return_value=({}, Mock())),
              patch.object(managed_runtime, "verify_daemon") as daemon):
            for phase in ("prepare", "removing", "kept", "purging", "backups-only", "reinstalling"):
                record = {"schema": 2, "mode": "keep", "removed": False, "phase": phase, "steps": {}}
                managed_guard.durable_record(retained, record)
                reference = managed_service.removal_reference(record)
                for mode in ("backup", "delete"):
                    with self.assertRaises(protected_engine.EngineRefused):
                        managed_service.resume_uninstall(reference, mode)
                for choice in ("fresh", "a" * 32):
                    with self.assertRaises(protected_engine.EngineRefused):
                        managed_service.begin_reinstall(Mock(), record, choice, reference)
                self.assertEqual(managed_guard.private_record(retained), record)
            daemon.assert_not_called()

    def test_old_snapshot_cannot_be_reviewed_as_a_portable_restore(self):
        with self.assertRaisesRegex(ValueError, "Review|available|summary"):
            managed_plan(self.root, "a" * 32, "portable-restore", "b" * 64, backup=self.snapshot.name)


    def test_reviewed_start_resets_only_the_managed_services_rate_counter(self):
        command = [managed_service.SYSTEMD]
        unit = managed_service.SERVICE
        with patch("hcm.managed_service.subprocess.run") as run:
            managed_service.start_after_review()
        self.assertEqual(run.call_args_list, [
            call([*command, "reset-failed", unit], check=True, timeout=30),
            call([*command, "start", unit], check=True, timeout=190),
        ])


class ServiceUpdateTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name)
        self.runtime = Mock(owner=os.getuid(), installation="test-installation")
        self.enterContext(patch.object(managed_service, "STATE", self.state))
        self.enterContext(patch.object(managed_service, "owner_configuration", return_value={"owner": self.runtime.owner}))
        self.enterContext(patch.object(managed_service, "owner_runtime", return_value=({}, self.runtime)))
        self.enterContext(patch.object(managed_service, "RETAINED", self.state / "retained.json"))
        self.enterContext(patch.object(managed_service, "recovery_guard", return_value=Mock()))

    def test_repair_checks_both_environments_before_touching_the_service(self):
        service = managed_service
        payload = {service.SERVICE: b"candidate"}
        package = managed_guard.reference(service.digests(payload))
        unit = self.state / "service"
        unit.write_bytes(b"installed")
        boundary = {"files": {str(unit): hashlib.sha256(unit.read_bytes()).hexdigest()},
                    "roles": {"cloud": "cloud-id", "local": "local-id"}}
        managed_guard.durable_record(self.state / "boundary.json", boundary)
        guard = Mock(expected=boundary, runtime=self.runtime, blocked=False)
        running = {identity: {"Running": False, "Paused": False} for identity in boundary["roles"].values()}
        self.enterContext(patch.dict(os.environ, {"SUDO_UID": "1001"}))
        self.enterContext(patch.object(service, "owner_configuration", return_value={"owner": 1001}))
        self.enterContext(patch.object(service.pwd, "getpwuid", return_value=Mock(pw_uid=1001)))
        self.enterContext(patch.object(service.sys.stdin, "isatty", return_value=True))
        self.enterContext(patch.multiple(service, UNIT_PATH=unit, SUPPORTED_UNITS={b"installed"}))
        self.enterContext(patch.object(service, "payload", return_value=payload))
        self.enterContext(patch.object(service, "runtime_for", return_value=self.runtime))
        self.enterContext(patch.object(service, "installed_files", return_value=[unit]))
        self.enterContext(patch.object(service, "MODEL_ROUTE", self.state / "route.json"))
        self.enterContext(patch.object(managed_guard, "Guard", return_value=guard))
        self.enterContext(patch.object(managed_guard, "inventory", return_value=boundary))
        self.enterContext(patch.object(managed_runtime, "inspect", side_effect=lambda _, identity:
                                      {"Id": identity, "State": running[identity]}))
        clean = self.enterContext(patch.object(service, "remove_setup"))
        start = self.enterContext(patch.object(service, "start_after_review"))
        systemd = self.enterContext(patch.object(service.subprocess, "run"))
        update = self.enterContext(patch.object(service, "update_service"))
        before = (self.state / "boundary.json").read_bytes()
        for same_package in (True, False):
            with patch.object(service, "installed_payload_matches", return_value=same_package):
                for identity, activity in (("cloud-id", "Running"), ("local-id", "Paused")):
                    with self.subTest(same_package=same_package, identity=identity):
                        running[identity][activity] = True
                        with self.assertRaisesRegex(protected_engine.EngineRefused, "restart the PC") as refused:
                            service.repair_service(package)
                        self.assertEqual(refused.exception.code, "repair-running")
                        clean.assert_not_called()
                        start.assert_not_called()
                        systemd.assert_not_called()
                        update.assert_not_called()
                        guard.check.assert_not_called()
                        self.assertEqual((self.state / "boundary.json").read_bytes(), before)
                        self.assertFalse((self.state / "incident.json").exists())
                        running[identity][activity] = False
        with patch.object(service, "installed_payload_matches", return_value=True):
            service.repair_service(package)
        start.assert_called_once_with()
        with patch.object(service, "installed_payload_matches", return_value=False):
            service.repair_service(package)
        update.assert_called_once_with(guard, package, runs=None)

    def test_update_retires_old_copies_after_own_cleanup(self):
        service = managed_service
        roots = {home: self.state / home for home in managed_backup.HOMES}
        for home, root in roots.items():
            root.mkdir()
            (root / "history").write_text(home)
        unit = self.state / "service"
        unit.write_bytes(b"installed unit")
        before = {"files": {str(unit): hashlib.sha256(unit.read_bytes()).hexdigest()},
                  "installation": self.runtime.installation}
        old = managed_backup.snapshot(self.state, roots, before, temporary=True)
        payload = {service.SERVICE: b"reviewed unit"}
        after = {**before, "files": {str(unit): service.digests(payload)[service.SERVICE]}}
        guard = Mock(expected=before, runtime=self.runtime)
        self.runtime.profiles.return_value = {}
        cleanup = self.state / service.CLEANUP

        def activate(*_):
            self.assertTrue(old.exists())
            self.assertTrue((self.state / "pending-policy.json").exists())
            service.move_record("pending-policy.json", service.CLEANUP)

        def interrupt(*_):
            self.assertTrue(old.exists())
            raise SystemExit("interrupted before activation")

        with (patch.multiple(service, UNIT_PATH=unit, CODE=self.state, SUPPORTED_UNITS=(b"installed unit",)),
              patch.object(service, "payload", return_value=payload),
              patch.object(service, "home_roots", return_value=roots),
              patch.object(service, "archive_binding", return_value={
                  "owner": self.runtime.owner, "installation": self.runtime.installation, "runtime": "fixture"}),
              patch.object(service, "guidance", return_value=None), patch.object(service, "quiesce"),
              patch.object(service, "stage_package"), patch.object(service, "select_package"),
              patch.object(service, "restore_update"), patch.object(service, "activate_update", side_effect=activate),
              patch.object(managed_runtime, "verify_daemon", return_value=self.state),
              patch.object(managed_guard, "inventory", return_value=after)):
            reviewed = managed_guard.reference(service.digests(payload))
            service.update_service(guard, reviewed)
            self.assertFalse(cleanup.exists())
            self.assertFalse(old.exists())
            old = managed_backup.snapshot(self.state, roots, before, temporary=True)
            with patch.object(service, "activate_update", side_effect=interrupt), self.assertRaises(SystemExit):
                service.update_service(guard, reviewed)
            self.assertTrue(old.is_dir())
            self.assertTrue((self.state / "pending-policy.json").exists())

    def test_update_reserves_archive_and_two_staged_home_pairs_before_stopping(self):
        roots = {}
        for home in managed_backup.HOMES:
            root = self.state / home
            root.mkdir()
            (root / "data").write_bytes(b"x" * 8192)
            roots[home] = root
        unit = self.state / "service"
        previous = b"fixture unit"
        unit.write_bytes(previous)
        payload = {managed_service.SERVICE: b"updated fixture unit"}
        review = managed_guard.reference(managed_service.digests(payload))
        twice = 2 * sum(managed_backup.tree_bytes(root) for root in roots.values())
        with (patch.object(managed_service, "UNIT_PATH", unit),
              patch.object(managed_service, "SUPPORTED_UNITS", {previous}),
              patch.object(managed_service, "payload", return_value=payload),
              patch.object(managed_runtime, "verify_daemon", return_value=self.state),
              patch.object(managed_service, "home_roots", return_value=roots),
              patch.object(managed_backup.shutil, "disk_usage", return_value=Mock(free=twice + managed_backup.SPACE_MARGIN)),
              patch.object(managed_service, "quiesce", side_effect=AssertionError("update stopped work before checking rollback space"))):
            with self.assertRaises(OSError) as error:
                managed_service.update_service(Mock(expected={"files": {}}, runtime=self.runtime), review)
            self.assertEqual(error.exception.errno, errno.ENOSPC)

    def test_update_refuses_a_different_run_before_any_effect(self):
        service = managed_service
        boundary = {"image": "local", "roles": {"cloud": "cloud-id", "local": "local-id"}, "files": {}}
        observed = {role: {"Id": identity, "State": {"Pid": 7, "StartedAt": "first", "Running": True, "Paused": False}}
                    for role, identity in boundary["roles"].items()}
        self.runtime.role.side_effect = lambda role, _: observed[role]
        runs = service.environment_run_reference(self.runtime, boundary)
        reference = service.service_update_reference(boundary, runs)
        package = {service.SERVICE: b"candidate"}
        package_digest = managed_guard.reference(service.digests(package))
        unit = self.state / "service"
        unit.write_bytes(b"installed")
        managed_guard.durable_record(self.state / "boundary.json", boundary)
        guard = Mock(expected=boundary, worker=None, runtime=self.runtime, blocked=False)
        with (patch.dict(os.environ, SUDO_UID="1001"),
              patch.object(service, "owner_configuration", return_value={"owner": 1001}),
              patch.object(service.pwd, "getpwuid", return_value=Mock(pw_uid=1001)),
              patch.object(service, "runtime_for", return_value=self.runtime),
              patch.multiple(service, UNIT_PATH=unit, SUPPORTED_UNITS={b"installed"}),
              patch.object(service, "installed_files", return_value=[]),
              patch.object(service, "payload", return_value=package),
              patch.object(managed_guard, "inventory", return_value=boundary),
              patch.object(managed_guard, "Guard", return_value=guard),
              patch.object(service, "remove_setup") as prepare,
              patch.object(service, "update_service") as update):
            for role in observed:
                with self.subTest(role=role), patch.dict(observed[role]["State"], {"Pid": 8, "StartedAt": "second"}):
                    with self.assertRaisesRegex(protected_engine.EngineRefused, "changed after review"):
                        service.maintain(reference, update=package_digest)
                    prepare.assert_not_called()
                    update.assert_not_called()
            with patch.dict(observed["local"]["State"], {"activeWorkers": 15}):
                service.maintain(reference, update=package_digest)
            prepare.assert_called_once_with(self.runtime)
            update.assert_called_once_with(guard, package_digest, runs=runs)

    def test_disk_full_recovery_explains_how_to_retry(self):
        service = managed_service
        roots = {}
        for home in managed_backup.HOMES:
            roots[home] = self.state / home
            roots[home].mkdir()
        archive = managed_backup.create_archive(self.state, managed_backup.reserve_archive(self.state, "update"),
                                                roots, {"owner": self.runtime.owner, "installation": self.runtime.installation,
                                                        "runtime": "fixture"})
        record = {"operation": service.UPDATE_OPERATION, "phase": "saved", "archive": archive, "generations": [],
                  "before": {"volumes": {home: managed_backup.identity(path) for home, path in roots.items()}}}
        journal = self.state / "pending-policy.json"
        managed_guard.durable_record(journal, record)
        with (patch.object(managed_runtime, "verify_daemon", return_value=self.state),
              patch.object(service, "home_roots", return_value=roots),
              patch.object(service, "quiesce"), patch.object(service, "check_archive"),
              patch.object(service, "select_package"), patch.object(service, "restore_update",
                           side_effect=OSError(errno.ENOSPC, "fixture full disk"))):
            _, reference, _ = service.update_recovery_review(self.runtime, journal.name, record)
            with self.assertRaisesRegex(protected_engine.EngineRefused, "free space.*retry"):
                service.recover_update(reference)
        self.assertEqual(managed_guard.private_record(journal), record)

    def test_update_retry_replays_both_homes_and_cleanup_accepts_a_damaged_archive(self):
        service = managed_service
        roots = {}
        for home in managed_backup.HOMES:
            roots[home] = self.state / home / "live"
            roots[home].mkdir(parents=True)
            (roots[home] / "history").write_text(home)
            (roots[home] / "outside-link").symlink_to("/etc/passwd")
        archive = managed_backup.create_archive(self.state, managed_backup.reserve_archive(self.state, "update"), roots,
                                                {"owner": self.runtime.owner, "installation": self.runtime.installation,
                                                 "runtime": "fixture"})

        def inventory(*_):
            return {"files": {}, "volumes": {home: managed_backup.identity(path) for home, path in roots.items()}}

        leftover = managed_backup.snapshot(self.state, roots, {"installation": self.runtime.installation},
                                           temporary=True)
        unknown = leftover.parent / ("e" * 32)
        unknown.mkdir(mode=0o700)
        marker = unknown / "owner-data"
        marker.write_text("keep")
        before = inventory()
        record = {"operation": service.UPDATE_OPERATION, "phase": "saved", "archive": archive, "generations": [],
                  "before": before, "after": before, "folders": None, "package": None}
        journal = self.state / "pending-policy.json"
        managed_guard.durable_record(journal, record)
        guard = Mock(runtime=self.runtime)
        real_exchange = managed_backup.exchange_generation

        def interrupt(*args):
            real_exchange(*args)
            raise SystemExit("interrupted after one exchange")

        with (patch.object(managed_runtime, "verify_daemon", return_value=self.state),
              patch.object(service, "home_roots", return_value=roots), patch.object(service, "no_volume_writers"),
              patch.object(managed_guard, "inventory", side_effect=inventory), patch.object(service, "quiesce") as stop):
            _, reviewed, _ = service.update_recovery_review(self.runtime, journal.name, record)
            archive_path = managed_backup.archive_paths(self.state, archive)[0]
            original = archive_path.read_bytes()
            archive_path.write_bytes(b"bad" + original[3:])
            damaged = archive_path.read_bytes()
            for action in (lambda: service.update_recovery_review(self.runtime, journal.name, record),
                           lambda: service.recover_update(reviewed, "rollback")):
                with self.assertRaises(protected_engine.EngineRefused) as refused:
                    action()
                self.assertEqual(refused.exception.code, "update-drift")
                stop.assert_not_called()
                self.assertEqual(archive_path.read_bytes(), damaged)
                self.assertEqual(managed_guard.private_record(journal), record)
                self.assertEqual(inventory(), before)
            archive_path.write_bytes(original)
            _, reviewed, _ = service.update_recovery_review(self.runtime, journal.name, record)
            cloud, local = roots.values()
            with self.assertRaises(protected_engine.EngineRefused) as wrong_choice:
                service.recover_update(reviewed, "restart")
            self.assertEqual(wrong_choice.exception.code, "recovery-changed")
            stop.assert_not_called()
            (cloud / "history").unlink()
            with self.assertRaises(protected_engine.EngineRefused) as stale:
                service.recover_update(reviewed)
            self.assertEqual(stale.exception.code, "recovery-changed")
            stop.assert_not_called()

            with patch.object(managed_backup, "exchange_generation", interrupt), self.assertRaises(SystemExit):
                service.restore_update(guard, record, "before")
            incoming = local.parent / (".hcm-" + record["generations"][-1]["transaction"]) / "generation"
            incoming_times = incoming.stat()
            bad_copy = incoming / "unexpected"
            bad_copy.write_text("not in the archive")
            original_identities = inventory()
            with self.assertRaises(protected_engine.EngineRefused) as damaged_copy:
                service.restore_update(guard, record, "before")
            self.assertEqual(damaged_copy.exception.code, "update-drift")
            self.assertEqual(inventory(), original_identities)
            bad_copy.unlink()
            os.utime(incoming, ns=(incoming_times.st_atime_ns, incoming_times.st_mtime_ns))
            accidental = cloud / "new-data"
            accidental.write_text("keep")
            with self.assertRaises(protected_engine.EngineRefused) as changed:
                service.restore_update(guard, record, "before")
            self.assertEqual(changed.exception.code, "restore-files-changed")
            self.assertEqual(accidental.read_text(), "keep")
            accidental.unlink()
            (cloud / "history").unlink()
            local.chmod(0o700)
            service.restore_update(guard, record, "before")
            self.assertEqual(len(record["generations"]), 2)
            self.assertEqual({home: managed_backup.home_digest(path) for home, path in roots.items()}, archive["trees"])

            cleanup = self.state / service.CLEANUP
            record["phase"] = "verified"
            managed_guard.durable_record(cleanup, record)
            journal.unlink()
            _, held = next(service.used_update_homes(record, roots))
            _, cleanup_reference, _ = service.update_recovery_review(self.runtime, cleanup.name, record)
            (held / "new-data").write_text("keep")
            with self.assertRaises(protected_engine.EngineRefused) as stale_cleanup:
                service.recover_update(cleanup_reference)
            self.assertEqual(stale_cleanup.exception.code, "recovery-changed")
            with self.assertRaises(protected_engine.EngineRefused) as cleanup_changed:
                service.finish_update(self.runtime, record)
            self.assertEqual(cleanup_changed.exception.code, "restore-files-changed")
            self.assertTrue(cleanup.exists())
            self.assertTrue(leftover.is_dir())
            (held / "new-data").unlink()
            archive_path, _, _ = managed_backup.archive_paths(self.state, archive)
            with archive_path.open("r+b") as output:
                output.write(b"bad")
            with patch.object(managed_backup, "recovery_fingerprints", side_effect=AssertionError("identity-only cleanup")):
                _, damaged_reference, _ = service.update_recovery_review(self.runtime, cleanup.name, record)
                (cloud / "recent").write_text("live work")
                service.recover_update(damaged_reference)
            self.assertFalse(cleanup.exists())
            self.assertEqual((cloud / "recent").read_text(), "live work")
            self.assertFalse(archive_path.exists())
            self.assertFalse(leftover.exists())
            self.assertEqual(marker.read_text(), "keep")

    def test_update_recovery_after_interrupted_exchanges(self):
        service = managed_service
        exchange = managed_backup.exchange_generation
        for side in ("after", "before"):
            for completed in range(len(managed_backup.HOMES) + 1):
                with self.subTest(side=side, completed=completed), tempfile.TemporaryDirectory(dir=self.state) as folder:
                    state = Path(folder)
                    roots = {home: state / home / "live" for home in managed_backup.HOMES}
                    for home, root in roots.items():
                        root.mkdir(parents=True)
                        for name in ("gap", "edited", "preserved"):
                            (root / name).write_text(f"{home}/{name}")
                    archive = managed_backup.create_archive(
                        state, managed_backup.reserve_archive(state, "update"), roots,
                        {"owner": self.runtime.owner, "installation": self.runtime.installation, "runtime": "fixture"})

                    def inventory(*_):
                        return {"files": {}, "volumes": {home: managed_backup.identity(path) for home, path in roots.items()}}

                    before = inventory()
                    record = {"operation": service.UPDATE_OPERATION, "phase": "saved", "archive": archive,
                              "generations": [], "before": before, "after": before, "folders": None, "package": None}
                    journal = state / "pending-policy.json"
                    managed_guard.durable_record(journal, record)
                    guard = Mock(runtime=self.runtime)
                    exchanges = 0

                    def interrupt(*args):
                        nonlocal exchanges
                        if completed == 0:
                            raise SystemExit("before exchanging")
                        exchange(*args)
                        exchanges += 1
                        if exchanges == completed:
                            raise SystemExit("after exchanging")

                    with (patch.object(service, "STATE", state), patch.object(service, "RETAINED", state / "retained.json"),
                          patch.object(managed_runtime, "verify_daemon", return_value=state),
                          patch.object(service, "home_roots", return_value=roots), patch.object(service, "no_volume_writers"),
                          patch.object(managed_guard, "inventory", side_effect=inventory), patch.object(service, "quiesce") as stop,
                          patch.object(service, "select_package") as package, patch.object(service, "activate_update") as activate,
                          patch.object(service, "recovery_guard", return_value=guard)):
                        with patch.object(managed_backup, "exchange_generation", interrupt), self.assertRaises(SystemExit):
                            service.restore_update(guard, record, side)
                        record = managed_guard.private_record(journal)
                        _, reference, _ = service.update_recovery_review(self.runtime, journal.name, record)
                        for root in roots.values():
                            extra = root / "extra"
                            extra.write_text("outside the archive")
                            extra.unlink()
                        self.assertEqual(service.update_recovery_review(self.runtime, journal.name, record)[1], reference)
                        for root in roots.values():
                            (root / "edited").write_text("new content")
                            (root / "edited").unlink()
                            (root / "gap").unlink()
                        with self.assertRaises(protected_engine.EngineRefused) as stale:
                            service.recover_update(reference, "rollback")
                        self.assertEqual(stale.exception.code, "recovery-changed")
                        stop.assert_not_called()
                        package.assert_not_called()
                        activate.assert_not_called()
                        _, fresh, issues = service.update_recovery_review(self.runtime, journal.name, record)
                        self.assertEqual(issues, [])

                        def complete(_guard, recovery, _side):
                            recovery.update(phase="verified")
                            managed_guard.durable_record(state / service.CLEANUP, recovery)
                            journal.unlink()

                        activate.side_effect = complete
                        service.recover_update(fresh, "rollback")
                        self.assertEqual({home: managed_backup.home_digest(path) for home, path in roots.items()},
                                         archive["trees"])
                        self.assertFalse(journal.exists())
                        self.assertFalse((state / service.CLEANUP).exists())
                        self.assertFalse(any(state.glob("*/.hcm-*")))

    def test_failed_previous_service_start_can_retry_without_losing_home_data(self):
        service = managed_service
        roots = {home: self.state / home / "live" for home in managed_backup.HOMES}
        for home, path in roots.items():
            path.mkdir(parents=True)
            (path / "history").write_text(home)
            (path / "note").write_text("original content")
        archive = managed_backup.create_archive(
            self.state, managed_backup.reserve_archive(self.state, "update"), roots,
            {"owner": self.runtime.owner, "installation": self.runtime.installation, "runtime": "fixture"})

        def inventory(*_):
            return {"files": {}, "volumes": {home: managed_backup.identity(path) for home, path in roots.items()}}

        before = inventory()
        journal = self.state / "pending-policy.json"
        record = {"operation": service.UPDATE_OPERATION, "phase": "saved", "archive": archive, "generations": [],
                  "before": before, "after": before, "package": None, "folders": None}
        managed_guard.durable_record(journal, record)
        guard = Mock(runtime=self.runtime)
        self.runtime.stores.side_effect = lambda: nullcontext({})

        with (patch.object(managed_runtime, "verify_daemon", return_value=self.state),
              patch.object(service, "home_roots", return_value=roots), patch.object(service, "no_volume_writers"),
              patch.object(managed_guard, "inventory", side_effect=inventory), patch.object(service, "quiesce") as stop,
              patch.object(service, "select_package") as package,
              patch.object(service.subprocess, "run") as systemd,
              patch.object(service, "recovery_guard", return_value=guard),
              patch.object(service, "start_after_review") as start):
            def review(record):
                return service.update_recovery_review(self.runtime, journal.name, record)

            cloud = roots["cloud-home"]
            local = roots["local-home"]
            (cloud / "new").write_text("leave this alone")
            (local / "note").write_text("keep this edit")
            _, reference, issues = review(record)
            self.assertEqual({issue["area"]: issue["file"] for issue in issues}, {"cloud-home": "new", "local-home": "note"})
            with self.assertRaises(protected_engine.EngineRefused) as changed:
                service.recover_update(reference, "rollback")
            self.assertEqual(changed.exception.code, "restore-files-changed")
            stop.assert_not_called()
            package.assert_not_called()
            self.assertEqual((cloud / "new").read_text(), "leave this alone")
            self.assertEqual((local / "note").read_text(), "keep this edit")
            (cloud / "new").unlink()
            (local / "note").unlink()

            start.side_effect = subprocess.CalledProcessError(1, "start")
            _, reference, _ = review(record)
            with self.assertRaises(protected_engine.EngineRefused) as failed:
                service.recover_update(reference, "rollback")
            self.assertEqual(failed.exception.code, "update-interrupted")
            self.assertIn(call([service.SYSTEMD, "stop", service.SERVICE], check=False, timeout=190), systemd.call_args_list)
            pending = managed_guard.private_record(journal)
            self.assertEqual((pending["phase"], pending["side"]), ("activating", "before"))
            self.assertFalse((self.state / service.ACTIVATION).exists())
            self.assertFalse((self.state / service.CLEANUP).exists())

            switched = inventory()
            for path in roots.values():
                (path / "history").unlink()
                (path / "note").write_text("discarded edit")
                (path / "note").unlink()
                path.chmod(0o700)
            _, retry, issues = review(pending)
            self.assertEqual(issues, [])
            start.side_effect = None
            service.recover_update(retry, "rollback")
            self.assertTrue(all(inventory()["volumes"][home] != switched["volumes"][home] for home in roots))
            self.assertEqual({home: managed_backup.home_digest(path) for home, path in roots.items()}, archive["trees"])
            self.assertEqual(start.call_count, 2)
            self.assertFalse(journal.exists())
            self.assertFalse((self.state / service.CLEANUP).exists())
            self.assertFalse(any(self.state.glob("*/.hcm-*")))

    def test_uninstall_and_next_update_finish_recorded_cleanup_before_stopping(self):
        service = managed_service
        for operation in ("uninstall", "update"):
            with self.subTest(operation=operation), tempfile.TemporaryDirectory(dir=self.state) as folder:
                state = Path(folder)
                roots = {home: state / home / "live" for home in managed_backup.HOMES}
                for home, path in roots.items():
                    path.mkdir(parents=True)
                    (path / "history").write_text(home)
                unit = state / "unit"
                unit.write_bytes(b"installed unit")

                def inventory():
                    return {"files": managed_guard.fingerprint([unit]),
                            "volumes": {home: managed_backup.identity(path) for home, path in roots.items()}}

                before = inventory()
                archive = managed_backup.create_archive(
                    state, managed_backup.reserve_archive(state, "update"), roots,
                    {"owner": self.runtime.owner, "installation": self.runtime.installation, "runtime": "fixture"})
                transaction = "b" * 32
                pairs = {}
                for home, path in roots.items():
                    held = path.parent / (".hcm-" + transaction) / "generation"
                    held.parent.mkdir(mode=0o700)
                    path.rename(held)
                    shutil.copytree(held, path)
                    pairs[home] = {"before": managed_backup.identity(held), "after": managed_backup.identity(path)}
                cloud = roots["cloud-home"]
                local = roots["local-home"]
                managed_backup.remove_generation(cloud, transaction, [pairs["cloud-home"]["before"]])
                after = {**inventory(), "roles": {}}
                record = {"operation": service.UPDATE_OPERATION, "phase": "verified", "archive": archive,
                          "before": before, "after": after, "package": None,
                          "generations": [{"transaction": transaction, "state": "switched", "volumes": pairs}]}
                cleanup = state / service.CLEANUP
                managed_guard.durable_record(cleanup, record)
                candidate = {service.SERVICE: b"new unit"}
                guard = Mock(expected=after, worker=None, runtime=self.runtime)
                self.runtime.holders.return_value = {}

                with (patch.multiple(service, STATE=state, RETAINED=state / "retained.json", UNIT_PATH=unit,
                                     SUPPORTED_UNITS={b"installed unit"}, CODE=Path(service.__file__).resolve().parents[1]),
                      patch.object(service, "home_roots", return_value=roots), patch.object(service, "guidance"),
                      patch.object(service, "check_keep_directories"), patch.object(service, "payload", return_value=candidate),
                      patch.object(service, "removal_review", return_value=({"reference": "fixture-review"}, {"archived": {}})),
                      patch.object(managed_runtime, "verify_daemon", return_value=state),
                      patch.object(managed_guard, "Guard", return_value=guard),
                      patch.object(managed_guard, "inventory", return_value=after), patch.object(service, "quiesce") as stop):
                    def begin():
                        if operation == "uninstall":
                            return service.uninstall("fixture-review", "keep")
                        return service.update_service(guard, managed_guard.reference(service.digests(candidate)))

                    unexpected = local.parent / (".hcm-" + transaction) / "generation" / "new"
                    unexpected.write_text("preserve this")
                    with self.assertRaises(protected_engine.EngineRefused) as changed:
                        begin()
                    self.assertEqual(changed.exception.code, "restore-files-changed")
                    stop.assert_not_called()
                    self.assertEqual(unexpected.read_text(), "preserve this")
                    self.assertTrue(cleanup.exists())
                    unexpected.unlink()

                    archive_path = managed_backup.archive_paths(state, archive)[0]
                    archive_path.write_bytes(b"damaged")
                    stop.side_effect = SystemExit("next operation has reached its first stop")
                    with self.assertRaises(SystemExit):
                        begin()
                    stop.assert_called_once_with(guard)
                    self.assertFalse(cleanup.exists())
                    self.assertFalse(archive_path.exists())
                    self.assertFalse(any(state.glob("*/.hcm-*")))
                    self.assertEqual({home: (path / "history").read_text() for home, path in roots.items()},
                                     {home: home for home in roots})

    def test_inspect_storage_includes_older_generations_and_rechecks_identities(self):
        from hcm.store_files import directory_identity, DIRECTORY
        from hcm.publication import descriptor

        inventory = {}
        volumes = {}
        for key in managed_runtime.VOLUMES:
            root = self.state / key / "_data"
            root.mkdir(parents=True)
            (root / "private-marker").write_bytes(b"123")
            if key in managed_runtime.ORIGINAL_VOLUMES:
                (root / ".staging").mkdir(mode=0o700)
                (root / "files").mkdir()
            with descriptor(root, DIRECTORY) as fd:
                volumes[key] = directory_identity(fd)
            inventory[key] = {"data": volumes[key]}
        previous = self.state / "safe" / (".hcm-" + "a" * 32) / "generation"
        previous.mkdir(parents=True)
        (previous / "private-history").write_bytes(b"12345")
        boundary = {"owner": self.runtime.owner, "installation": self.runtime.installation, "volumes": volumes}
        managed_guard.durable_record(self.state / "boundary.json", boundary)
        self.runtime.volume.side_effect = lambda root, key: root / key / "_data"
        self.runtime.stores.side_effect = lambda **kw: managed_runtime.ManagedDocker.stores(self.runtime, **kw)
        self.runtime.volume_inventory.return_value = inventory
        with (patch.object(managed_runtime, "verify_daemon", return_value=self.state),
              patch.object(managed_guard, "inventory", return_value=boundary),
              patch.object(managed_runtime, "run_engine", side_effect=AssertionError("unexpected mutation"))):
            report = managed_service.inspect_storage()
            self.assertEqual(report["logicalBytes"], 20)
            self.assertEqual(report["categories"]["olderGenerations"], 5)
            self.assertNotIn("private-marker", json.dumps(report))
            self.assertFalse(report["lowerBound"])
            self.runtime.volume_inventory.side_effect = [inventory, {}]
            with self.assertRaises(PermissionError):
                managed_service.inspect_storage()
            (self.state / "pending-folder.json").touch()
            with self.assertRaises(PermissionError):
                managed_service.inspect_storage()

    def test_retained_storage_reports_unchecked_portable_without_allowing_deletion(self):
        service = managed_service
        runtime = self.runtime
        volumes = {key: key for key in managed_runtime.VOLUMES}
        boundary = {"owner": runtime.owner, "installation": runtime.installation, "volumes": volumes}
        stores = {key: {"data": key} for key in volumes}
        retained = {"mode": "keep", "phase": "kept", "boundary": boundary, "stores": stores}
        runtime.volume_inventory.return_value = stores
        runtime.volume.side_effect = lambda root, key: root / key / "_data"
        runtime.holders.return_value = {}
        runtime.stores.return_value = nullcontext({key: Mock(staging=self.state / key / "staging")
                                                 for key in managed_runtime.ORIGINAL_VOLUMES})
        for key in volumes:
            (self.state / key / "_data").mkdir(parents=True)
            (self.state / key / "staging").mkdir()
        self.enterContext(patch.object(service, "UNIT_PATH", self.state / "unit"))
        self.enterContext(patch.object(service, "quiet_volumes"))
        self.enterContext(patch.object(service, "verify_kept"))
        self.enterContext(patch.object(service, "retention_record", return_value=retained))
        self.enterContext(patch.object(managed_runtime, "verify_daemon", return_value=self.state))
        managed_guard.durable_record(service.RETAINED, retained)
        backups = self.state / "backups"
        backups.mkdir(mode=0o700)

        @contextmanager
        def read_portable(_, identifier, __, *, classify):
            classify(["notes.txt"])
            yield None, {"created": 1, "size": 4, "digest": "a" * 64}, {}, {}

        with patch.object(managed_backup, "checked_portable", side_effect=read_portable):
            for fault, expected in ((managed_runtime.ImageMissing("absent"), "missing"),
                                    (managed_runtime.RuntimeRefused("unavailable"), "unverified")):
                with self.subTest(expected=expected):
                    runtime.verify_runtime_image.side_effect = fault
                    report = service.inspect_storage()
                    self.assertEqual(report["agentImages"][0]["status"], expected)
                    self.assertIn("delete-retained", report["actions"])
                    self.assertRegex(report["deletionReferences"]["delete-retained"], r"^[a-f0-9]{64}$")
                    archive = backups / ("portable-20261229T000000Z-" + "a" * 32 + ".zip")
                    archive.write_bytes(b"test")
                    report = service.inspect_storage()
                    self.assertEqual(report["agentImages"][0]["status"], expected)
                    self.assertEqual(report["backups"][0]["verification"], "unchecked")
                    self.assertNotIn("delete-retained", report["actions"])
                    with self.assertRaisesRegex(managed_backup.BackupRejected, "incomplete"):
                        service.deletion_plan(runtime, self.state, "delete-retained", None)
                    archive.unlink()

    def test_missing_configuration_cannot_hide_survivors_or_scan_failure(self):
        with (patch.object(managed_service, "owner_configuration", side_effect=FileNotFoundError),
              patch.object(managed_service, "CODE", self.state / "code"),
              patch.object(managed_service, "UNIT_PATH", self.state / "unit"),
              patch.dict(os.environ, SUDO_UID="1000"),
              patch.object(managed_runtime, "verify_daemon", return_value=self.state),
              patch.object(managed_runtime, "run_engine", return_value=b"") as engine):
            self.assertEqual(managed_service.recovery_records()["detailState"], "absent")
            engine.return_value = (managed_runtime.VOLUMES["safe"] + "\n").encode()
            with self.assertRaises(protected_engine.EngineRefused) as conflict:
                managed_service.recovery_records()
            self.assertEqual(conflict.exception.code, "setup-conflict")
            engine.side_effect = managed_runtime.RuntimeRefused("unavailable")
            with self.assertRaises(protected_engine.EngineRefused) as unavailable:
                managed_service.recovery_records()
            self.assertEqual(unavailable.exception.code, "setup-unavailable")
            (self.state / "backups").mkdir()
            engine.reset_mock()
            with self.assertRaises(protected_engine.EngineRefused) as missing:
                managed_service.recovery_records()
            self.assertEqual(missing.exception.code, "setup-missing")
            with self.assertRaises(protected_engine.EngineRefused) as changed:
                managed_service.verify_absence(1000, self.state)
            self.assertEqual(changed.exception.code, "recovery-changed")
            engine.assert_not_called()
            self.assertEqual(os.listdir(self.state), ["backups"])

    def test_unknown_removal_never_uses_legacy_or_empty_projection(self):
        for record in ({"schema": 3, "removed": True}, {"schema": 2, "mode": "unknown", "removed": True},
                       {"schema": 2, "mode": "backup", "phase": "prepare", "removed": True}):
            managed_guard.durable_record(managed_service.RETAINED, record)
            with self.assertRaises(protected_engine.EngineRefused):
                managed_service.recovery_records()
        (self.state / managed_service.DATA_JOURNAL).touch()
        self.assertEqual(managed_service.recovery_records()["state"], "maintenance")
        (self.state / "incident.json").touch()
        self.assertEqual(managed_service.recovery_records()["state"], "incident")

    def test_preparation_blocks_other_clients_and_legacy_recovery_even_after_restart(self):
        journal = self.state / managed_service.DATA_JOURNAL
        change = {"transaction": "b" * 32, "operation": "portable-restore", "phase": "prepare"}
        invoked = Mock()
        with managed_service.state_lock():
            managed_guard.durable_record(journal, change)
            with self.assertRaises(protected_engine.EngineRefused), managed_service.state_lock():
                self.fail("A competing installer entered preparation")
        for _ in range(2):
            with self.assertRaises(PermissionError), managed_service.file_access():
                self.fail("File broker entered preparation")
            for start in (True, False):
                with self.assertRaises(PermissionError):
                    managed_service.session_action(invoked)(start=start)
            with patch.object(managed_service, "CODE", Path(managed_service.__file__).resolve().parents[1]):
                with self.assertRaisesRegex(PermissionError, "Interrupted maintenance"):
                    managed_service.serve()
            with self.assertRaisesRegex(PermissionError, "matching HCM package"):
                managed_service.interrupted_change()
            self.assertEqual(managed_guard.private_record(journal), change)
        invoked.assert_not_called()
        for operation in ("restore", "migrate-storage", "migrate-image"):
            original = {**change, "operation": operation}
            managed_guard.durable_record(journal, original)
            with self.assertRaisesRegex(PermissionError, "matching HCM package"):
                managed_service.interrupted_change()
            self.assertEqual(managed_guard.private_record(journal), original)

    def test_verified_activation_is_only_eligible_for_cleanup(self):
        record = {"operation": managed_service.UPDATE_OPERATION, "phase": "verified", "side": "after", "archive": {}}
        activation = self.state / managed_service.ACTIVATION
        cleanup = self.state / managed_service.CLEANUP
        managed_guard.durable_record(activation, record)
        with (patch.object(managed_backup, "archive_inventory", return_value={}),
              patch.object(managed_service, "finish_update") as finish,
              patch.object(managed_service, "quiesce") as quiesce):
            found = managed_service.recovery_records()
            self.assertEqual(found["state"], "cleanup")
            managed_service.recover_update(found["reference"])
        quiesce.assert_not_called()
        finish.assert_called_once_with(self.runtime, record)
        self.assertFalse(activation.exists())
        self.assertEqual(managed_guard.private_record(cleanup), record)


class HomeArchiveTest(unittest.TestCase):
    """Exercise real files. Docker and installed coverage lives in installed_lifecycle.py."""

    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.state = Path(workspace.name)
        self.roots = {}
        for home in managed_backup.HOMES:
            root = self.state / home
            (root / "profiles/writer").mkdir(parents=True)
            root.chmod(0o700)
            (root / ".env").write_text("SYNTHETIC=" + home)
            (root / ".env").chmod(0o600)
            os.link(root / ".env", root / "same")
            (root / "link").symlink_to("/outside")
            with open(os.path.join(os.fsencode(root), b"odd\xffname"), "wb") as stream:
                stream.write(b"\0" * 5000)
            os.utime(root / ".env", ns=(1, 1_577_934_245_123_456_789))
            self.roots[home] = root
        self.binding = {"owner": 1000, "installation": "ab" * 16, "runtime": "image"}

    def archive(self):
        return managed_backup.create_archive(self.state, managed_backup.reserve_archive(self.state, "uninstall"),
                                             self.roots, self.binding)

    def destinations(self):
        result = {}
        for home in managed_backup.HOMES:
            result[home] = self.state / ("new-" + home)
            result[home].mkdir(mode=0o700)
        return result

    def test_interrupted_deletion_only_resumes_after_exact_fresh_confirmation(self):
        first, second = self.archive(), self.archive()
        runtime = Mock(owner=self.binding["owner"], installation=self.binding["installation"],
                       identity=None, image_reference=self.binding["runtime"])
        config = self.state / "owner.json"
        managed_guard.durable_record(config, self.binding)
        boundary = {**self.binding, "files": managed_guard.fingerprint([config])}
        managed_guard.durable_record(self.state / "boundary.json", boundary)
        for name, value in dict(STATE=self.state, RETAINED=self.state / "retained.json",
                                CONFIG=config).items():
            self.enterContext(patch.object(managed_service, name, value))
        self.enterContext(patch.object(managed_service, "owner_runtime", return_value=(self.binding, runtime)))
        self.enterContext(patch.object(managed_runtime, "verify_daemon", return_value=self.state))
        self.enterContext(patch.object(managed_guard, "inventory", return_value=boundary))
        review = self.enterContext(patch("builtins.input", side_effect=AssertionError("terminal review")))
        operation = ("delete-backup", first["id"])
        journal = self.state / managed_service.DATA_JOURNAL
        with self.assertRaises(PermissionError):
            managed_service.delete_managed(*operation)
        self.assertFalse(journal.exists())
        def references():
            items = managed_backup.inspect_backups(self.state, managed_backup.StorageUsage(), boundary, {"image"},
                                                    managed_runtime.VOLUMES, managed_service.SUPPORTED_UNITS)
            return managed_service.storage_deletion_reviews(runtime, self.state, "installed", items)

        approved = references()["delete-backup"][first["id"]]
        third = self.archive()
        with self.assertRaisesRegex(protected_engine.EngineRefused, "changed after review"):
            managed_service.delete_managed(*operation, approved)
        self.assertFalse(journal.exists())
        self.assertTrue(managed_backup.archive_paths(self.state, first)[0].exists())
        approved = references()["delete-backup"][first["id"]]
        remove = managed_backup.retire_object
        def fail(*args, **kwargs):
            remove(*args, **kwargs)
            raise OSError("lost acknowledgement")
        with patch.object(managed_backup, "retire_object", side_effect=fail), self.assertRaises(OSError):
            managed_service.delete_managed(*operation, approved)
        self.assertTrue(managed_guard.private_record(journal)["intent"])
        pending = managed_guard.private_record(journal)
        reference, remaining = managed_service.deletion_review(runtime, self.state, pending,
                                                                managed_service.deletion_resume(pending))
        self.assertIsNone(remaining)
        with patch.object(managed_service, "owner_configuration", return_value=self.binding):
            recovery = managed_service.recovery_records()
        self.assertEqual(recovery["reference"], reference)
        self.assertEqual(recovery["deletionBackup"], {"kind": "uninstall", "created": first["created"]})
        self.assertIsNone(recovery["deletionRemaining"])
        with self.assertRaises(protected_engine.EngineRefused):
            managed_service.delete_managed("delete-backups", None, reference)
        with self.assertRaisesRegex(PermissionError, "Review recovery"):
            managed_service.delete_managed(*operation)
        with self.assertRaisesRegex(protected_engine.EngineRefused, "changed after review"):
            managed_service.delete_managed(*operation, approved)
        managed_service.delete_managed(*operation, reference)
        with self.assertRaisesRegex(protected_engine.EngineRefused, "changed after review"):
            managed_service.delete_managed(*operation, reference)
        review.assert_not_called()
        self.assertFalse(journal.exists())
        self.assertEqual(len(list((self.state / "backups").iterdir())), 4)
        for saved in (second, third):
            self.assertTrue(managed_backup.archive_paths(self.state, saved)[0].exists())
        managed_service.delete_managed("delete-backups", None, references()["delete-backups"])
        self.assertFalse(list((self.state / "backups").iterdir()))

    def test_review_binds_remaining_directory_before_any_deletion_write(self):
        config = self.state / "owner.json"
        managed_guard.durable_record(config, self.binding)
        runtime = Mock(owner=self.binding["owner"], installation=self.binding["installation"])
        with (patch.multiple(managed_service, STATE=self.state, CONFIG=config),
              patch.object(managed_service, "owner_runtime", return_value=(self.binding, runtime)),
              patch.object(managed_service, "owner_configuration", return_value=self.binding),
              patch.object(managed_service, "archive_runtimes", return_value=set()),
              patch.object(managed_backup, "archive_inventory", return_value={}),
              patch.object(managed_runtime, "verify_daemon", return_value=self.state),
              patch.object(managed_service, "root_directory"), patch.object(managed_service, "check_keep_directories"),
              patch.object(managed_service, "RETAINED", self.state / "retained.json")):
            journal = self.state / managed_service.DATA_JOURNAL
            for scope in ("delete-retained", "delete-all"):
                for area in ("data", "temporary"):
                    with self.subTest(scope=scope, area=area):
                        parent = self.state if area == "data" else self.state / "maintenance-copies"
                        name = "restore-" + "ab" * 16 if area == "data" else "cd" * 16
                        target = parent / name
                        target.mkdir(mode=0o700, parents=True)
                        remaining = target / "remaining.txt"
                        remaining.write_bytes(b"same size")
                        deleted = target / "already-deleted.txt"
                        deleted.write_bytes(b"already deleted")
                        plan = {"operation": "deletion", "scope": scope, "selection": None,
                                "boundary": {**self.binding, "files": managed_guard.fingerprint([config])},
                                "retained": {"policies": {}}, "targets": [], "inventory": {}, "volumes": {},
                                "data": {}, "temporary": {}, "private": {}, "done": [], "intent": area + "/" + name}
                        plan[area][name] = managed_backup.deletion_identity(target)
                        stored = managed_service.deletion_checkpoint(plan)
                        deleted.unlink()
                        before = journal.read_bytes(), stored.read_bytes()
                        review = managed_service.recovery_records()
                        self.assertEqual(review["deletionIntent"], plan["intent"])
                        self.assertEqual(review["deletionRemaining"], len(b"same size"))
                        remaining.write_bytes(b"new bytes")
                        with self.assertRaisesRegex(protected_engine.EngineRefused, "changed after review"):
                            managed_service.delete_managed(scope, None, review["reference"])
                        self.assertEqual((journal.read_bytes(), stored.read_bytes()), before)
                        self.assertEqual(remaining.read_bytes(), b"new bytes")
                        review = managed_service.recovery_records()
                        remaining.unlink()
                        target.rmdir()
                        with self.assertRaisesRegex(protected_engine.EngineRefused, "changed after review"):
                            managed_service.delete_managed(scope, None, review["reference"])
                        self.assertEqual((journal.read_bytes(), stored.read_bytes()), before)
                        review = managed_service.recovery_records()
                        self.assertIsNone(review["deletionRemaining"])
                        with patch.object(managed_service, "inspect_records", return_value={
                                "state": "backups-only", "choice": None, "reference": "fresh"}):
                            managed_service.delete_managed(scope, None, review["reference"])
                        self.assertFalse(journal.exists())
                        self.assertFalse(stored.exists())

    def test_permanent_review_binds_side_record_and_preserves_survivors(self):
        first, second = self.archive(), self.archive()
        def scan():
            return managed_backup.permanent_inventory(self.state, self.binding, {"image"}, (), ())
        inventory = scan()
        self.assertEqual(set(inventory), {first["id"], second["id"]})
        for name, reviewed in inventory[first["id"]]["objects"].items():
            path = self.state / "backups" / name
            managed_backup.retire_object(path, reviewed)
            managed_backup.retire_object(path, reviewed, interrupted=True)
        self.assertEqual(scan(), {second["id"]: inventory[second["id"]]})
        path, _, _ = managed_backup.archive_paths(self.state, second)
        original = path.read_bytes()
        path.unlink()
        path.write_bytes(original)
        with self.assertRaises(managed_backup.BackupRejected):
            managed_backup.retire_object(path, inventory[second["id"]]["objects"][path.name])
        with self.assertRaises(managed_backup.BackupRejected):
            scan()
        self.assertEqual(path.read_bytes(), original)

    def test_storage_inspection_refuses_same_size_corruption(self):
        record = self.archive()
        path, _, _ = managed_backup.archive_paths(self.state, record)

        def scan():
            return managed_backup.inspect_backups(self.state, managed_backup.StorageUsage(),
                                                  self.binding, {"image"}, (), ())

        self.assertTrue(scan()[0]["compatible"])
        with path.open("r+b") as stream:
            stream.write(b"XX")
        self.assertEqual(scan(), [])
        self.assertTrue(path.exists())

    def test_pair_round_trips_exactly_without_replacing_anything(self):
        record = self.archive()
        path, record_path, partial = managed_backup.archive_paths(self.state, record)
        self.assertEqual((path.stat().st_mode & 0o777, record_path.stat().st_mode & 0o777), (0o600, 0o600))
        self.assertFalse(partial.exists())
        targets = self.destinations()
        managed_backup.restore_homes(self.state, record, targets)
        for home, root in self.roots.items():
            self.assertEqual(managed_backup.describe_tree(root), managed_backup.describe_tree(targets[home]))
            self.assertEqual((targets[home] / ".env").stat().st_ino, (targets[home] / "same").stat().st_ino)
            self.assertEqual(os.readlink(targets[home] / "link"), "/outside")
        with self.assertRaises(managed_backup.BackupRejected) as refused:
            managed_backup.restore_homes(self.state, record, targets)
        self.assertEqual(refused.exception.code, "archive-destination")

    def test_one_occupied_home_prevents_writing_the_other(self):
        record, targets = self.archive(), self.destinations()
        (targets["local-home"] / "theirs").write_text("keep")
        with self.assertRaises(managed_backup.BackupRejected):
            managed_backup.restore_homes(self.state, record, targets)
        self.assertEqual(os.listdir(targets["cloud-home"]), [])
        self.assertEqual((targets["local-home"] / "theirs").read_text(), "keep")

    def test_collision_and_failure_preserve_existing_files_and_sources(self):
        target = managed_backup.reserve_archive(self.state, "uninstall")
        path, record_path, partial = managed_backup.archive_paths(self.state, target)
        path.write_text("existing")
        with self.assertRaises(FileExistsError):
            managed_backup.create_archive(self.state, target, self.roots, self.binding)
        self.assertEqual(path.read_text(), "existing")
        self.assertFalse(partial.exists() or record_path.exists())
        with patch.object(managed_backup, "check_members", side_effect=managed_backup.rejected("verification")):
            with self.assertRaises(managed_backup.BackupRejected):
                self.archive()
        with patch.object(managed_backup.shutil, "disk_usage", return_value=shutil._ntuple_diskusage(1, 1, 0)):
            with self.assertRaises(OSError):
                self.archive()
        self.assertEqual(os.listdir(self.state / "backups"), [path.name])

    def rewrite(self, record, change):
        """Forge an archive whose digest matches, to test the parser on its own."""
        path, record_path, _ = managed_backup.archive_paths(self.state, record)
        with zipfile.ZipFile(path) as source:
            members = [(item.filename, source.read(item)) for item in source.infolist()]
        manifest = json.loads(members[0][1])
        members = change(manifest, members) or [("manifest.json", json.dumps(manifest)), *members[1:]]
        with zipfile.ZipFile(path, "w") as output:
            for name, data in members:
                output.writestr(name, data)
        forged = {**record, "size": path.stat().st_size, "digest": hashlib.sha256(path.read_bytes()).hexdigest(),
                  "trees": {home: managed_backup.entries_digest(entries) for home, entries in manifest["homes"].items()}}
        managed_backup.durable_record(record_path, forged)
        return forged

    def test_unsafe_layouts_are_refused_before_any_write(self):
        def renamed(path):
            def change(manifest, members):
                entry = next(item for item in manifest["homes"]["cloud-home"] if item["path"] == ".env")
                entry["path"] = path
            return change

        def oversized(manifest, members):
            next(item for item in manifest["homes"]["cloud-home"] if item["type"] == "file")["size"] += 1

        def linked(manifest, members):
            # A link must never act as the parent of a later entry.
            entries = manifest["homes"]["cloud-home"]
            entries.append({**next(item for item in entries if item["path"] == ".env"), "path": "link/escape"})

        import warnings
        cases = {"escape": renamed("../escape"), "absolute": renamed("/etc/escape"), "nested": renamed("profiles/../../x"),
                 "size": oversized, "link": linked, "extra": lambda manifest, members: [*members, ("extra", b"")],
                 "duplicate": lambda manifest, members: [*members, members[1]], "missing": lambda manifest, members: members[:-1]}
        for name, change in cases.items():
            with self.subTest(name), warnings.catch_warnings():
                warnings.simplefilter("ignore")
                record = self.rewrite(self.archive(), change)
                targets = self.destinations()
                with self.assertRaises(managed_backup.BackupRejected):
                    managed_backup.restore_homes(self.state, record, targets)
                for target in targets.values():
                    self.assertEqual(os.listdir(target), [])
                    target.rmdir()

    def test_temporary_cleanup_keeps_a_different_file_at_the_same_path(self):
        record = self.archive()
        path, record_path, _ = managed_backup.archive_paths(self.state, record)
        path.rename(self.state / "moved")
        path.write_text("foreign")
        with self.assertRaises(PermissionError):
            managed_backup.remove_archive(self.state, record)
        self.assertEqual(path.read_text(), "foreign")
        path.unlink()
        (self.state / "moved").rename(path)
        managed_backup.remove_archive(self.state, record)
        self.assertFalse(path.exists() or record_path.exists())
        managed_backup.remove_archive(self.state, record)

    def test_retiring_a_generation_never_follows_links_or_touches_the_live_home(self):
        transaction, live = "a" * 32, self.state / "volume/_data"
        live.mkdir(parents=True)
        wrapper = live.parent / (".hcm-" + transaction)
        wrapper.mkdir(mode=0o700)
        shutil.copytree(self.roots["cloud-home"], wrapper / "generation", symlinks=True)
        outside = self.state / "outside"
        outside.mkdir()
        (outside / "keep").write_text("keep")
        (wrapper / "generation/profiles/escape").symlink_to(outside)
        held = managed_backup.identity(wrapper / "generation")
        with self.assertRaises(PermissionError):
            managed_backup.remove_generation(live, transaction, [managed_backup.identity(live)])
        self.assertTrue((wrapper / "generation/.env").exists())
        managed_backup.remove_generation(live, transaction, [held])
        self.assertFalse(wrapper.exists())
        self.assertEqual((outside / "keep").read_text(), "keep")
        self.assertTrue(live.is_dir())

    def test_inventory_labels_incompatible_and_unverified_entries(self):
        good = self.archive()
        self.binding = {**self.binding, "installation": "cd" * 16}
        self.archive()
        (self.state / "backups/unknown.zip").write_text("x")
        found = managed_backup.archive_inventory(self.state, "ab" * 16, 1000, {"image"})
        self.assertEqual([row["id"] for row in found["archives"] if row["compatible"]], [good["id"]])
        self.assertEqual((len(found["archives"]), found["unverified"]), (2, 1))


class PortablePolicyTest(unittest.TestCase):
    def test_profile_relative_classification_in_both_roles_and_folder_zips(self):
        policy = managed_backup.portable_policy
        paths = ["auth.json", "config.yaml.2026-01-01", "2026-02-01-config.yaml", ".netrc",
                 "auth.json.corrupt", "cert.pem", "home/notes.txt", "config.yaml", "cron/jobs.json",
                 "plugins/foo/plugin.yaml", "runtime/provider-plugins/foo", ".cargo/credentials.toml",
                 ".config/rclone/rclone.conf", "tools/token.json", "ordinary.txt"]
        expected = ["exclude"] * 7 + ["settings", "pause"] + ["hold"] * 2 + ["warn"] * 4
        with patch.object(managed_runtime, "private_path_batch",
                          side_effect=lambda names: [name == "home/notes.txt" for name in names]) as probe:
            for source in managed_backup.HOMES:
                for prefix in ("", "profiles/sales/"):
                    actual = policy(source, [prefix + path for path in paths], {"sales"}, classify=probe)
                    self.assertEqual(list(actual.values()), expected)
                    probe.assert_called_with(paths)
            for store in ("library", "safe"):
                for inner in (False, True):
                    names = ["profiles/sales/" + path for path in paths]
                    actual = policy(store, names, folder_archive=inner, classify=probe)
                    probe.assert_called_with(names)
                    self.assertEqual(list(actual.values()), ["exclude"] * 6 + ["warn"] * 9)

    def test_aliases_unknown_profile_private_parent_and_batch_bounds(self):
        policy = managed_backup.portable_policy
        with patch.object(managed_runtime, "private_path_batch",
                          side_effect=lambda names: [name == "vault" for name in names]) as probe:
            for paths in (["../secret"], ["profiles/unverified/file"], ["A", "a"], ["e\u0301", "é"],
                          ["dir//file"], ["x\\y"], ["/abs"], ["a\0b"]):
                with self.assertRaises(managed_backup.BackupRejected):
                    policy("local-home", paths, classify=probe)
            probe.assert_not_called()
            names = ["vault/child", "vault"] + [f"doc-{i}" for i in range(600)]
            result = policy("safe", names, classify=probe)
            self.assertEqual(result["vault/child"], "exclude")
            self.assertEqual(probe.call_count, 2)
            self.assertTrue(all(len(c.args[0]) <= 512 for c in probe.call_args_list))


    def test_four_sources_exclude_private_digests_and_refuse_aliases_in_either_order(self):
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as directory, patch.object(
                managed_runtime, "private_path_batch", side_effect=lambda paths: [False] * len(paths)) as probe:
            for source in (*managed_backup.HOMES, "safe", "library"):
                root = Path(directory) / source
                root.mkdir()
                secret = root / "auth.json"
                secret.write_bytes(b"private marker")
                (root / "notes.txt").write_text("ordinary")
                (root / "reference").symlink_to("notes.txt")
                entries, private = managed_backup.portable_tree(source, root, classify=probe)
                self.assertNotIn(hashlib.sha256(secret.read_bytes()).hexdigest(), json.dumps(entries))
                self.assertEqual(private["auth.json"], "exclude")
                self.assertEqual(private["reference"], "warn")
                for alias in (root / "a", root / "z", Path(directory) / "outside"):
                    alias.hardlink_to(secret)
                    with self.assertRaises(managed_backup.BackupRejected):
                        managed_backup.portable_tree(source, root, classify=probe)
                    alias.unlink()
                (root / "alias").symlink_to("auth.json")
                with self.assertRaises(managed_backup.BackupRejected):
                    managed_backup.portable_tree(source, root, classify=probe)


class KeepDataTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        self.code = self.root / "code"
        (self.code / "hcm").mkdir(parents=True)
        self.package = self.code / "hcm" / "managed_service.py"
        self.unit = self.root / "unit"
        self.config = self.state / "owner.json"
        self.retained = self.state / "retained.json"
        self.assignments = self.state / "profile-folders.json"
        managed_guard.durable_record(self.assignments, {"local/default": {"folder": [123]}})
        self.paths = {}
        for role in managed_runtime.ROLES:
            path = self.root / role / "config.yaml"
            path.parent.mkdir()
            self.paths[role] = path
        for path in (self.config, self.package, self.unit, *self.paths.values()):
            path.write_bytes(b"fixture")
        for name, value in dict(CODE=self.code, STATE=self.state, CONFIG=self.config, RETAINED=self.retained,
                                UNIT_PATH=self.unit, MODEL_ROUTE=self.state / "route.json").items():
            self.enterContext(patch.object(managed_service, name, value))
        self.runtime = Mock(owner=1001, installation="original")
        self.runtime.holders.return_value = {}
        self.stores = {key: {"directory": [i], "data": [i+20]} for i, key in enumerate(managed_runtime.VOLUMES)}
        self.runtime.volume_inventory.side_effect = lambda root, keys=managed_runtime.VOLUMES: {
            key: self.stores[key] for key in keys}
        self.roles = {name: "id-" + name for name in managed_runtime.ROLES}
        self.present = {value: managed_runtime.ROLES[key]["name"] for key, value in self.roles.items()}
        self.network = {managed_runtime.CLOUD_NETWORK: "network"}
        self.runtime.network.return_value = "network"
        self.record = dict(schema=2, mode="keep", capability=managed_service.KEEP, removed=False,
                           phase="removing", archive=None, steps={}, stores=dict(self.stores), worker=None, archived={},
                           assignments=managed_service.assignment_fingerprint(),
                           boundary=dict(roles=self.roles, owner=1001, installation="original", network="network",
                                         volumes={k: v["data"] for k, v in self.stores.items()},
                                         files=managed_guard.fingerprint([self.config, self.package, self.unit, *self.paths.values()])))
        for func, value in dict(quiet_volumes=None, no_volume_writers=None, check_keep_directories=None,
                                policy_paths=self.paths, containers_present=self.present, managed_networks=self.network,
                                guidance=None, owner_runtime=({}, self.runtime), retire_package=None).items():
            self.enterContext(patch.object(managed_service, func, return_value=value))
        self.enterContext(patch.object(managed_service.subprocess, "run")).return_value.stdout = b""
        self.enterContext(patch.object(managed_runtime, "verify_daemon", return_value=self.root))
        self.enterContext(patch.object(managed_runtime, "inspect", side_effect=lambda kind, identity: {
            "Id": identity, "State": {"Running": False}, "Config": {"Labels": {managed_runtime.LABEL: "original"}}}))
        self.enterContext(patch.object(managed_service, "replace_private", side_effect=lambda p, b, m: (p.write_bytes(b), p.chmod(m))))
        self.engine = self.enterContext(patch.object(managed_runtime, "run_engine", side_effect=self.remove))
        self.interrupt = False
        managed_guard.durable_record(self.retained, self.record)

    def remove(self, kind, action, identity):
        self.assertEqual(action, "rm")
        if kind == "container":
            self.present.pop(identity)
        elif kind == "network":
            self.network.clear()
        else:
            self.fail("Unexpected removal " + kind)
        if self.interrupt:
            self.interrupt = False
            raise RuntimeError("power loss")

    def test_interrupt_replay_drift_and_reuse_preserve_all_assignments(self):
        before = self.assignments.read_bytes()
        self.interrupt = True
        with self.assertRaises(protected_engine.EngineRefused):
            managed_service.resume_uninstall(managed_service.removal_reference(self.record), "keep")
        remaining = managed_service.retention_record()
        with self.assertRaises(protected_engine.EngineRefused):
            managed_service.resume_uninstall(managed_service.removal_reference(self.record), "keep")
        managed_service.resume_uninstall(managed_service.removal_reference(remaining), "keep")
        completed = managed_service.retention_record()
        self.assertFalse(completed["removed"])
        self.assertEqual(completed["phase"], "kept")
        self.assertFalse(self.package.exists())
        self.assertFalse(self.unit.exists())
        self.assertTrue(self.package.parent.exists())
        self.assertEqual(self.assignments.read_bytes(), before)
        self.assertEqual(self.engine.call_count, 3)
        self.assertIsNone(completed["archive"])
        ref = managed_service.removal_reference(completed)
        with patch.dict(self.stores, {"safe": {"data": [777]}}), self.assertRaises(protected_engine.EngineRefused):
            managed_service.begin_reuse(self.runtime, completed, self.root, ref)
        managed_guard.durable_record(self.assignments, {})
        with self.assertRaises(protected_engine.EngineRefused):
            managed_service.begin_reuse(self.runtime, completed, self.root, ref)
        self.assignments.write_bytes(before)
        with patch.object(managed_service, "payload", return_value={"file": b"new version"}):
            managed_service.begin_reuse(self.runtime, completed, self.root, ref)
            self.assertEqual(managed_service.retention_record()["phase"], "reinstalling")
            with self.assertRaises(protected_engine.EngineRefused):
                managed_service.begin_reuse(self.runtime, completed, self.root, ref)
            managed_service.begin_reuse(self.runtime, completed, self.root, managed_service.removal_reference(completed))
        self.assertEqual(self.assignments.read_bytes(), before)

    def prepare_purge(self):
        managed_service.resume_uninstall(managed_service.removal_reference(self.record), "keep")
        volumes = {key: self.root / ("volume-" + key) / "_data" for key in self.stores}
        for path in volumes.values():
            path.mkdir(parents=True)
            (path / "marker").write_bytes(b"retained")
        homes = {key: volumes[key] for key in managed_backup.HOMES}
        for path in homes.values():
            path.chmod(0o700)
        self.runtime.volume.side_effect = lambda root, key: volumes[key]
        self.runtime.volume_gone.side_effect = lambda root, key: not volumes[key].exists()
        self.runtime.stores.return_value = nullcontext({key: Mock(staging=volumes[key] / ".staging")
                                                       for key in managed_runtime.ORIGINAL_VOLUMES})
        for key in managed_runtime.ORIGINAL_VOLUMES:
            (volumes[key] / ".staging").mkdir()
        self.enterContext(patch.object(managed_service, "root_directory"))
        return volumes, homes

    def test_delete_retained_only_needs_image_for_compatible_snapshots(self):
        self.prepare_purge()
        s = managed_service
        self.runtime.image.side_effect = managed_runtime.ImageMissing("absent")
        s.deletion_plan(self.runtime, self.root, "delete-retained", None)
        snapshots = {key: dict(kind="snapshot", id=key, compatible=False) for key in ("one", "two")}
        with (patch.object(managed_backup, "permanent_inventory", return_value=snapshots),
              patch.object(managed_backup, "backup_record", return_value={"boundary": {}}),
              patch.object(managed_backup, "compatible", return_value=True) as matches):
            s.deletion_plan(self.runtime, self.root, "delete-retained", None)
            self.runtime.image.assert_not_called()
            for row in snapshots.values():
                row["compatible"] = True
            with self.assertRaises(managed_runtime.ImageMissing):
                s.deletion_plan(self.runtime, self.root, "delete-retained", None)
            self.runtime.image.reset_mock()
            self.runtime.image.side_effect = None
            s.deletion_plan(self.runtime, self.root, "delete-retained", None)
            self.runtime.image.assert_called_once()
            self.assertEqual(matches.call_count, 2)
            matches.return_value = False
            with self.assertRaisesRegex(PermissionError, "surviving snapshot"):
                s.deletion_plan(self.runtime, self.root, "delete-retained", None)
        self.assertFalse((self.state / s.DATA_JOURNAL).exists())

    def test_retained_purge_resumes_only_for_original_volumes_and_keeps_legacy_zip(self):
        volumes, homes = self.prepare_purge()
        archive = managed_backup.create_archive(self.state, managed_backup.reserve_archive(self.state, "uninstall"),
                    homes, {"owner": self.runtime.owner, "installation": self.runtime.installation,
                            "runtime": "docker.io/nousresearch/hermes-agent@sha256:" + "a" * 64})
        self.interrupt = True
        def remove(kind, action, name, timeout):
            self.assertEqual((kind, action), ("volume", "rm"))
            key = next(key for key, volume in managed_runtime.VOLUMES.items() if volume == name)
            shutil.rmtree(volumes[key].parent)
            if self.interrupt:
                self.interrupt = False
                raise RuntimeError("lost reply")
        self.engine.side_effect = remove
        before_cancel = self.engine.call_count
        with self.assertRaisesRegex(PermissionError, "Check storage"):
            managed_service.delete_managed("delete-retained", None)
        def approve():
            return managed_service.inspect_storage()["deletionReferences"]["delete-retained"]
        stale = approve()
        (homes["cloud-home"] / "marker").write_bytes(b"modified")
        with self.assertRaisesRegex(protected_engine.EngineRefused, "changed after review"):
            managed_service.delete_managed("delete-retained", None, stale)
        self.assertFalse((self.state / managed_service.DATA_JOURNAL).exists())
        self.assertTrue(all(path.exists() for path in volumes.values()))
        self.assertEqual(self.engine.call_count, before_cancel)
        with self.assertRaisesRegex(RuntimeError, "lost reply"):
            managed_service.delete_managed("delete-retained", None, approve())
        with patch.object(managed_service, "owner_configuration", return_value={}):
            reviewed = managed_service.recovery_records()["reference"]
        with patch.dict(self.stores, {"safe": {"data": [77]}}), self.assertRaises(protected_engine.EngineRefused):
            managed_service.delete_managed("delete-retained", None, reviewed)
        with patch.object(managed_service, "owner_configuration", return_value={}):
            receipt = managed_service.delete_managed("delete-retained", None, reviewed)
        record = managed_service.retention_record()
        self.assertEqual(receipt, {"state": "backups-only", "reference": managed_service.removal_reference(record)})
        self.assertFalse(record["removed"])
        self.assertFalse(self.assignments.exists())
        self.assertTrue(all(not path.exists() for path in volumes.values()))
        self.assertEqual(record["mode"], "backups-only")
        with patch.object(managed_service, "owner_configuration", return_value={}):
            self.assertEqual(managed_service.completed_purge_reference(), receipt["reference"])
        with patch.object(managed_service, "inspect_records", return_value={"state": "maintenance"}):
            with self.assertRaises(protected_engine.EngineRefused):
                managed_service.completed_purge_reference()
        with self.assertRaises(protected_engine.EngineRefused):
            managed_service.begin_reinstall(self.runtime, record, archive["id"], managed_service.removal_reference(record))
        managed_service.begin_reinstall(self.runtime, record, "fresh", managed_service.removal_reference(record))
        for key, path in volumes.items():
            path.mkdir(parents=True, mode=0o700)
            record["reinstall"]["volumes"][key] = [managed_backup.identity(path)]
        managed_service.verify_removed(self.runtime, record, self.root)
        (volumes["safe"] / "unexpected").touch()
        with self.assertRaises(protected_engine.EngineRefused):
            managed_service.verify_removed(self.runtime, record, self.root)
        (volumes["safe"] / "unexpected").unlink()
        managed_service.restore_reinstall(self.runtime, record)
        managed_service.restore_reinstall(self.runtime, record)
        for path in homes.values():
            self.assertFalse((path / "marker").exists())
        managed_service.check_archive(archive)

    def test_reuse_does_not_create_missing_file_store_sections(self):
        runtime = managed_runtime.ManagedDocker(1001, "a" * 32)
        with self.assertRaises(FileNotFoundError):
            runtime.prepare_file_volume(self.root, reuse=True)
        self.assertFalse((self.root / "files").exists())


class PortableSettingsTest(unittest.TestCase):
    def test_typed_rebuild_excludes_keys_urls_dispatch_and_unchecked_fields(self):
        raw = b"""model:
  provider: openrouter
  default: org/model
  api_key: fixture-secret
  key_env: SECRET_POINTER
  base_url: https://user:pass@example.org
  temperature: 0.5
  extra: {command: run}
agent: {max_turns: 12, shell: run}
kanban: {dispatch_profiles: [sales]}
display: {compact: true}
"""
        data, dropped = managed_backup.portable_settings(raw)
        self.assertEqual(json.loads(data), {"model": {"provider": "openrouter", "default": "org/model",
                                                        "temperature": 0.5}, "agent": {"max_turns": 12},
                                             "display": {"compact": True}})
        self.assertEqual(dropped, ["agent.shell", "kanban", "model.api_key", "model.base_url",
                                   "model.extra", "model.key_env"])
        self.assertEqual(managed_backup.portable_settings(data), (data, []))

    def test_settings_alias_tags_ambiguous_fields_and_limits(self):
        for data in (b"model: &a [*a]", b"model: !!str 42", b"agent: {max_turns: 1, max_turns: 2}",
                     b"model: one\nmodel: two", b"model: " + b"[" * 40 + b"]" * 40, b"x" * (512 * 1024 + 1)):
            with self.assertRaises(managed_backup.BackupRejected):
                managed_backup.portable_settings(data)


class PortableSwitchTest(unittest.TestCase):
    def setUp(self):
        from contextlib import nullcontext
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.root / "state"
        self.state.mkdir()
        self.paths = {role: self.root / role / "policy" for role in managed_runtime.ROLES}
        for path in self.paths.values():
            path.parent.mkdir()
            path.write_bytes(b"before")
        self.roots = {key: self.root / key / "_data" for key in managed_runtime.VOLUMES}
        for path in self.roots.values():
            path.mkdir(parents=True)
            (path / "marker").write_text("old")
        self.guard = Mock(blocked=False, lock=threading.RLock())
        self.guard.runtime.owner = 1001
        self.guard.runtime.installation = "installation"
        self.guard.runtime.stores.return_value = nullcontext({})
        self.guard.runtime.profiles.return_value = {"default": [1]}
        self.guard.runtime.volume.side_effect = lambda _, area: self.roots[area]
        self.guard.expected = self.inventory()
        self.enterContext(patch.object(managed_guard, "inventory", side_effect=self.inventory))
        for name, value in dict(STATE=self.state, MODEL_ROUTE=self.state / "route",
                                RETAINED=self.state / "retained.json").items():
            self.enterContext(patch.object(managed_service, name, value))
        for name, value in dict(no_volume_writers=None, quiet_volumes=None, policy_paths=self.paths,
                                imported_assignments={}, provision_gateway_token=None).items():
            self.enterContext(patch.object(managed_service, name, return_value=value))
        self.enterContext(patch.object(managed_backup, "stage_portable", side_effect=self.stage))

    def test_recovery_review_binds_removed_files_and_keeps_changed_restored_data(self):
        service = managed_service
        self.state.chmod(0o700)
        transaction = "a" * 32
        record = {"operation": service.PORTABLE_OPERATION, "transaction": transaction, "origin": "installed",
                  "before": self.guard.expected, "volumes": {}, "exchanged": list(self.roots)}
        directory = service.portable_transaction(record)
        directory.mkdir(mode=0o700)
        staged = self.stage(None, directory)
        record["directory"] = managed_backup.identity(directory)
        service.save_restore_files(directory, "old", self.roots, record)
        service.save_restore_files(directory, "restored", staged, record)
        for area, live in self.roots.items():
            held = live.parent / (".hcm-" + transaction) / "generation"
            held.parent.mkdir(mode=0o700)
            live.rename(held)
            shutil.copytree(staged[area], live)
            record["volumes"][area] = {"before": managed_backup.identity(held), "after": managed_backup.identity(live)}
        service.portable_checkpoint(record, "committed")
        initial = service.portable_recovery_reference(record, self.guard.runtime, root=self.root)
        marker = self.roots["cloud-home"] / "marker"
        marker.unlink()
        revised = service.portable_recovery_reference(record, self.guard.runtime, root=self.root)
        self.assertNotEqual(initial, revised)
        with (patch.object(service, "owner_runtime", return_value=({}, self.guard.runtime)),
              patch.object(managed_runtime, "verify_daemon", return_value=self.root),
              patch.object(service, "verify_portable_lock"),
              patch.object(service, "run_portable_handoff") as handoff):
            with self.assertRaises(protected_engine.EngineRefused) as stale:
                service.recover_portable(self.root, initial, keep=True)
            self.assertEqual(stale.exception.code, "recovery-changed")
            journal = self.state / service.DATA_JOURNAL
            before = journal.read_bytes()
            held_extra = self.roots["safe"].parent / (".hcm-" + transaction) / "generation/new-file"
            held_extra.write_text("keep this old data")
            with self.assertRaises(protected_engine.EngineRefused) as changed:
                service.recover_portable(self.root, service.portable_recovery_reference(record, self.guard.runtime), keep=True)
            self.assertEqual(changed.exception.code, "restore-files-changed")
            self.assertEqual(journal.read_bytes(), before)
            self.assertEqual(held_extra.read_text(), "keep this old data")
            held_extra.unlink()
            handoff.assert_not_called()
        issues, accepted, can_keep = service.restored_file_changes(directory, record, self.roots)
        self.assertEqual(issues, [{"area": "cloud-home", "file": "marker", "missing": 1,
                                   "oldData": True, "kind": "missing"}])
        self.assertTrue(can_keep)
        with (patch.object(managed_runtime, "verify_daemon", return_value=self.root),
              patch.object(managed_backup, "open_portable", side_effect=AssertionError("source ZIP is unavailable"))):
            for source in ({"source": "b" * 64}, {"source": "b" * 64, "backup": "c" * 32}):
                with self.subTest(saved="backup" in source):
                    self.assertEqual(service.portable_recovery_issues({**record, **source}, self.guard.runtime), (issues, True))
        self.assertNotIn(b"marker", (directory / "reviewed-restored.json").read_bytes())
        (staged["safe"] / "marker").write_text("damaged")
        unnamed, _, can_keep = service.restored_file_changes(directory, record, self.roots)
        self.assertEqual(unnamed, [{"area": "cloud-home", "file": None, "missing": 1,
                                    "oldData": True, "kind": "missing"}])
        self.assertTrue(can_keep)
        record["keptReview"] = accepted
        lists = service.read_restore_files(directory, record)
        service.check_restore_generations(record, self.roots, lists)
        extra = self.roots["cloud-home"] / "new-file"
        extra.write_bytes(b"keep me")
        with self.assertRaises(protected_engine.EngineRefused) as changed:
            service.check_restore_generations(record, self.roots, lists)
        self.assertEqual(changed.exception.code, "restore-files-changed")
        self.assertTrue(extra.exists())
        self.assertFalse(service.restored_file_changes(directory, record, self.roots)[2])
        extra.unlink()
        record.pop("keptReview")
        self.assertEqual(revised, service.portable_recovery_reference(record, self.guard.runtime, root=self.root))

    def inventory(self, *_):
        return {"owner": 1001, "installation": "installation",
                "volumes": {key: managed_backup.identity(root) for key, root in self.roots.items()},
                "files": managed_guard.fingerprint(self.paths.values())}

    def stage(self, stream, directory, *_):
        roots = {key: directory / key for key in self.roots}
        for path in roots.values():
            path.mkdir()
            (path / "marker").write_text("new")
        (directory / "held").mkdir()
        return roots

    def switch(self):
        import io
        managed_service.switch_portable(self.guard, self.root, self.roots, io.BytesIO(b"verified"),
                                        {"folders": {}}, {}, hashlib.sha256(b"verified").hexdigest())

    def test_prepared_digest_failure_leaves_no_stranded_directory(self):
        import io
        record = {"transaction": "a"*32, "before": self.guard.expected,
                  "operation": managed_service.PORTABLE_OPERATION}
        managed_service.portable_checkpoint(record, "prepared")
        directory = managed_service.portable_transaction(record)
        pipe = self.roots["cloud-home"] / "fifo"
        os.mkfifo(pipe)

        def run():
            stream = io.BytesIO(b"verified")
            managed_service.switch_portable(self.guard, self.root, self.roots, stream, {"folders": {}},
                                            {}, hashlib.sha256(stream.getvalue()).hexdigest(), prepared=record)
        with self.assertRaises(ValueError):
            run()
        self.assertFalse(directory.exists())
        pipe.unlink()
        directory.mkdir(mode=0o700)
        (directory / "foreign").touch()
        with self.assertRaises(managed_service.protected_engine.EngineRefused):
            run()
        (directory / "foreign").unlink()
        with self.assertRaises(managed_service.protected_engine.EngineRefused):
            run()  # No intent preceded this directory, even though it is empty.
        directory.rmdir()
        with patch.object(Path, "mkdir", side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                run()
        record = managed_guard.private_record(self.state / managed_service.DATA_JOURNAL)
        directory.mkdir(mode=0o700)
        run()
        self.assertTrue(all((root / "marker").read_text() == "new" for root in self.roots.values()))

    def test_installed_rollback_restarts_only_verified_prior_service(self):
        import io
        service = managed_service
        self.state.chmod(0o700)
        self.guard.worker = None
        config = self.state / "owner"
        config.touch()
        for name, value in dict(CONFIG=config).items():
            self.enterContext(patch.object(service, name, value))
        for name, value in dict(owner_runtime=({}, self.guard.runtime), installed_payload_matches=True,
                                removal_review=({"running": []}, None)).items():
            self.enterContext(patch.object(service, name, return_value=value))
        self.enterContext(patch.object(managed_guard, "Guard", return_value=self.guard))
        self.enterContext(patch.object(service.subprocess, "run"))
        restart = self.enterContext(patch.object(service, "start_after_review"))
        self.enterContext(patch.object(managed_backup, "stage_portable", side_effect=ValueError("stage failure")))

        def handoff(fd, record, stream):
            service.switch_portable(self.guard, self.root, self.roots, stream,
                                    {"folders": {}}, {}, record["source"], prepared=record)

        with patch.object(service, "run_portable_handoff", side_effect=handoff), service.state_lock() as fd:
            with self.assertRaisesRegex(ValueError, "stage failure"):
                service.restore_locked(self.root, fd, io.BytesIO(b"verified"),
                                       hashlib.sha256(b"verified").hexdigest(), self.root, 1001)
        restart.assert_called_once_with()
        self.assertFalse(service.pending_maintenance())
        self.assertEqual(self.inventory(), self.guard.expected)

    def test_restore_refuses_changed_destination_before_preparing_image(self):
        service = managed_service
        runtime = self.guard.runtime
        config = self.state / "owner.json"
        config.touch()
        self.state.chmod(0o700)
        service.RETAINED.touch()
        empty = {"mode": "backups-only"}
        kept = {"mode": "keep"}
        reference = service.retained_restore_review(runtime, self.root, empty)
        kept_reference = service.retained_restore_review(runtime, self.root, kept)
        with (patch.object(service, "CONFIG", config), patch.object(service, "owner_runtime", return_value=({}, runtime)),
              patch.object(service, "root_directory"), patch.object(service, "retention_record") as retention,
              patch.object(managed_runtime, "verify_daemon", return_value=self.root),
              patch.object(service, "restore_locked") as restore, tempfile.TemporaryFile() as archive):
            for current, stale in ((kept, reference), (empty, kept_reference),
                                   (empty, reference.removeprefix("backups-only:")),
                                   (kept, "backups-only:" + kept_reference),
                                   ({**empty, "changed": True}, reference)):
                retention.return_value = current
                with self.subTest(current=current, stale=stale):
                    with self.assertRaises(protected_engine.EngineRefused) as error:
                        service.restore_verified_input(self.root, archive, archive, 1001, "a" * 64, {},
                                                       inspect_only=False, managed=None, recovery_reference=None,
                                                       destination_reference=stale, reviewed_agent=None, require_destination=True)
                    self.assertEqual(error.exception.code, "recovery-changed")
            runtime.prepare_image.assert_not_called()
            restore.assert_not_called()
            retention.return_value = empty
            with (patch.object(service, "runtime_present", return_value=False), patch.object(service, "verify_removed"),
                  patch.object(service, "portable_classifier"), patch.object(managed_backup, "check_portable")):
                service.restore_verified_input(self.root, archive, archive, 1001, "a" * 64, {},
                                               inspect_only=False, managed=None, recovery_reference=None,
                                               destination_reference=reference, reviewed_agent=None, require_destination=True)
            runtime.prepare_image.assert_called_once()
            self.assertEqual(restore.call_args.kwargs["destination_reference"], reference)
            config.unlink()
            with self.assertRaises(protected_engine.EngineRefused) as error:
                service.restore_verified_input(self.root, archive, archive, 1001, "a" * 64, {},
                                               inspect_only=False, managed={"id": "b" * 32}, recovery_reference=None,
                                               destination_reference=None, reviewed_agent={"version": "1.2.3"},
                                               require_destination=True)
            self.assertEqual(error.exception.code, "recovery-changed")
            restore.assert_called_once()

    def test_restore_review_waits_for_status_reader_but_refuses_other_holders(self):
        from concurrent.futures import ThreadPoolExecutor, wait

        runtime = self.guard.runtime
        self.guard.expected.update(roles={}, image="fixture")
        self.guard.worker = None
        runtime.volume_inventory.return_value = {}
        runtime.archived_role.return_value = False
        holders = {"status-reader": {}}
        runtime.holders.return_value = holders
        with (patch.object(managed_runtime, "verify_daemon", return_value=self.root),
              patch.object(managed_service, "archive_runtimes", return_value=[]),
              patch.object(managed_backup, "archive_inventory", return_value={}),
              ThreadPoolExecutor(max_workers=1) as pool):
            # Status holds the guard until its read-only Cloud container exits.
            with self.guard.lock:
                review = pool.submit(managed_service.installed_restore_review, self.guard, self.root)
                if wait([review], timeout=0.1).done:
                    review.result()
                    self.fail("Restore reviewed storage while the status reader was active")
                holders.clear()
            start = time.monotonic()
            if not wait([review], timeout=5).done:
                self.fail(f"Restore review timed out (limit 5s, elapsed {time.monotonic()-start:.1f}s)")
            reference = review.result()
            self.assertEqual(reference, managed_service.installed_restore_review(self.guard, self.root))
            holders["unrelated"] = {}
            with self.assertRaises(protected_engine.EngineRefused) as refusal:
                managed_service.installed_restore_review(self.guard, self.root)
            self.assertEqual(refusal.exception.code, "removal-holder")

    def test_installed_restore_reviews_library_copy_only_after_service_has_stopped(self):
        service = managed_service
        config = self.state / "owner.json"
        config.touch()
        self.guard.worker = None
        copy = self.roots["copy"] / "marker"
        review = {"running": [], "reference": "owner-review"}
        archive = b"reviewed source"
        digest = hashlib.sha256(archive).hexdigest()
        journal = self.state / service.DATA_JOURNAL

        with (patch.object(service, "CONFIG", config),
              patch.object(service, "owner_runtime", return_value=({}, self.guard.runtime)),
              patch.object(service, "removal_review", return_value=(review, None)),
              patch.object(service, "installed_payload_matches", return_value=True),
              patch.object(managed_guard, "Guard", return_value=self.guard),
              patch.object(managed_runtime, "verify_daemon", return_value=self.root),
              patch.object(service, "verify_portable_lock"), patch.object(service.subprocess, "run") as systemd,
              patch.object(service, "run_portable_handoff", side_effect=InterruptedError("before staging")) as handoff):
            reference = service.installed_restore_review(self.guard, self.root)
            copy.write_text("latest Library publication before shutdown")
            self.assertEqual(service.installed_restore_review(self.guard, self.root), reference)
            with service.state_lock() as fd, self.assertRaises(InterruptedError):
                service.restore_locked(self.root, fd, io.BytesIO(archive), digest, self.root, 1001,
                                       destination_reference=reference)
            handoff.assert_called_once()
            systemd.assert_called_once_with([service.SYSTEMD, "stop", service.SERVICE], check=True, timeout=190)
            record = managed_guard.private_record(journal)
            self.assertEqual(record["phase"], "prepared")
            stopped_reference = service.portable_recovery_reference(record, self.guard.runtime)
            copy.unlink()
            with self.assertRaises(protected_engine.EngineRefused) as stale:
                service.recover_portable(self.root, stopped_reference)
            self.assertEqual(stale.exception.code, "recovery-changed")
            self.assertEqual(managed_guard.private_record(journal), record)
            self.assertEqual(systemd.call_count, 1)

    def test_activation_retry_does_not_repeat_exchanges_or_token_publication(self):
        auth = {"generation": "a"*32}
        managed_guard.durable_record(self.state / managed_service.PORTABLE_AUTH, auth)
        managed_guard.durable_record(self.state / "boundary.json", self.guard.expected)
        marker = self.state / managed_service.PORTABLE_ENABLE
        managed_guard.durable_record(marker, {"boundary": self.guard.expected, "ownerState": managed_backup.identity(self.root),
                                             "auth": managed_guard.reference(auth)})
        self.enterContext(patch.object(managed_service, "owner_runtime", return_value=({}, self.guard.runtime)))
        self.enterContext(patch.object(managed_service, "installed_payload_matches", return_value=True))
        self.enterContext(patch.object(managed_guard, "Guard", return_value=self.guard))
        self.guard.expected["roles"] = {}
        self.enterContext(patch.object(managed_guard, "inventory", return_value=self.guard.expected))
        managed_guard.durable_record(self.state / "boundary.json", self.guard.expected)
        managed_guard.durable_record(marker, {**managed_guard.private_record(marker), "boundary": self.guard.expected})
        reference = managed_guard.reference(managed_guard.private_record(marker))
        with patch.object(managed_service, "enable_protected_service", side_effect=[OSError("offline"), None]), \
                patch.object(managed_service, "publish_file") as publish:
            with self.assertRaises(OSError):
                managed_service.recover_portable(self.root, reference)
            self.assertTrue(marker.exists())
            managed_service.recover_portable(self.root, reference)
            self.assertFalse(marker.exists())
            publish.assert_not_called()

    def test_partial_copy_is_retired_only_from_recorded_wrapper(self):
        def interrupted(source, destination, digest):
            destination.mkdir()
            (destination / "incomplete").write_bytes(b"partial")
            raise OSError("copy failed")
        with patch.object(managed_backup, "checked_copy", side_effect=interrupted), self.assertRaises(OSError):
            self.switch()
        self.assertEqual(self.inventory(), self.guard.expected)
        self.assertFalse(list(self.root.glob("*/.hcm-*")))
        self.assertFalse((self.state / managed_service.DATA_JOURNAL).exists())

    def test_automatic_restore_undo_keeps_a_new_file_and_can_retry_with_an_old_file_missing(self):
        service = managed_service
        original = self.inventory()
        journal = self.state / service.DATA_JOURNAL
        exchange = managed_backup.exchange_generation
        first = next(iter(self.roots.values()))
        (first / "optional").write_text("old file")
        new_file = None

        def interrupt(live, held):
            nonlocal new_file
            self.assertEqual(live, first)
            exchange(live, held)
            new_file = held / "new"
            new_file.write_text("keep this file")
            (held / "optional").unlink()
            raise OSError("restore exchange interrupted")

        with patch.object(managed_backup, "exchange_generation", interrupt):
            with self.assertRaises(protected_engine.EngineRefused) as changed:
                self.switch()
        self.assertEqual(changed.exception.code, "restore-files-changed")
        self.assertEqual(new_file.read_text(), "keep this file")
        self.assertEqual((first / "marker").read_text(), "new")
        self.assertTrue(journal.exists())

        new_file.unlink()
        service.finish_portable(self.guard, managed_guard.private_record(journal), self.roots)
        self.assertEqual(self.inventory(), original)
        self.assertEqual((first / "marker").read_text(), "old")
        self.assertFalse((first / "optional").exists())
        self.assertFalse(journal.exists())

    def test_missing_old_file_after_staging_does_not_strand_the_restore(self):
        service = managed_service
        checkpoint = service.portable_checkpoint

        def remove_old_file(record, phase):
            checkpoint(record, phase)
            if phase == "switching" and not record["exchanged"]:
                (self.roots["safe"] / "marker").unlink()

        with patch.object(service, "portable_checkpoint", side_effect=remove_old_file):
            self.switch()
        self.assertEqual((self.roots["safe"] / "marker").read_text(), "new")
        self.assertFalse((self.state / service.DATA_JOURNAL).exists())

    def test_first_staging_checkpoint_already_allows_an_old_file_to_disappear(self):
        service = managed_service
        checkpoint = service.portable_checkpoint

        def interrupt(record, phase):
            checkpoint(record, phase)
            if phase == "staging":
                raise SystemExit("lost immediately after staging began")

        with patch.object(service, "portable_checkpoint", interrupt), self.assertRaises(SystemExit):
            self.switch()
        journal = self.state / service.DATA_JOURNAL
        record = managed_guard.private_record(journal)
        original = self.inventory()
        for path in self.roots.values():
            (path / "marker").unlink()
        service.finish_portable(self.guard, record, self.roots)
        self.assertFalse(journal.exists())
        self.assertEqual(self.inventory(), original)
        self.assertTrue(all(not list(path.iterdir()) for path in self.roots.values()))

    def test_restore_cleanup_keeps_the_unpacked_copy_until_every_old_area_is_gone(self):
        service = managed_service
        retire = managed_backup.remove_generation
        journal = self.state / service.DATA_JOURNAL

        def interrupt_after_removing_one_old_area(path, token, allowed):
            existed = (path.parent / (".hcm-" + token) / "generation").exists()
            retire(path, token, allowed)
            if existed:
                raise SystemExit("interrupted after removing one old area")

        with patch.object(managed_backup, "remove_generation", interrupt_after_removing_one_old_area):
            with self.assertRaises(SystemExit):
                self.switch()
            for remaining in reversed(range(len(self.roots))):
                record = managed_guard.private_record(journal)
                directory = service.portable_transaction(record)
                self.assertEqual(len(list(self.root.glob("*/.hcm-*/generation"))), remaining)
                for area in self.roots:
                    self.assertEqual((directory / area / "marker").read_text(), "new")
                if remaining:
                    with self.assertRaises(SystemExit):
                        service.finish_portable(self.guard, record, self.roots)

        remove_tree = shutil.rmtree

        def interrupt_after_removing_one_unpacked_area(path, *args, **kwargs):
            remove_tree(path, *args, **kwargs)
            if path.parent == directory and path.name in self.roots:
                raise SystemExit("interrupted after removing one unpacked area")

        with patch.object(shutil, "rmtree", interrupt_after_removing_one_unpacked_area), self.assertRaises(SystemExit):
            service.finish_portable(self.guard, record, self.roots)
        marker = self.roots["local-home"] / "marker"
        marker.unlink()
        issues, _, keepable = service.restored_file_changes(directory, record, self.roots)
        self.assertEqual(issues, [{"area": "local-home", "file": None, "missing": 1, "oldData": False, "kind": "missing"}])
        self.assertTrue(keepable)
        service.portable_checkpoint({**record, "origin": "installed"}, "committed")

        def handoff(_fd, recovered):
            self.assertNotIn(b"marker", journal.read_bytes())
            service.finish_portable(self.guard, recovered, self.roots)

        def activate(_owner, _fd, recovered):
            self.assertEqual(recovered["phase"], "activating")
            journal.unlink()

        with (patch.object(service, "owner_runtime", return_value=({}, self.guard.runtime)),
              patch.object(managed_runtime, "verify_daemon", return_value=self.root),
              patch.object(service, "verify_portable_lock"), patch.object(service, "run_portable_handoff", side_effect=handoff),
              patch.object(service, "activate_portable", side_effect=activate) as activation):
            reference = service.portable_recovery_reference(managed_guard.private_record(journal), self.guard.runtime)
            service.recover_portable(self.root, reference, keep=True)
        activation.assert_called_once()
        self.assertFalse(marker.exists())
        self.assertFalse(journal.exists())

    def test_single_exclusive_lock_survives_handoff_but_cannot_be_reopened_or_replayed(self):
        self.state.chmod(0o700)
        with patch.dict(os.environ, SUDO_UID="1001"), patch.object(managed_service, "payload", return_value={"app": b"x"}):
            record = {"owner": 1001, "operation": "portable-restore", "phase": "prepared",
                      "package": managed_guard.reference(managed_service.digests(managed_service.payload()))}
            managed_guard.durable_record(self.state / managed_service.DATA_JOURNAL, record)
            with managed_service.state_lock() as fd:
                inherited = os.dup(fd)
                try:
                    managed_service.verify_portable_lock(inherited, record)
                    with self.assertRaises(protected_engine.EngineRefused), managed_service.state_lock():
                        self.fail()
                    for key, value in (("phase", "reused"), ("owner", 2000), ("package", "changed")):
                        with self.assertRaises(PermissionError):
                            managed_service.verify_portable_lock(inherited, {**record, key: value})
                    with patch.object(managed_service, "payload", return_value={"app": b"drift"}):
                        with self.assertRaises(PermissionError):
                            managed_service.verify_portable_lock(inherited, record)
                    other = os.open(self.state, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        with self.assertRaises(PermissionError):
                            managed_service.verify_portable_lock(other, record)
                    finally:
                        os.close(other)
                finally:
                    os.close(inherited)
            with managed_service.state_lock(shared=True) as shared, self.assertRaises(PermissionError):
                managed_service.verify_portable_lock(shared, record)

    def test_clean_preparation_visible_even_before_owner_file_is_published(self):
        record = {"operation": "portable-restore", "phase": "preparing", "origin": "clean", "owner": 1001}
        managed_guard.durable_record(self.state / managed_service.DATA_JOURNAL, record)
        self.enterContext(patch.object(managed_service, "CONFIG", self.state / "missing.json"))
        self.enterContext(patch.object(managed_runtime, "verify_daemon", return_value=self.root))
        with patch.dict(os.environ, SUDO_UID="1001"):
            with self.assertRaises(protected_engine.EngineRefused) as refused:
                managed_service.recovery_records()
            self.assertEqual(refused.exception.code, "installation-format")
            record["format"] = protected_engine.INSTALLATION_FORMAT
            managed_guard.durable_record(self.state / managed_service.DATA_JOURNAL, record)
            result = managed_service.recovery_records()
            self.assertEqual((result["state"], result["phase"], result["resume"]),
                             ("maintenance", "preparing", "portable-restore"))
        with patch.dict(os.environ, SUDO_UID="1002"), self.assertRaises(protected_engine.EngineRefused):
            managed_service.recovery_records()

    def test_recovery_rechecks_installed_entry_before_passing_lock(self):
        entry = self.root / "managed_service.py"
        entry.write_bytes(b"installed")
        self.enterContext(patch.object(managed_service, "installed_files", return_value=[entry]))
        self.enterContext(patch.object(managed_service, "installed_payload_matches", return_value=True))
        self.enterContext(patch.object(managed_service, "verify_portable_lock"))
        with patch.object(managed_service.subprocess, "run") as run:
            record = {"phase": "switching", "before": {"files": managed_guard.fingerprint([entry])}}
            managed_service.run_portable_handoff(47, record)
            self.assertEqual(run.call_args.kwargs["pass_fds"], (47,))
            self.assertIn("portable-handoff", run.call_args.args[0])
            self.assertNotIn("--input-fd", run.call_args.args[0])
            self.assertEqual(run.call_args.args[0][-1], managed_guard.reference(record))
            entry.write_bytes(b"changed")
            with self.assertRaises(protected_engine.EngineRefused):
                managed_service.run_portable_handoff(47, record)
            run.assert_called_once()

    def test_interrupted_metadata_restores_prior_controls_and_authority(self):
        paths = managed_service.portable_metadata()
        for key, path in paths.items():
            if key not in self.paths:
                path.write_bytes(b'{"heldArchives":[]}')
                path.chmod(0o600)
        original = {key: path.read_bytes() for key, path in paths.items()}
        checkpoint = managed_service.portable_checkpoint
        for point in ("assignments", "cloud", "local", "auth"):
            def interrupt(record, phase):
                checkpoint(record, phase)
                if phase == "switching" and (point in record or point in record.get("policies", [])):
                    raise SystemExit
            with self.subTest(point=point), patch.object(managed_service, "portable_checkpoint", interrupt):
                with self.assertRaises(SystemExit):
                    self.switch()
            journal = managed_guard.private_record(self.state / managed_service.DATA_JOURNAL)
            managed_service.finish_portable(self.guard, journal, self.roots)
            self.assertEqual({key: path.read_bytes() for key, path in paths.items()}, original)
            self.assertEqual(self.inventory(), self.guard.expected)
            self.assertFalse(managed_service.interrupted_maintenance())

    def test_each_interrupted_exchange_recovers_before_any_normal_access(self):
        service = managed_service
        original = self.inventory()
        real = managed_backup.exchange_generation
        journal_path = self.state / service.DATA_JOURNAL

        def stage_with_extra(stream, directory, *args):
            staged = self.stage(stream, directory, *args)
            for path in staged.values():
                (path / "second").write_text("may be removed after review")
            return staged

        def finish_handoff(_fd, record):
            service.finish_portable(self.guard, record, self.roots)

        self.enterContext(patch.object(managed_backup, "stage_portable", side_effect=stage_with_extra))
        self.enterContext(patch.object(service, "owner_runtime", return_value=({}, self.guard.runtime)))
        self.enterContext(patch.object(managed_runtime, "verify_daemon", return_value=self.root))
        self.enterContext(patch.object(service, "verify_portable_lock"))
        self.enterContext(patch.object(service, "restart_prior_installation"))
        self.enterContext(patch.object(service, "run_portable_handoff", side_effect=finish_handoff))
        for index in range(1, 6):
            count = 0
            for path in self.roots.values():
                (path / "optional").write_text("may be removed before review")
                (path / "second").write_text("may be removed after review")

            def interrupt(*args):
                nonlocal count
                real(*args)
                count += 1
                if count == index:
                    raise SystemExit("simulated loss")

            with self.subTest(index=index), patch.object(managed_backup, "exchange_generation", interrupt):
                with self.assertRaises(SystemExit):
                    self.switch()
                self.assertTrue(managed_service.interrupted_maintenance())
                with self.assertRaises(PermissionError), managed_service.file_access():
                    self.fail()
                journal = {**managed_guard.private_record(journal_path), "origin": "installed"}
                managed_guard.durable_record(journal_path, journal)
                journal_before = journal_path.read_bytes()
                before_recovery = self.inventory()
                for area, live in self.roots.items():
                    held = live.parent / (".hcm-" + journal["transaction"]) / "generation"
                    was_exchanged = managed_backup.identity(live) == journal["volumes"][area]["after"]
                    used = (live, held) if was_exchanged else (live,)
                    old = held if was_exchanged else live
                    (old / "optional").unlink()
                    for path in used:
                        inspected = service.portable_recovery_reference(journal, self.guard.runtime)
                        nested = path / "later"
                        nested.mkdir()
                        entry = nested / "new"
                        entry.write_text("preserve this")
                        with self.assertRaises(protected_engine.EngineRefused) as changed:
                            managed_service.finish_portable(self.guard, journal, self.roots)
                        self.assertEqual(changed.exception.code, "restore-files-changed")
                        self.assertEqual(self.inventory(), before_recovery)
                        self.assertEqual(entry.read_text(), "preserve this")
                        entry.unlink()
                        nested.rmdir()
                        self.assertEqual(service.portable_recovery_reference(journal, self.guard.runtime), inspected)
                        (path / "second").unlink()
                        with self.assertRaises(protected_engine.EngineRefused) as stale:
                            service.recover_portable(self.root, inspected)
                        self.assertEqual(stale.exception.code, "recovery-changed")
                        self.assertEqual(journal_path.read_bytes(), journal_before)
                        self.assertEqual(self.inventory(), before_recovery)
                service.recover_portable(self.root, service.portable_recovery_reference(journal, self.guard.runtime))
                self.assertFalse(managed_service.interrupted_maintenance())
                self.assertEqual(self.inventory(), original)
                for path in self.roots.values():
                    self.assertEqual((path / "marker").read_text(), "old")
                    self.assertFalse((path / "optional").exists())
                    self.assertFalse((path / "second").exists())

    def test_durable_commit_finishes_forward_and_retains_pending_auth(self):
        original = managed_service.portable_checkpoint

        def interrupt(record, phase):
            original(record, phase)
            if phase == "committed":
                raise SystemExit

        with patch.object(managed_service, "portable_checkpoint", interrupt), self.assertRaises(SystemExit):
            self.switch()
        journal = managed_guard.private_record(self.state / managed_service.DATA_JOURNAL)
        managed_service.finish_portable(self.guard, journal, self.roots)
        self.assertFalse(managed_service.interrupted_maintenance())
        self.assertEqual(self.inventory(), journal["after"])
        for path in self.roots.values():
            self.assertEqual((path / "marker").read_text(), "new")
        auth = managed_guard.private_record(self.state / managed_service.PORTABLE_AUTH)
        self.assertEqual(auth["pending"]["cloud"], ["default"])
        self.assertFalse(managed_guard.private_record(managed_service.MODEL_ROUTE)["enabled"])
