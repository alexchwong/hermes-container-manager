"""Disposable interrupted installs with real locking and simulated private effects."""
import io
import json
import os
from pathlib import Path
import secrets
import tempfile
import time
from types import SimpleNamespace
import unittest
import zipfile
from unittest.mock import patch

from hcm import agent_release, inventory, managed_runtime as docker, managed_service as service, protected_engine


def agent_candidate():
    return dict(version="1.2.3", commit="a"*40, tagObject="b"*40, releaseId=42, tag="rc.1-v1.2.3",
                platform=agent_release.host_platform(), image=agent_release.IMAGE + "@sha256:" + "c"*64,
                indexDigest="sha256:" + "d"*64, configDigest="sha256:" + "e"*64)


class SetupTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        home = root / "home"
        home.mkdir()
        self.state = home / "state"
        self.root = root
        self.state.mkdir(mode=0o700)
        private = root / "private"
        self.enterContext(patch.multiple(service, STATE=private, CONFIG=private / "owner.json",
                                        CODE=root / "code", UNIT_PATH=root / "unit", RETAINED=root / "retained"))
        self.enterContext(patch.object(docker, "POLICY", root / "policy"))
        self.enterContext(patch.dict(os.environ, SUDO_UID=str(os.getuid())))
        account = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid(), pw_dir=str(home))
        self.enterContext(patch.object(service.pwd, "getpwuid", return_value=account))
        self.backup_key = service.backup_envelope.ensure_key(home)
        original = Path.lstat

        def ownership(path):
            info = original(path)
            if not path.is_relative_to(root) or path.is_relative_to(home) or path == private / "backups":
                return info
            fields = list(info)
            fields[4:6] = [0, 0]
            return os.stat_result(fields)

        def publish(fd, name, data, mode, *args):
            file = Path("/proc/self/fd") / str(fd) / name
            file.write_bytes(data)
            file.chmod(mode)

        self.enterContext(patch.object(Path, "lstat", ownership))
        self.writes = self.enterContext(patch.object(service, "publish_file", side_effect=publish))
        self.enable = self.enterContext(patch.object(service, "enable_protected_service"))
        self.enterContext(patch.object(docker, "verify_daemon", return_value=root))
        self.image_present = True
        agent = agent_candidate()
        self.enterContext(patch.object(agent_release, "discover", return_value=agent))

        def inspect_image(kind, name):
            self.assertEqual((kind, name), ("image", agent["image"]))
            if not self.image_present:
                raise docker.ImageMissing("Fixture image is absent")
            return {"Id": agent["configDigest"], "RepoDigests": [name], "Os": "linux",
                    "Architecture": agent["platform"].split("/")[1], "RootFS": {"Layers": ["layer"]}}

        self.enterContext(patch.object(docker, "inspect", side_effect=inspect_image))
        self.engine = self.enterContext(patch.object(docker, "run_engine", return_value=b""))
        self.prepare = self.enterContext(patch.object(docker.ManagedDocker, "prepare"))
        self.snapshot = self.enterContext(patch.object(service.managed_guard, "inventory", return_value={}))

    def interrupt(self):
        def stop(*args, **kwargs):
            if args[:2] == ("image", "pull"):
                raise InterruptedError
            return b""

        self.image_present = False
        self.engine.side_effect = stop
        with self.assertRaises(InterruptedError):
            service.install(self.state)
        self.engine.side_effect = None
        self.image_present = True
        self.assertEqual(inventory.managed_installation(), "Incomplete")
        return service.recovery_records(self.state)["setupReference"]

    def refuse(self, reference, code=None):
        self.writes.reset_mock()
        self.prepare.reset_mock()
        with self.assertRaises(protected_engine.EngineRefused) as refused:
            service.install(self.state, reviewed=reference)
        if code:
            self.assertEqual(refused.exception.code, code)
        self.writes.assert_not_called()
        self.prepare.assert_not_called()

    def test_recheck_both_interruptions_before_writing(self):
        first = self.interrupt()
        owner = service.CONFIG.stat().st_ino
        self.refuse(None)
        self.refuse("0" * 64)
        self.refuse(service.recovery_records(self.state.parent)["setupReference"])
        self.snapshot.side_effect = [InterruptedError(), {}]
        with self.assertRaises(InterruptedError):
            service.install(self.state, reviewed=first)
        self.assertEqual(inventory.managed_installation(), "Installed")
        self.assertEqual(service.service_version(), "current")
        second = service.recovery_records(self.state)
        self.assertEqual(second["detailState"], "incomplete")
        self.assertEqual(second["footprint"], "Installed")
        self.refuse(first)
        self.refuse(None)
        with self.assertRaises(protected_engine.EngineRefused):
            service.install(self.state, reviewed=second["setupReference"], review_until=time.monotonic()-1)
        self.enable.assert_not_called()
        service.install(self.state, reviewed=second["setupReference"])
        self.enable.assert_called_once()
        self.assertEqual(service.CONFIG.stat().st_ino, owner)
        self.assertTrue((service.STATE / "boundary.json").is_file())
        self.refuse(second["setupReference"])

    def test_fresh_agent_drift_refuses_before_owner_publication_or_pull(self):
        agent = agent_candidate()
        with patch.object(agent_release, "discover", return_value={**agent, "releaseId": 43}):
            with self.assertRaisesRegex(ValueError, "official Agent release changed"):
                service.install(self.state, choice="fresh", agent=agent)
        self.assertFalse(service.CONFIG.exists())
        self.assertFalse(any(call.args[:2] == ("image", "pull") for call in self.engine.call_args_list))
        self.prepare.assert_not_called()

    def test_interrupted_verified_install_keeps_selected_agent_and_refuses_wrong_image(self):
        agent = agent_candidate()
        local_image = {"Id": "sha256:" + "f"*64, "Os": "linux", "Architecture": agent["platform"].split("/")[1],
                       "RepoDigests": [agent["image"]], "RootFS": {"Layers": ["layer"]}}
        with (patch.object(agent_release, "discover", return_value=agent),
              patch.object(docker, "inspect", return_value=local_image)):
            with self.assertRaises(protected_engine.EngineRefused) as failure:
                service.install(self.state, choice="fresh", agent=agent)
        self.assertEqual(failure.exception.code, "docker-pull")
        self.prepare.assert_not_called()
        self.enable.assert_not_called()
        self.assertIn(agent["image"], self.engine.call_args.args)
        self.assertEqual(json.loads(service.CONFIG.read_text())["agent"], agent)
        with patch.object(agent_release, "discover", side_effect=AssertionError("Must load offline")):
            config = service.owner_configuration()
            self.assertEqual(service.runtime_for(config).identity, agent)
            boundary = service.STATE / "boundary.json"
            record = {"owner": config["owner"], "installation": config["installation"],
                      "agent": agent, "image": agent["configDigest"]}
            boundary.write_text(json.dumps(record))
            boundary.chmod(0o600)
            self.assertEqual(service.runtime_for(config).image_reference, agent["image"])
            boundary.write_text(json.dumps({**record, "image": agent["image"].split("@", 1)[1]}))
            self.assertEqual(service.runtime_for(config).image_reference, agent["image"])
            boundary.write_text(json.dumps({**record, "image": local_image["Id"]}))
            with self.assertRaisesRegex(PermissionError, "config digest"):
                service.runtime_for(config)
            boundary.write_text(json.dumps({k: v for k, v in record.items() if k != "agent"}))
            with self.assertRaises(protected_engine.EngineRefused) as old:
                service.runtime_for(config)
            self.assertEqual(old.exception.code, "installation-format")

    def portable_source(self, runtime=None):
        backup = service.managed_backup
        with tempfile.TemporaryDirectory() as fixture:
            roots = {source: Path(fixture) / source for source in backup.PORTABLE_SOURCES}
            for path in roots.values():
                path.mkdir()
            (roots["cloud-home"] / "note").write_bytes(b"test")
            manifest, _ = backup.portable_plan(
                roots, {"cloud": ["default"], "local": ["default"]}, {"safe": {}, "library": {}},
                classify=lambda paths: [False] * len(paths), runtime=runtime or agent_release.IMAGE + "@sha256:" + "a" * 64)
            summary = {"format": 4, "id": secrets.token_hex(16), "created": 0, "owner": "fixture",
                       "versions": {"hcm": "0.1.0-dev", "agent": "1.0.0", "desktop": None},
                       "profiles": {"cloud": ["default"], "local": ["default"]},
                       "areas": dict.fromkeys(service.backup_envelope.AREAS, 0), "excluded": 0, "dropped": 0,
                       "returns": service.backup_envelope.RETURN_CHANGES, "signIns": [], "keyId": self.backup_key["id"]}
            manifest.update(format=4, about=summary)
            exterior = io.BytesIO()
            with tempfile.TemporaryFile(dir=self.root) as inner:
                with zipfile.ZipFile(inner, "w") as archive:
                    archive.writestr("manifest.json", json.dumps(manifest))
                    archive.writestr("cloud-home/00000001", b"test")
                inner.flush()
                service.backup_envelope.pack(exterior, inner, summary, self.backup_key, self.root)
            return exterior.getvalue()

    def test_protected_failures_give_only_safe_next_steps(self):
        agent = agent_candidate()
        secret = "/private/token=secret"

        def release(*args, **kwargs):
            agent_release.review(agent)

        def refusal(operation, target, error, expected, *args):
            if operation == "portable-restore":
                args += ("--archive-digest", "a" * 64, "--summary-reference", "b" * 64, "--key-selection", "c" * 32)
            with (patch("sys.argv", ["service", operation, *args]), patch.object(os, "geteuid", return_value=0),
                  patch("sys.stderr", new_callable=io.StringIO) as output,
                  patch.object(service.backup_envelope, "read_key_selection", return_value=None),
                  patch.object(service, target, side_effect=error), self.assertRaises(SystemExit) as stopped):
                service.main()
            self.assertEqual(output.getvalue(), "HCM-FAILURE:" + expected + "\n")
            self.assertEqual(stopped.exception.code, protected_engine.FAILURES[expected])
            self.assertNotIn(secret, stopped.exception.code)

        owner = str(self.state)
        for op, target, args in (("install", "install", [owner]), ("agent-upgrade", "change_agent", []),
                                 ("portable-restore", "restore_input", [owner])):
            with patch.object(agent_release, "discover", side_effect=agent_release.ReleaseUnavailable(secret)), \
                    patch("os.fstat", return_value=Path(__file__).stat()):
                refusal(op, target, release, "agent-unavailable", *args)
            with patch.object(agent_release, "discover", return_value=dict(agent, releaseId=43)), \
                    patch("os.fstat", return_value=Path(__file__).stat()):
                refusal(op, target, release, "agent-changed", *args)
        for op, target, args in (("agent-rollback", "change_agent", []), ("delete-retained", "delete_managed", []),
                                 ("portable-restore", "restore_saved", [owner, "--backup", "b"*32])):
            refusal(op, target, docker.ImageMissing(secret), "agent-missing", *args)
        for op in ("portable-create", "portable-create-export"):
            refusal(op, "portable_backup", service.managed_backup.rejected(secret), "portable-creation")
            refusal(op, "portable_backup", docker.RuntimeRefused(secret), "docker-operation")
        refusal("install", "install", ValueError(secret), "protected-service", owner)

    def test_clean_inspection_missing_image_suggests_explicit_restore_without_pulling(self):
        packed = self.portable_source()
        with (patch.object(service, "verify_absence"), patch.object(agent_release, "discover", return_value=agent_candidate()),
              patch.object(docker, "inspect", side_effect=docker.ImageMissing("missing")),
              self.assertRaises(protected_engine.EngineRefused) as stopped):
            service.restore_input(self.state, io.BytesIO(packed), len(packed), inspect_only=True)
        self.assertEqual(stopped.exception.code, "restore-preparation")
        self.assertIn("Restore from ZIP", protected_engine.FAILURES[stopped.exception.code])
        self.engine.assert_not_called()

    def test_restore_checks_encrypted_summary_and_review_before_docker(self):
        packed = self.portable_source()
        summary = service.backup_envelope.read_summary(io.BytesIO(packed))
        with zipfile.ZipFile(io.BytesIO(packed)) as source:
            self.assertEqual(source.namelist(), ["about.json", "data.zip.gpg"])
            encrypted = source.read("data.zip.gpg")

        def zip_bytes(entries):
            output = io.BytesIO()
            with zipfile.ZipFile(output, "w") as target:
                for name, member in entries:
                    target.writestr(name, member)
            return output.getvalue()

        about = ("about.json", json.dumps(summary))
        data = ("data.zip.gpg", encrypted)
        tampered = zip_bytes([("about.json", json.dumps({**summary, "owner": "changed"})), data])
        damaged = zip_bytes([about, (data[0], encrypted[:-1] + bytes([encrypted[-1] ^ 1]))])
        truncated = zip_bytes([about, (data[0], encrypted[:-1])])
        invalid = [tampered, damaged, truncated, zip_bytes([data]), zip_bytes([about, data, ("extra", "item")]),
                   zip_bytes([(about[0], " " * (service.backup_envelope.SUMMARY_LIMIT + 1)), data]),
                   zip_bytes([(about[0], json.dumps({**summary, "format": 3})), data])]
        with patch.object(docker, "verify_daemon") as daemon:
            with self.assertRaises(service.managed_backup.BackupRejected) as error:
                service.restore_input(self.state, io.BytesIO(damaged), len(damaged))
            self.assertEqual(error.exception.code, "archive-rejected")
            for data, evidence in ((packed, {"reviewed_digest": "0" * 64}),
                                   (packed, {"summary_reference": "0" * 64}),
                                   *((entry, {}) for entry in invalid)):
                with self.subTest(size=len(data), evidence=evidence), self.assertRaises((ValueError, protected_engine.EngineRefused)):
                    service.restore_input(self.state, io.BytesIO(data), len(data), **evidence)
            with self.assertRaises(ValueError):
                service.restore_input(self.state, io.BytesIO(packed), len(packed),
                                      key={**self.backup_key, "key": "0" * 64})
            daemon.assert_not_called()
            self.engine.assert_not_called()
            self.assertFalse((service.STATE / service.DATA_JOURNAL).exists())

    def recorded_destination(self):
        agent = agent_candidate()
        service.STATE.mkdir(mode=0o700)
        self.config = dict(owner=os.getuid(), installation="a"*32, key="fixture", agent=agent,
                           format=protected_engine.INSTALLATION_FORMAT)
        service.managed_guard.durable_record(service.CONFIG, self.config)
        service.RETAINED.touch()
        self.retention = self.enterContext(patch.object(service, "retention_record"))
        self.kept = self.enterContext(patch.object(service, "verify_kept"))
        self.removed = self.enterContext(patch.object(service, "verify_removed"))
        self.enterContext(patch.object(service, "containers_present", return_value={}))
        self.networks = self.enterContext(patch.object(service, "managed_networks", return_value={}))
        self.enterContext(patch.object(agent_release, "discover", side_effect=AssertionError("new target")))
        self.review = self.enterContext(patch.object(service, "restore_locked", side_effect=PermissionError("Fixture stopped before apply")))
        volumes = {area: self.root / area for area in docker.VOLUMES}
        for directory in volumes.values():
            directory.mkdir()
        self.enterContext(patch.object(docker.ManagedDocker, "volume", side_effect=lambda _, area: volumes[area]))
        self.pulls = []
        self.image_present = False

        def target():
            return agent["image"] if "agent" in self.config else agent_release.IMAGE + "@sha256:" + "a" * 64

        def inspect(kind, name):
            self.assertEqual((kind, name), ("image", target()))
            if not self.image_present:
                raise docker.ImageMissing("missing")
            return dict(Id=agent["configDigest"], RepoDigests=[name], Os="linux",
                        Architecture=agent["platform"].split("/")[1], RootFS={"Layers": ["layer"]})

        def engine(*args, **kwargs):
            if args[:2] == ("image", "pull"):
                self.assertEqual(args[2], target())
                self.pulls.append(args[2])
                self.image_present = True
                return b""
            self.assertEqual(args[:4], ("run", "--rm", "--pull", "never"))
            self.assertIn(target(), args)
            if not self.image_present:
                raise docker.RuntimeRefused("Cannot run the missing image")
            return json.dumps([False]*len(json.loads(kwargs["payload"]))).encode()

        self.enterContext(patch.object(docker, "inspect", side_effect=inspect))
        self.engine.side_effect = engine
        return agent

    def test_recorded_reinstall_transfers(self):
        agent = self.recorded_destination()
        volumes = {k: [1] for k in docker.VOLUMES}
        self.snapshot.return_value = {**self.config, "volumes": volumes, "image": agent["configDigest"]}
        with (patch.object(service, "begin_reuse") as reuse,
              patch.object(service, "completed_purge_reference", return_value="reviewed"),
              patch.object(service, "begin_reinstall") as begin,
              patch.object(service, "restore_reinstall")):
            for mode, choice in (("keep", "reuse"), ("backups-only", "fresh")):
                for local in ("absent", "present", "unknown"):
                    with self.subTest(mode=mode, choice=choice, local=local):
                        service.RETAINED.touch()
                        self.retention.return_value = dict(schema=2, mode=mode, boundary={"volumes": volumes},
                                                           reinstall={"volumes": {}, "transaction": None})
                        self.pulls.clear()
                        self.image_present = local == "present"
                        def reinstall():
                            if mode == "backups-only":
                                service.install(self.state, after_purge=True)
                            else:
                                service.install(self.state, reinstall=True, choice=choice, reviewed="reviewed")

                        if local == "unknown":
                            with (patch.object(docker, "inspect", side_effect=docker.RuntimeRefused("offline")),
                                  self.assertRaises(protected_engine.EngineRefused)):
                                reinstall()
                        else:
                            reinstall()
                            self.assertEqual(self.snapshot.call_args.args[0].identity, agent)
                            if mode == "keep":
                                self.assertEqual(reuse.call_args.args[-1], "reviewed")
                            else:
                                self.assertEqual(begin.call_args.args[-2:], (choice, "reviewed"))
                        self.assertEqual(self.pulls, [agent["image"]] if local == "absent" else [])
                        self.assertEqual(service.owner_configuration(), self.config)
            for retired in ("delete", "backup"):
                service.RETAINED.touch()
                self.retention.return_value = dict(schema=2, mode=retired, boundary={"volumes": volumes})
                self.pulls.clear()
                with self.assertRaises(protected_engine.EngineRefused) as refusal:
                    service.install(self.state, reinstall=True, choice="fresh", reviewed="reviewed")
                self.assertEqual(refusal.exception.code, "installation-format")
                self.assertFalse(self.pulls)

    def saved_portable(self, packed, source, *, corrupt=False):
        backup = service.managed_backup
        target = backup.reserve_archive(service.STATE, "portable")
        summary = service.backup_envelope.read_summary(io.BytesIO(packed))
        target.update(name=target["name"].replace(target["id"], summary["id"]), id=summary["id"])
        if corrupt:
            packed = packed[:-10]
        path, receipt, _ = backup.archive_paths(service.STATE, target)
        path.write_bytes(packed)
        path.chmod(0o600)
        with path.open("rb") as stream:
            fd = stream.fileno()
            record = dict(target, size=len(packed), format=4, runtime=source, installation=self.config["installation"], summary=summary,
                          owner=os.getuid(), digest=backup.file_digest(fd), file=backup.file_identity(fd))
        service.managed_guard.durable_record(receipt, record)
        return target["id"], path

    def test_portable_reader_failure_is_distinct_from_damaged_zip(self):
        agent = self.recorded_destination()
        self.retention.return_value = dict(mode="keep", phase="kept")
        source = agent["image"].replace("c"*64, "b"*64)
        packed = self.portable_source(source)
        good, _ = self.saved_portable(packed, source)
        damaged, _ = self.saved_portable(self.portable_source(source), source, corrupt=True)

        def check(saved, inspect, *, corrupt=False):
            if saved:
                return service.restore_saved(self.state, damaged if corrupt else good, inspect_only=inspect)
            data = packed[:-10] if corrupt else packed
            service.restore_input(self.state, io.BytesIO(data), len(data), inspect_only=inspect)

        for saved in (False, True):
            service.RETAINED.touch()
            for destination in ("inspect", "kept", "installed"):
                inspect = destination == "inspect"
                if destination == "installed":
                    service.RETAINED.unlink()
                with self.subTest(destination=destination, saved=saved):
                    self.image_present = True
                    with patch.object(docker, "run_engine", side_effect=docker.RuntimeRefused("offline")) as run:
                        with self.assertRaisesRegex(docker.RuntimeRefused, "offline"):
                            check(saved, inspect)
                        self.assertEqual(run.call_args.args[:4], ("run", "--rm", "--pull", "never"))
                    with self.assertRaises(service.managed_backup.BackupRejected) as bad:
                        check(saved, inspect, corrupt=True)
                    self.assertEqual(bad.exception.code, "archive-rejected")
                    self.review.assert_not_called()

                with self.subTest(missing=destination, saved=saved):
                    self.image_present = False
                    self.pulls.clear()
                    if destination == "kept":
                        with self.assertRaisesRegex(PermissionError, "Fixture stopped before apply"):
                            check(saved, inspect)
                        self.assertEqual(self.pulls, [agent["image"]])
                        self.review.assert_called_once()
                        self.review.reset_mock()
                    else:
                        with self.assertRaises(docker.ImageMissing):
                            check(saved, inspect)
                        self.assertEqual(self.pulls, [])
                        self.review.assert_not_called()
                    self.assertFalse((service.STATE / service.DATA_JOURNAL).exists())
                    self.assertEqual(service.owner_configuration(), self.config)
                    self.writes.assert_not_called()

    def test_retained_restore_prepares_before_classifying_only_for_verified_destinations(self):
        agent = self.recorded_destination()
        source = agent["image"].replace("c"*64, "b"*64)
        packed = self.portable_source(source)
        identifier, path = self.saved_portable(packed, source)

        def restore(saved=False, inspect=False):
            if saved:
                return service.restore_saved(self.state, identifier, inspect_only=inspect)
            service.restore_input(self.state, io.BytesIO(packed), len(packed), inspect_only=inspect)

        for mode, origin in (("keep", "kept"), ("backups-only", "backups-only")):
            self.retention.return_value = dict(mode=mode, phase=origin)
            for saved in (False, True):
                for present in (True, False):
                    with self.subTest(mode=mode, saved=saved, present=present):
                        self.image_present = present
                        self.pulls.clear()
                        self.review.reset_mock()
                        with self.assertRaisesRegex(PermissionError, "Fixture stopped before apply"):
                            restore(saved)
                        self.assertEqual(self.pulls, [] if present else [agent["image"]])
                        self.review.assert_called_once()
                        self.assertIsNone(self.review.call_args.kwargs["clean_runtime"])
                        self.assertFalse((service.STATE / service.DATA_JOURNAL).exists())
                        self.assertEqual(service.owner_configuration(), self.config)

        self.review.reset_mock()
        self.image_present = False
        self.pulls.clear()
        for saved in (False, True):
            with self.assertRaises(docker.ImageMissing):
                restore(saved, inspect=True)
            with (patch.dict(os.environ, SUDO_UID=str(os.getuid()+1)),
                  self.assertRaises((PermissionError, service.backup_envelope.BackupKeyError))):
                restore(saved)
            with patch.object(docker, "inspect", side_effect=docker.RuntimeRefused("offline")), self.assertRaises(docker.RuntimeRefused):
                restore(saved)
            self.removed.side_effect = PermissionError("changed retention")
            with self.assertRaisesRegex(PermissionError, "changed retention"):
                restore(saved)
            self.removed.side_effect = None
            self.networks.return_value = {docker.CLOUD_NETWORK: "conflict"}
            with self.assertRaises(protected_engine.EngineRefused):
                restore(saved)
            self.networks.return_value = {}
            journal = service.STATE / service.DATA_JOURNAL
            service.managed_guard.durable_record(journal, {"operation": "deletion"})
            with self.assertRaises(PermissionError):
                restore(saved)
            pending = dict(operation=service.PORTABLE_OPERATION, phase="preparing", owner=os.getuid(),
                           package=service.managed_guard.reference(service.digests(service.payload())),
                           installation=self.config["installation"], ownerState=service.managed_backup.identity(self.state),
                           source=service.managed_backup.portable_record(service.STATE, identifier)[1]["digest"],
                           origin="backups-only", review=service.removal_reference(self.retention.return_value))
            for changed in (dict(source="0"*64), dict(review="0"*64), dict(origin="installed")):
                service.managed_guard.durable_record(journal, {**pending, **changed})
                with self.assertRaises(protected_engine.EngineRefused):
                    restore(saved)
            journal.unlink()
            with patch.object(docker, "run_engine", side_effect=docker.RuntimeRefused("registry")) as run:
                with self.assertRaises(protected_engine.EngineRefused) as failure:
                    restore(saved)
                self.assertEqual(failure.exception.code, "docker-pull")
                self.assertEqual(run.call_args.args, ("image", "pull", agent["image"]))
                self.assertFalse(journal.exists())
        path.write_bytes(b"changed")
        with self.assertRaises(service.managed_backup.BackupRejected):
            restore(True)
        service.RETAINED.unlink()
        with self.assertRaises(docker.ImageMissing):
            restore()
        self.assertEqual(self.pulls, [])
        self.review.assert_not_called()
        self.assertEqual(service.owner_configuration(), self.config)
        self.writes.assert_not_called()

    def test_clean_restore_classifies_and_installs_only_the_reviewed_image(self):
        agent = agent_candidate()
        source = agent["image"].replace("c" * 64, "b" * 64)
        image = {"Id": agent["configDigest"], "Os": "linux", "Architecture": agent["platform"].split("/")[1],
                 "RepoDigests": [agent["image"]], "RootFS": {"Layers": ["layer"]}}
        cold = False
        roots = {}
        for area in docker.VOLUMES:
            roots[area] = self.root / area
            roots[area].mkdir()

        def engine(*args, **kwargs):
            nonlocal cold
            if args[:2] == ("image", "pull"):
                self.assertEqual(args[2], agent["image"])
                cold = False
            if args[0] == "run":
                self.assertIn(agent["image"], args)
                return b"[false]"
            return b""

        def inspect_image(kind, name):
            self.assertEqual((kind, name), ("image", agent["image"]))
            if cold:
                raise docker.ImageMissing("Fixture image absent")
            return image

        with (patch.object(agent_release, "discover", return_value=agent) as discover,
              patch.object(docker, "inspect", side_effect=inspect_image),
              patch.object(docker.ManagedDocker, "volume", side_effect=lambda root, area: roots[area]),
              patch.object(docker.ManagedDocker, "volume_gone", return_value=False),
              patch("builtins.input", side_effect=AssertionError("Unexpected terminal approval")) as approve,
              patch.object(service, "run_portable_handoff", side_effect=InterruptedError)):
            self.engine.side_effect = engine
            # A different ZIP is refused before doing any work. A cold store uses the reviewed release.
            packed = self.portable_source()
            with self.assertRaises(protected_engine.EngineRefused):
                service.restore_input(self.state, io.BytesIO(packed), len(packed), reviewed_digest="0"*64)
            self.assertFalse(service.CONFIG.exists())
            self.assertFalse((service.STATE / service.DATA_JOURNAL).exists())
            self.assertFalse(any(call.args[:2] == ("image", "pull") for call in self.engine.call_args_list))

            packed = self.portable_source(source)
            cold = True
            with patch.object(service, "install", side_effect=InterruptedError):
                with self.assertRaises(InterruptedError):
                    service.restore_input(self.state, io.BytesIO(packed), len(packed))
            self.assertFalse(service.CONFIG.exists())
            self.assertEqual(json.loads((service.STATE / service.DATA_JOURNAL).read_text())["phase"], "preparing")
            discover.side_effect = AssertionError("Resume uses the protected receipt")
            self.snapshot.return_value = {"owner": os.getuid(), "image": image["Id"], "agent": agent}
            self.snapshot.side_effect = lambda *_: {
                **self.snapshot.return_value, "installation": json.loads(service.CONFIG.read_text())["installation"]}
            last_area = next(reversed(roots))

            def prepare(*, created, remember, prepared_area, **options):
                journal = service.STATE / service.DATA_JOURNAL
                for area, path in roots.items():
                    if area not in created:
                        remember(area, None)
                        remember(area, service.managed_backup.identity(path))
                        extra = path / "during-install"
                        if area == last_area:
                            extra.write_text(area)
                        prepared_area(area, path)
                        self.assertIn(area, service.managed_guard.private_record(journal)["emptyAreas"])
                        if area != last_area:
                            extra.write_text(area)

            self.prepare.side_effect = prepare
            reference = service.inspect_records()["reference"]
            with self.assertRaises(protected_engine.EngineRefused):
                service.restore_input(self.state, io.BytesIO(packed), len(packed))
            with self.assertRaises(protected_engine.EngineRefused) as added:
                service.restore_input(self.state, io.BytesIO(packed), len(packed), recovery_reference=reference)
            self.assertEqual(added.exception.code, "restore-files-changed")
            journal = service.STATE / service.DATA_JOURNAL
            self.assertEqual(json.loads(journal.read_text())["phase"], "preparing")
            report = service.inspect_records()
            self.assertEqual({item["area"]: item["file"] for item in report["restoreIssues"]},
                             dict.fromkeys(roots, "during-install"))
            self.assertNotIn(b"during-install", journal.read_bytes())
            for area, path in roots.items():
                self.assertEqual((path / "during-install").read_text(), area)
                (path / "during-install").unlink()
            with self.assertRaises(protected_engine.EngineRefused) as stale:
                service.restore_input(self.state, io.BytesIO(packed), len(packed), recovery_reference=report["reference"])
            self.assertEqual(stale.exception.code, "recovery-changed")
            reference = service.inspect_records()["reference"]
            with self.assertRaises(InterruptedError):
                service.restore_input(self.state, io.BytesIO(packed), len(packed), recovery_reference=reference)
            self.assertEqual(json.loads(service.CONFIG.read_text())["agent"], agent)
            record = json.loads(journal.read_text())
            self.assertEqual(record["phase"], "prepared")
            self.assertEqual(record["agent"], agent)
            self.assertEqual(sum(call.args[:2] == ("image", "pull") for call in self.engine.call_args_list), 1)

            discover.reset_mock()
            approve.reset_mock()
            _, runtime = service.owner_runtime()
            reference = service.portable_recovery_reference(record, runtime)
            for area, path in roots.items():
                with self.subTest(area=area):
                    extra = path / "new-file"
                    extra.write_text("private")
                    with self.assertRaises(protected_engine.EngineRefused) as stale:
                        service.restore_input(self.state, io.BytesIO(packed), len(packed), recovery_reference=reference)
                    self.assertEqual(stale.exception.code, "recovery-changed")
                    changed = service.portable_recovery_reference(record, runtime)
                    issues, keepable = service.portable_recovery_issues(record, runtime)
                    self.assertFalse(keepable)
                    self.assertEqual([(issue["area"], issue["file"]) for issue in issues], [(area, "new-file")])
                    with self.assertRaises(protected_engine.EngineRefused) as retained:
                        service.restore_input(self.state, io.BytesIO(packed), len(packed), recovery_reference=changed)
                    self.assertEqual(retained.exception.code, "restore-files-changed")
                    self.assertEqual(extra.read_text(), "private")
                    self.assertNotIn(b"new-file", journal.read_bytes())
                    extra.unlink()
                    self.assertEqual(service.portable_recovery_reference(record, runtime), reference)
            with self.assertRaises(InterruptedError):
                service.restore_input(self.state, io.BytesIO(packed), len(packed), recovery_reference=reference)
            with self.assertRaises(protected_engine.EngineRefused):
                other = self.portable_source()
                service.restore_input(self.state, io.BytesIO(other), len(other))
            discover.assert_not_called()
            approve.assert_not_called()
            self.enable.assert_not_called()

    def test_clean_restore_refuses_a_changed_release_even_on_a_local_hit(self):
        packed = self.portable_source()
        agent = agent_candidate()
        image = {"Id": agent["configDigest"], "Os": "linux", "Architecture": agent["platform"].split("/")[1],
                 "RepoDigests": [agent["image"]], "RootFS": {"Layers": ["layer"]}}
        with (patch.object(agent_release, "discover", return_value={**agent, "releaseId": 43}),
              patch("builtins.input", side_effect=AssertionError("Unexpected terminal approval")),
              patch.object(docker, "inspect", return_value=image)):
            with self.assertRaisesRegex(ValueError, "official Agent release changed"):
                service.restore_input(self.state, io.BytesIO(packed), len(packed), agent=agent)
        self.assertTrue(all(call.args[1] == "ls" for call in self.engine.call_args_list))
        self.writes.assert_not_called()

    def check_reviewed_setup_reuses_image(self, store):
        agent = agent_candidate()
        image_id = agent["configDigest"] if store == "classic" else agent["image"].split("@", 1)[1]
        image = {"Id": image_id, "Os": "linux", "Architecture": agent["platform"].split("/")[1],
                 "RepoDigests": [agent["image"]], "RootFS": {"Layers": ["layer"]}}
        with (patch.object(agent_release, "discover", return_value=agent),
              patch.object(docker, "inspect", return_value=image)):
            service.install(self.state, choice="fresh", agent=agent)
        self.assertFalse(any(call.args[:2] == ("image", "pull") for call in self.engine.call_args_list))

    def test_reviewed_setup_reuses_config_id(self):
        self.check_reviewed_setup_reuses_image("classic")

    def test_reviewed_setup_reuses_child_manifest_id(self):
        self.check_reviewed_setup_reuses_image("containerd")

    def test_setup_refuses_unavailable_image_inspection_without_pulling(self):
        agent = agent_candidate()
        with (patch.object(agent_release, "discover", return_value=agent),
              patch.object(docker, "inspect", side_effect=docker.RuntimeRefused("Docker unavailable"))):
            with self.assertRaises(protected_engine.EngineRefused):
                service.install(self.state, choice="fresh", agent=agent)
        self.assertFalse(any(call.args[:2] == ("image", "pull") for call in self.engine.call_args_list))
        self.prepare.assert_not_called()

    def test_owner_change_or_disappearance_never_creates_a_new_install(self):
        ref = self.interrupt()
        config = service.owner_configuration()
        service.CONFIG.write_text(json.dumps(dict(config, installation="a"*32)))
        self.refuse(ref)
        service.CONFIG.unlink()
        self.refuse(ref)
        with self.assertRaisesRegex(protected_engine.EngineRefused, "owner record"):
            service.recovery_records(self.state)

    def test_only_exact_unit_and_absent_boundary(self):
        ref = self.interrupt()
        service.UNIT_PATH.write_text("different")
        self.refuse(ref)
        service.UNIT_PATH.unlink()
        (service.STATE / "boundary.json").symlink_to("missing")
        self.refuse(ref)

    def check_failure(self, code):
        with self.assertRaises(protected_engine.EngineRefused) as refusal:
            service.recovery_records(self.state)
        self.assertEqual(refusal.exception.code, code)

    def test_setup_conflict_or_unavailable(self):
        self.engine.side_effect = lambda kind, *args: docker.VOLUMES["safe"].encode() if kind == "volume" else b""
        self.check_failure("setup-conflict")
        self.engine.side_effect = docker.RuntimeRefused("listing failed")
        self.check_failure("setup-unavailable")
        self.assertFalse(service.CONFIG.exists())
        ref = self.interrupt()
        self.engine.side_effect = lambda kind, *args: docker.CLOUD_NETWORK.encode() if kind == "network" else b""
        network = dict(Driver="other", Scope="local", Labels={docker.LABEL: service.owner_configuration()["installation"]})
        with patch.object(docker, "inspect", return_value=network) as read:
            self.check_failure("setup-conflict")
            self.refuse(ref)
            network.update(Driver="bridge", Containers={"other": {"Name": "independent"}})
            self.check_failure("setup-conflict")
            self.refuse(ref)
            read.side_effect = docker.RuntimeRefused("read failed")
            self.check_failure("setup-unavailable")
            self.refuse(ref)

    def test_foreign_and_unavailable_resources(self):
        ref = self.interrupt()
        for kind, name in (("volume", docker.VOLUMES["safe"]), ("container", docker.ROLES["local"]["name"]),
                           ("network", docker.CLOUD_NETWORK)):
            def listing(*args):
                return name.encode() if args[0] == kind and "--filter" not in args else b""
            self.engine.side_effect = listing
            with self.subTest(kind=kind):
                self.refuse(ref)
        self.engine.side_effect = docker.RuntimeRefused("offline")
        self.refuse(ref)

    def test_installed_interruption_only_matches_role_creation(self):
        import interrupt_install as fixture
        prefix = [b"/usr/bin/docker", b"--host", b"unix:///run/docker.sock"]
        for suffix in ([b"network", b"ls"], [b"network", b"ls", b"--no-trunc"],
                       [b"create", b"--name", b"other"]):
            self.assertFalse(fixture.matches(prefix + suffix, fixture.ROLE_CREATE))
        role = docker.ROLES["cloud"]["name"].encode()
        self.assertTrue(fixture.matches(prefix + [b"create", b"--name", role, b"--label"], fixture.ROLE_CREATE))
        with patch("interrupt_install.subprocess.check_output", return_value=json.dumps(
                dict(detailState="incomplete", footprint="Incomplete", setupReference="a"*64))) as execute:
            self.assertEqual(fixture.inspect_setup(["service", "install", "state"]), "a"*64)
            execute.assert_called_once_with(["service", "inspect-recovery", "state"])

    def empty_volume(self, key):
        volume = self.root / "volumes" / docker.VOLUMES[key] / "_data"
        volume.mkdir(parents=True, mode=0o755)
        real = os.fstat
        def ownership(fd):
            info = real(fd)
            if info.st_ino == volume.stat().st_ino:
                fields = list(info)
                fields[4:6] = [0, 0]
                return os.stat_result(fields)
            return info
        self.enterContext(patch.object(os, "fstat", ownership))
        return volume

    def test_owned_subset_and_replacement(self):
        ref = self.interrupt()
        volume = self.empty_volume("safe")
        self.engine.side_effect = lambda *args: docker.VOLUMES["safe"].encode() if args[0] == "volume" else b""
        with patch.object(docker.ManagedDocker, "volume_inventory", return_value={"safe": [1, 2]}) as stores:
            self.refuse(ref)
            subset = service.recovery_records(self.state)["setupReference"]
            volume.chmod(0o777)
            self.refuse(subset)
            volume.chmod(0o755)
            stores.return_value = {"safe": [1, 3]}
            self.refuse(subset)
        self.engine.side_effect = None
        self.refuse(subset)

    def test_complete_owned_set_and_failed_identity_check(self):
        empty = self.interrupt()
        for key in docker.VOLUMES:
            self.empty_volume(key)
        listings = {"volume": list(docker.VOLUMES.values()), "network": [docker.CLOUD_NETWORK],
                    "container": [spec["name"] for spec in docker.ROLES.values()]}
        self.engine.side_effect = lambda kind, *args: "\n".join(listings[kind]).encode()
        with patch.multiple(docker.ManagedDocker, volume_inventory=lambda *args: docker.VOLUMES,
                            image=lambda *_: "image", holders=lambda *_: dict.fromkeys(docker.ROLES),
                            role=lambda _, role, image: {"State": {"Running": False}, "Id": role}), \
                patch.object(docker.ManagedDocker, "network", return_value="owned") as network:
            self.refuse(empty)
            full = service.recovery_records(self.state)["setupReference"]
            network.return_value = "replaced"
            self.refuse(full, "recovery-changed")
            network.side_effect = docker.RuntimeRefused("unavailable")
            self.refuse(full)
