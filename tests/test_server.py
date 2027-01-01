import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import mock_open, patch

from hcm import desktop_client as desk, privilege as priv
from hcm.server import LocalServer


def reviewed_agent():
    from hcm import agent_release

    return dict(version="1.2.3", commit="a"*40, tagObject="b"*40, releaseId=42,
                platform=agent_release.host_platform(), tag="rc.1-v1.2.3",
                image=agent_release.IMAGE + "@sha256:" + "c"*64,
                indexDigest="sha256:" + "d"*64, configDigest="sha256:" + "e"*64)


class SetupEvidenceTest(unittest.TestCase):
    def test_native_terminal_checks_display_and_uses_the_fixed_guard(self):
        from hcm import server

        home = Path("/home/fixture")
        backend = SimpleNamespace(desktop_tls=object(), platform="WSL2 Ubuntu",
                                  workspace=SimpleNamespace(home=home))
        with patch.object(Path, "is_dir", return_value=False):
            with self.assertRaisesRegex(ValueError, "WSLg"):
                server.privileged_terminal(backend)
        with patch.object(Path, "is_dir", return_value=True), patch.dict(os.environ, clear=True):
            with self.assertRaisesRegex(ValueError, "X display"):
                server.privileged_terminal(backend)
            with patch.dict(os.environ, DISPLAY=":0"), patch.object(os, "access", return_value=False):
                with self.assertRaisesRegex(ValueError, "install xterm"):
                    server.privileged_terminal(backend)
            with patch.dict(os.environ, DISPLAY=":0"), patch.object(os, "access", return_value=True):
                terminal = server.privileged_terminal(backend)
        state = home / ".local/state/hermes-config-manager"
        command = server.lifecycle_command(backend, state, "a" * 64, terminal)
        self.assertEqual(command[:7], ["/usr/bin/xterm", "-T", "Hermes Container Manager", "-e",
                                      str(home / ".local/state/hcm-package/hcm-package-guard"), "--private", "--"])
        self.assertEqual(command[-2:], [str(state), "a" * 64])

    def test_discovery_distinguishes_inaccessible_from_missing(self):
        from hcm import inventory, managed_service, server
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            app = SimpleNamespace(workspace=SimpleNamespace(state=state), popup=None)
            (state / "managed-update.json").touch()
            with patch.object(inventory.discovery, "query", side_effect=["private-id", None, ""]) as query:
                evidence = inventory.setup_evidence(state)
            self.assertEqual(evidence["update marker"], "present")
            self.assertEqual(evidence["retention marker"], "missing")
            self.assertEqual(evidence["HCM-labeled Docker containers"], "present")
            self.assertEqual(evidence["HCM-labeled Docker volumes"], "unknown")
            self.assertEqual(evidence["HCM-labeled Docker networks"], "missing")
            self.assertNotIn("private-id", str(evidence))
            self.assertTrue(all(call.args[0][0] == "/usr/bin/docker" for call in query.call_args_list))
            (state / "managed-update.json").unlink()
            with patch.object(managed_service, "STATE", state / "blocked"), \
                    patch.object(Path, "lstat", side_effect=[FileNotFoundError, FileNotFoundError, PermissionError]):
                self.assertEqual(server.setup_decision(app, "Missing"), {"mode": "check"})


class LocalSessionTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.server = LocalServer(self.home, self.home / "state", "Ubuntu test")
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, path, method="GET", body=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port)
        self.addCleanup(connection.close)
        if body is not None:
            headers["Content-Type"] = "application/json"
        connection.request(method, path, None if body is None else json.dumps(body), headers)
        response = connection.getresponse()
        return response.status, json.loads(response.read())

    def test_native_review_revocation_and_expiry(self):
        app = self.server
        app.native_connections = 1
        for family in ("managed", "docker", "prerequisite", "maintenance", "workflow",
                       "desktop", "desktop-cleanup", "service"):
            with self.subTest(family=family):
                app.managed_deadline = app.startup_deadline = time.monotonic() + 60
                app.plans[family] = ("fresh", {"steps": []}, app.managed_deadline)
                self.assertFalse(app.cancel_plan(family, "old"))
                with self.assertRaises(ValueError):
                    app.prepare_native_quit(commit=False)
                self.assertTrue(app.cancel_plan(family, "fresh"))
                app.prepare_native_quit(commit=False)
                app.managed_deadline = app.startup_deadline = 0
                app.plans[family] = ("expired", {"steps": []}, 0)
                app.prepare_native_quit(commit=False)
                self.assertFalse(app.plans)

    def test_restart_between_staging_and_native_publication_blocks_both_exit_paths(self):
        from test_privilege import CombinedBackupTest
        from hcm.discovery import pending_operations

        state = self.server.workspace.state
        code = "3"*64
        record = state / f"privilege-{code}.json"
        claim = state / f"claim-{code}"
        claim.touch(mode=0o600)
        claim.write_text("12345678-1234-4234-8234-123456789abc")
        receipt = CombinedBackupTest.receipt
        priv.remember_backup(state, receipt)
        staged = dict(status="verified", nativeExport="4"*64, completed=["create"],
                      portable=dict(receipt, exported=False))
        priv.write_record(record, staged, durable=True)
        with LocalServer(self.server.workspace.home, state, "Native Ubuntu") as reopened:
            reopened.native_connections = 1
            for commit in (False, True):
                with self.assertRaises(ValueError):
                    reopened.prepare_native_quit(commit=commit)
            self.assertTrue(pending_operations(state))
            with patch("hcm.server.inventory.managed_installation", return_value="Installed"), patch(
                    "hcm.server.workflow_status", return_value={"reference": "3"*64}):
                reopened.reconcile_interruptions()
            saved = json.loads(record.read_text())
            self.assertEqual(saved["status"], "interrupted")
            self.assertEqual(saved["previousStatus"], "verified")
            self.assertEqual(saved["portable"], staged["portable"])
            self.assertFalse(pending_operations(state))
            reopened.prepare_native_quit(commit=False)
            priv.write_record(record, dict(staged, portable=dict(receipt, exported=True)))
            reopened.prepare_native_quit(commit=False)

    def test_export_interruption_requires_matching_retained_receipt(self):
        from test_privilege import CombinedBackupTest

        app = self.server
        state = app.workspace.state
        code = "1"*64
        record = state / f"privilege-{code}.json"
        claim = state / f"claim-{code}"
        claim.touch(mode=0o600)
        claim.write_text("12345678-1234-4234-8234-123456789abc")
        receipt = CombinedBackupTest.receipt
        priv.remember_backup(state, receipt)
        pending = dict(status="uncertain", nativeExport="2"*64, completed=["create"])
        app.native_connections = 1
        with patch("hcm.server.inventory.managed_installation", return_value="Installed"), patch(
                "hcm.server.workflow_status", return_value={"reference":"3"*64}):
            for mismatch in ({"size":0}, {"size":receipt["size"]+1}, {"digest":"4"*64}, {"id":"5"*32}):
                item = dict(receipt, exported=False, **mismatch)
                priv.write_record(record, dict(pending, portable=item))
                with self.assertRaises(ValueError):
                    app.reconcile_interruptions()
                with self.assertRaises(ValueError):
                    app.prepare_native_quit(commit=False)
                self.assertEqual(json.loads(record.read_text())["status"], "uncertain")
            item = dict(receipt, exported=False)
            priv.write_record(record, dict(pending, portable=item))
            with patch.object(priv, "sync_record_directory", side_effect=[OSError("sync failed"), None]):
                with self.assertRaises(OSError):
                    app.reconcile_interruptions()
            self.assertEqual(json.loads(record.read_text())["status"], "uncertain")
            app.reconcile_interruptions()
            saved = json.loads(record.read_text())
            self.assertEqual(saved["status"], "interrupted")
            self.assertEqual(saved["previousStatus"], "uncertain")
            self.assertEqual(saved["completed"], ["create"])
            self.assertEqual(saved["portable"], item)
            app.prepare_native_quit(commit=False)

    def test_rescan_settles_every_kind_of_reference_and_record(self):
        from hcm import managed_service
        from hcm.managed_guard import reference

        app = self.server
        app.native_connections = 1
        state = app.workspace.state
        boundary = {"installation": "1"*32, "roles": {"local": "2"*64, "cloud": "3"*64}}
        kinds = {"dispatch": reference([boundary, "local", ["default"], "runs"]),
                 "portable-create": reference(["uninstall", boundary, "worker"]),
                 "assign-servers": managed_service.assignment_reference(boundary, None, os.getuid(), [], None),
                 "update": managed_service.service_update_reference(boundary, "runs"),
                 "recheck": reference(boundary), "inspect-storage": None}
        self.assertEqual(len(set(kinds.values())), len(kinds))
        records = []

        def review(operation, ref, claimed):
            plan = {"kind": "managed", "operation": operation, "nonce": str(claimed), **({"reference": ref} if ref else {})}
            code = priv.code_for(plan)
            records.append(state / f"privilege-{code}.json")
            priv.write_record(records[-1], {"status": "pending", "plan": plan})
            if claimed:
                claim = state / ("claim-" + code)
                claim.touch(mode=0o600)
                claim.write_text("12345678-1234-4234-8234-123456789abc")

        other = [state / (name + ".json") for name in
                 ("desktop-"+"a"*64, "service-"+"b"*64, "vendor-"+"c"*64, "agent-operation-"+"d"*64,
                  "model-operation-"+"e"*64, "workflow-"+"f"*64, "workflow-step-"+"1"*32)]
        saved = lambda paths: {json.loads(path.read_text())["status"] for path in paths}

        def blocked():
            for commit in (False, True):
                with self.assertRaises(ValueError):
                    app.prepare_native_quit(commit=commit)

        healthy = patch("hcm.server.workflow_status", return_value={"reference": reference(boundary)})
        review("uninstall-update", "4"*64, True)
        with patch("hcm.server.inventory.managed_installation", return_value="Incomplete"), self.assertRaises(ValueError):
            app.reconcile_interruptions()
        with patch("hcm.server.inventory.managed_installation", return_value="Installed"):
            with patch("hcm.server.workflow_status", side_effect=ValueError("unhealthy")), self.assertRaises(ValueError):
                app.reconcile_interruptions()
            with healthy, priv.writer_gate(state), self.assertRaises(BlockingIOError):
                app.reconcile_interruptions()
            self.assertEqual(saved(records), {"pending"})
            blocked()
            for operation, ref in kinds.items():
                for claimed in (False, True):
                    review(operation, ref, claimed)
            for path in other:
                priv.write_record(path, {"status": "pending", "message": "Running."})
            with healthy, self.assertRaisesRegex(ValueError, "reboot"):
                app.reconcile_interruptions()
            # Reviews are settled by their claims. Other records need a restart.
            self.assertEqual(saved(records), {"interrupted"})
            self.assertEqual(saved(other), {"pending"})
            blocked()
            with healthy, patch.object(Path, "read_text", return_value="a"*36):
                app.reconcile_interruptions()
        self.assertEqual(saved(records + other), {"interrupted"})
        app.prepare_native_quit(commit=False)
        app.prepare_native_quit()

    def test_refused_rescan_leaves_a_never_started_review_unclaimed(self):
        app = self.server
        app.native_connections = 1
        state = app.workspace.state
        installed = patch("hcm.server.inventory.managed_installation", return_value="Installed")
        healthy = patch("hcm.server.workflow_status", return_value={})
        for name, refusal in (
                ("unhealthy", patch("hcm.server.workflow_status", side_effect=ValueError("unhealthy"))),
                ("incomplete", patch("hcm.server.inventory.managed_installation", return_value="Incomplete"))):
            with self.subTest(name=name), installed, healthy:
                plan = {"kind": "managed", "operation": "dispatch", "nonce": name}
                code = priv.code_for(plan)
                path, claim = state / f"privilege-{code}.json", state / ("claim-" + code)
                priv.write_record(path, {"status": "pending", "plan": plan})
                with refusal, self.assertRaises(ValueError):
                    app.reconcile_interruptions()
                self.assertFalse(claim.exists())
                self.assertEqual(json.loads(path.read_text()), {"status": "pending", "plan": plan})
                with self.assertRaises(ValueError):
                    app.prepare_native_quit(commit=False)
                # Once healthy, the same Ubuntu session settles it.
                app.reconcile_interruptions()
                settled = path.read_bytes()
                self.assertEqual(json.loads(settled)["status"], "interrupted")
                self.assertIn("Outcome unknown", json.loads(settled)["message"])
                self.assertTrue(claim.exists())
                app.reconcile_interruptions()
                with (patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True),
                      patch("hcm.privilege.open", mock_open(), create=True),
                      patch.object(priv, "current_plan") as proceed):
                    self.assertEqual(priv.run(state, code), 1)
                proceed.assert_not_called()
                self.assertEqual(path.read_bytes(), settled)
                app.prepare_native_quit(commit=False)

    def test_rescan_needs_desktop_locks_only_for_a_stranded_record(self):
        from hcm.desktop_client import DesktopBusy, desktop_lock

        app = self.server
        state = app.workspace.state
        priv.write_record(state / ("desktop-"+"a"*64+".json"), {"status": "verified"})
        plan = {"kind": "docker", "nonce": "stranded"}
        path = state / f"privilege-{priv.code_for(plan)}.json"
        for role in ("local", "cloud"):
            with desktop_lock(state, role):
                app.reconcile_interruptions()
        priv.write_record(path, {"status": "pending", "plan": plan})
        for role in ("local", "cloud"):
            with desktop_lock(state, role), self.assertRaisesRegex(DesktopBusy, role.title()):
                app.reconcile_interruptions()
            self.assertEqual(json.loads(path.read_text())["status"], "pending")
        app.reconcile_interruptions()
        self.assertEqual(json.loads(path.read_text())["status"], "interrupted")

    def test_rescan_excludes_writers_and_seals_delayed_review(self):
        app = self.server
        app.native_connections = 1
        state = app.workspace.state
        plan = {"kind": "docker", "nonce": "unused"}
        code = priv.code_for(plan)
        path = state / f"privilege-{code}.json"
        priv.write_record(path, {"status": "pending", "plan": plan})
        with priv.writer_gate(state), self.assertRaises(BlockingIOError):
            app.reconcile_interruptions()
        with self.assertRaises(ValueError):
            app.prepare_native_quit(commit=False)
        with patch("hcm.server.write_record", side_effect=OSError("sync failed")), self.assertRaises(OSError):
            app.reconcile_interruptions()
        with self.assertRaises(ValueError):
            app.prepare_native_quit(commit=False)
        with self.assertRaises(ValueError):
            app.reconcile_interruptions()
        with patch.object(Path, "read_text", return_value="a"*36):
            app.reconcile_interruptions()
        self.assertTrue((state / ("claim-" + code)).exists())
        self.assertEqual(json.loads(path.read_text())["status"], "interrupted")
        app.prepare_native_quit(commit=False)
        app.workflow = state / ("workflow-" + "a"*64 + ".json")
        priv.write_record(app.workflow, {"status": "pending", "operation": "setup"})
        with self.assertRaisesRegex(ValueError, "reboot"):
            app.reconcile_interruptions()
        with self.assertRaises(ValueError):
            app.prepare_native_quit(commit=False)
        with patch.object(Path, "read_text", return_value="a"*36):
            app.reconcile_interruptions()
        app.prepare_native_quit(commit=False)

    def auth(self, **extra):
        return {"X-HCM-Token": self.server.token, **extra}

    @staticmethod
    def release(v, bs):
        architecture = "arm64" if os.uname().machine == "aarch64" else "x86_64"
        return dict(
            version=v,
            architecture=architecture,
            sha512=base64.b64encode(hashlib.sha512(bs).digest()).decode(),
            size=len(bs),
            url=f"https://{desk.HERMES_ASSETS}/releases/tag/v{v}/HermesBundled-{v}-linux-{architecture}.AppImage",
        )

    def test_stop_refusal_and_gateway_timeout_both_return_conflict(self):
        def stop():
            return self.request("/api/managed/desktop/stop", "POST",
                                dict(environment="cloud", reference="a" * 64), **self.auth())

        with patch("hcm.managed_files.owner_token", return_value="fixture"), \
                patch.object(desk, "open_gateway", side_effect=TimeoutError("private detail")) as gateway:
            with self.server.lock:
                code, reply = stop()
            self.assertEqual(code, 409)
            self.assertIn("Another change is in progress.", reply["error"])
            gateway.assert_not_called()
            code, reply = stop()
            self.assertEqual(code, 409)
            self.assertIn("timed out", reply["error"])
            self.assertNotIn("private detail", reply["error"])
            gateway.assert_called_once()

    def test_grouped_upgrade_consumes_one_review_and_rescans(self):
        from hcm import server
        self.server.app_version = "0.1.0"
        request = lambda action, data: self.request("/api/workflow/" + action, "POST", data, **self.auth())
        package = {"version": "0.1.0"}
        self.enterContext(patch("hcm.application_update.stable_release_metadata", side_effect=AssertionError("HCM is separate")))
        self.enterContext(patch("hcm.inventory.managed_installation", return_value="Installed"))
        version = self.enterContext(patch("hcm.managed_service.service_version", return_value="different"))
        desktop = self.enterContext(patch.object(desk, "installed_package_evidence",
                                   return_value={"version": "1.0.0", "status": "installed"}))
        installed = self.enterContext(patch.object(server, "workflow_status", return_value={
            "reference": "a" * 64, "serviceUpdateReference": "b" * 64}))
        self.enterContext(patch("hcm.agent_release.discover", return_value=reviewed_agent()))
        release = self.enterContext(patch("hcm.versions.linux_desktop_release", side_effect=AssertionError("Desktop is separate")))
        status, plan = request("plan", {"operation": "upgrade"})
        self.assertEqual(status, 200, plan)
        self.assertEqual([step["kind"] for step in plan["steps"]], ["managed"])
        self.assertEqual(plan["steps"][0]["reference"], "b" * 64)
        code = {"code": plan["code"]}
        self.assertEqual(request("cancel", code)[0], 200)
        self.assertEqual(request("apply", code)[0], 409)
        _, plan = request("plan", {"operation": "upgrade"})
        installed.return_value = {"reference": "a" * 64, "serviceUpdateReference": "c" * 64}
        with patch.object(server.subprocess, "Popen") as process:
            self.assertEqual(request("apply", {"code": plan["code"]})[0], 202)
            started = time.monotonic()
            worker = self.server.vendor_job[0]
            worker.join(5)
            self.assertFalse(worker.is_alive(), f"Grouped upgrade review exceeded 5 seconds ({time.monotonic() - started:.2f} seconds elapsed)")
            self.assertEqual(self.request("/api/workflow/result", **self.auth())[1]["status"], "interrupted")
            process.assert_not_called()
        version.return_value = "current"
        desktop.return_value = {"status": "installed", "version": "1.1.0"}
        _, done = request("plan", {"operation": "upgrade"})
        self.assertEqual(done["stage"], "complete")
        self.assertNotIn("code", done)
        self.assertFalse(self.server.plans)
        release.assert_not_called()

    def test_desktop_repair_requires_exact_metadata_for_either_source(self):
        installed = dict(status="installed", version="1.9.0", path="/fixture/old.AppImage")
        with (patch.object(desk, "installed_package_evidence", return_value=installed),
              patch("hcm.versions.linux_desktop_release") as release):
            for source in ({}, {"source": "/fixture/repair.AppImage"}):
                for version in ("1.8.0", "1.9.0", "1.10.0"):
                    with self.subTest(source=source, version=version):
                        release.return_value = self.release(version, b"test")
                        status, reply = self.request("/api/desktop/plan", "POST", dict(operation="repair", **source), **self.auth())
                        if version == installed["version"]:
                            self.assertEqual(status, 200)
                            self.assertEqual(reply["targetVersion"], installed["version"])
                            self.assertEqual(reply["source"], source.get("source"))
                        else:
                            self.assertEqual(status, 409)
                            self.assertIn("exact-version", reply["error"])

    def test_desktop_receipt_recovery_requires_review_and_preserves_bytes(self):
        state = self.server.workspace.state
        directory = state / desk.DESKTOP_PACKAGES
        directory.mkdir(mode=0o700)
        receipt = directory / "current.json"
        receipt.touch(mode=0o600)
        release = self.release("1.2.0", b"fixture")
        for bad in (b"{", b"{}", b""):
            with self.subTest(bad=bad):
                receipt.write_bytes(bad)
                receipt.chmod(0o600)
                status, _ = self.request("/api/desktop/plan", "POST", {"operation": "install"}, **self.auth())
                self.assertEqual(status, 409)
                status, stale = self.request("/api/desktop/plan", "POST", {"operation": "recover"}, **self.auth())
                self.assertEqual(status, 200)
                receipt.write_bytes(b"changed")
                previous = self.server.vendor_job
                status, _ = self.request("/api/desktop/apply", "POST", {"code": stale["code"]}, **self.auth())
                self.assertEqual(status, 409)
                self.assertEqual(receipt.read_bytes(), b"changed")
                self.assertEqual(self.server.vendor_job, previous)
                receipt.write_bytes(bad)
                status, valid = self.request("/api/desktop/plan", "POST", {"operation": "recover"}, **self.auth())
                self.assertEqual(status, 200)
                self.assertEqual(receipt.read_bytes(), bad)
                with patch.object(desk, "remove_desktop_entries"):
                    status, _ = self.request("/api/desktop/apply", "POST", {"code": valid["code"]}, **self.auth())
                    self.assertEqual(status, 202)
                    self.server.vendor_job[0].join(2)
                self.assertEqual(json.loads(self.server.vendor_job[1].read_text())["status"], "verified")
                self.assertFalse(receipt.exists())
                self.assertIn(bad, [path.read_bytes() for path in directory.glob("unverified-receipt-*.json")])
                with patch("hcm.versions.linux_desktop_release", return_value=release):
                    status, plan = self.request("/api/desktop/plan", "POST", {"operation": "install"}, **self.auth())
                self.assertEqual(status, 200)
                self.assertIn("Expect a download", plan["packageReuse"])
        other = directory / "owner"
        other.write_bytes(b"leave untouched")
        receipt.symlink_to(other)
        status, _ = self.request("/api/desktop/plan", "POST", {"operation": "recover"}, **self.auth())
        self.assertEqual(status, 409)
        self.assertEqual(other.read_bytes(), b"leave untouched")

    def test_desktop_review_reports_only_exact_verified_cache_hits(self):
        state = self.server.workspace.state
        directory = state / desk.DESKTOP_PACKAGES
        directory.mkdir(mode=0o700)
        release = self.release("1.2.0", b"match")
        package = directory / desk.package_name(release)
        with patch("hcm.versions.linux_desktop_release", return_value=release):
            for payload, message in ((None, "Expect a download"), (b"other", "Expect a download"),
                                     (b"match", "expected to be reused")):
                if payload:
                    package.write_bytes(payload)
                status, plan = self.request("/api/desktop/plan", "POST", {"operation": "install"}, **self.auth())
                self.assertEqual(status, 200)
                self.assertIn(message, plan["packageReuse"])
            package.unlink()
            package.symlink_to(state / "other")
            status, plan = self.request("/api/desktop/plan", "POST", {"operation": "install"}, **self.auth())
            self.assertEqual(status, 200)
            self.assertIn("reuse is unverified", plan["packageReuse"])
            status, plan = self.request("/api/desktop/plan", "POST",
                                        {"operation": "install", "source": "/fixture/local.AppImage"}, **self.auth())
            self.assertEqual(status, 200)
            self.assertIn("selected local AppImage", plan["packageReuse"])

    def test_desktop_cleanup_refuses_replaced_entries_and_consumes_review(self):
        state = self.server.workspace.state
        directory = state / desk.DESKTOP_PACKAGES
        directory.mkdir(mode=0o700)
        for body in (b"kept", b"removed"):
            path = directory / (hashlib.sha512(body).hexdigest() + ".AppImage")
            path.write_bytes(body)
            path.chmod(0o500)
        kept, removed = [directory / (hashlib.sha512(body).hexdigest() + ".AppImage")
                         for body in (b"kept", b"removed")]
        untouched = directory / "notes.txt"
        untouched.write_text("owner file")
        reference = desk.desktop_cache_status(state)["reference"]
        status, plan = self.request("/api/desktop/cleanup/plan", "POST", {"reference": reference}, **self.auth())
        self.assertEqual(status, 200)
        self.assertEqual((plan["count"], plan["bytes"]), (2, len(b"keptremoved")))
        stale = {"code": plan["code"]}
        status, plan = self.request("/api/desktop/cleanup/plan", "POST", {"reference": reference}, **self.auth())
        self.assertEqual(status, 200)
        self.assertEqual(self.request("/api/desktop/cleanup/apply", "POST", stale, **self.auth())[0], 409)
        self.assertEqual(self.server.plans["desktop-cleanup"][0], plan["code"])
        changed = directory / "replacement"
        changed.write_bytes(b"other")
        changed.chmod(0o500)
        changed.replace(kept)
        plan_code = {"code": plan["code"]}
        status, result = self.request("/api/desktop/cleanup/apply", "POST", plan_code, **self.auth())
        self.assertEqual(status, 409)
        self.assertIn("changed", result["error"])
        self.assertTrue(removed.exists())
        self.assertEqual(kept.read_bytes(), b"other")
        self.assertEqual(untouched.read_text(), "owner file")
        self.assertEqual(self.request("/api/desktop/cleanup/apply", "POST", plan_code, **self.auth())[0], 409)

    def test_agent_release_failure_preserves_installed_report(self):
        from contextlib import nullcontext
        import io
        from hcm import agent_release

        image = "fixture@sha256:" + "a" * 64
        reply = io.StringIO(json.dumps({"agentVersion": "1.0.0", "image": image}))
        reply.status = 200
        with (patch.object(self.server.file_client, "request", return_value=nullcontext(reply)),
              patch.object(agent_release, "discover", side_effect=ValueError(agent_release.UNAVAILABLE))):
            status, data = self.request("/api/versions/check", "POST", {"app": "managed-agent"}, **self.auth())
        self.assertEqual(status, 200)
        self.assertEqual(data, dict(installed="1.0.0", image=image, latest=None, candidate=None,
                                    status=agent_release.UNAVAILABLE))

    def test_release_check_keeps_plan_and_matches_update(self):
        from hcm import application_update, managed_service
        locations = self.request("/api/overview", **self.auth())[1]["locations"]
        self.assertEqual(locations, {"hcm": str(Path(__file__).resolve().parents[1]),
                                     "service": str(managed_service.CODE),
                                     "backups": str(managed_service.STATE / "backups")})
        def check(**body):
            return self.request("/api/versions/check", "POST", body, **self.auth())

        def plan():
            return self.request("/api/hcm-update/plan", "POST", {}, **self.auth())

        for platform in ("Ubuntu", "Ubuntu WSL2"):
            self.server.platform = platform
            self.assertEqual(check(app="hcm", extra=True)[0], 409)
            for installed, allowed in (("1.0.0", True), ("1.1.0", False), ("1.1.0-dev", True), ("2.0.0", False)):
                self.server.app_version = installed
                self.server.plans["held"] = ("code", {})
                package = dict(version="1.1.0", url="https://example.org/package", sha256="a"*64)
                with patch.object(application_update, "stable_release_metadata", return_value=({}, "v1.1.0")):
                    code, result = check(app="hcm")
                    self.assertEqual(code, 200)
                    self.assertEqual(result["status"] == "Newer version available", allowed)
                    self.assertTrue(result["url"].endswith("/releases/tag/v1.1.0"))
                    self.assertIn("held", self.server.plans)
                    self.assertEqual(plan()[0], 404)
            with patch.object(application_update, "stable_release_metadata", side_effect=ValueError):
                self.assertIsNone(check(app="hcm")[1]["latest"])
                self.assertEqual(plan()[0], 404)
            with patch("hcm.versions.linux_desktop_release", return_value=dict(package, architecture="x86_64")):
                self.assertEqual(check(app="desktop-linux")[1]["url"], package["url"])
            with patch("hcm.versions.linux_desktop_release", side_effect=ValueError):
                self.assertNotIn("url", check(app="desktop-linux")[1])
            self.assertIn("held", self.server.plans)

    def test_recovery_overview_requires_matching_inspection_after_lost_reply(self):
        marker = self.server.workspace.state / "managed-retained.json"
        record = self.server.workspace.state / "privilege-result.json"

        def overview():
            status, result = self.request("/api/overview", **self.auth())
            self.assertEqual(status, 200)
            return result["managedInstallation"], result["managedRetained"], result["managedRemovalMode"]

        review = ("Review required", None, None)
        with patch("hcm.server.inventory.managed_installation", return_value="Missing"):
            priv.write_record(marker, {"status": "retained", "mode": "delete"})
            self.assertEqual(overview(), review)
            self.server.popup = (None, record)
            for status, state in (("removing", "legacy-removing"), ("retained", "legacy-removed")):
                priv.write_record(marker, {"status": status, "mode": "keep"})
                priv.write_record(record, {"status": "verified", "recovery": {"state": state, "mode": "keep"}})
                self.assertEqual(overview(), ("Missing", status, None))
                priv.write_record(marker, {"status": status, "mode": "delete"})
                self.assertEqual(overview(), review)
            for mode in ("backup", "delete"):
                priv.write_record(marker, {"status": "retained", "mode": mode})
                priv.write_record(record, {"status": "verified", "recovery": {"state": "removed", "mode": mode}})
                self.assertEqual(overview(), ("Missing", "retained", mode))
            for detail in ("uncertain", "incompatible", "backups-only"):
                priv.write_record(record, {"status": "verified", "detailState": detail})
                self.assertEqual(overview(), review)
            priv.write_record(record, {"status": "verified", "detailState": "incomplete"})
            with patch("hcm.server.inventory.managed_installation", return_value="Incomplete"):
                self.assertEqual(overview(), ("Incomplete", None, None))
                marker.unlink()
                priv.write_record(record, {"status": "verified", "detailState": "backups-only"})
                self.assertEqual(overview(), review)
                priv.write_record(record, {"status": "verified", "storage": {"detailState": "backups-only"}})
                self.assertEqual(overview(), review)
                priv.write_record(record, {"status": "failed", "storage": {"detailState": "backups-only"}})
                self.assertEqual(overview(), ("Incomplete", None, None))

    def test_bare_keep_actions_bind_to_exact_recovery_without_snapshot_fallback(self):
        record = self.server.workspace.state / "privilege-result.json"
        self.server.popup = (unittest.mock.Mock(poll=lambda: 0), record)
        for state, operation, key, value in (("legacy-removing", "resume-removal", "removalMode", "keep"),
                                              ("legacy-removed", "reinstall", "choice", "reuse")):
            priv.write_record(record, {"status": "verified", "recovery": {"state": state, "mode": "keep",
                                                                         "reference": "a" * 64}})
            with patch("hcm.server.sudo_terminal", return_value="/usr/bin/xterm"):
                code, plan = self.request("/api/managed/plan", "POST", {"operation": operation}, **self.auth())
                self.assertEqual(code, 200, plan)
                self.assertEqual(plan[key], value)
                self.assertEqual(plan["reference"], "a" * 64)
                for changed in ({"reference": "b" * 64}, {"removalMode": "delete"}, {"choice": "fresh"}):
                    code, _ = self.request("/api/managed/plan", "POST", {"operation": operation, **changed}, **self.auth())
                    self.assertEqual(code, 409)

    def test_desktop_overview_evidence(self):
        state = self.server.workspace.state
        directory = state / desk.DESKTOP_PACKAGES
        directory.mkdir(mode=0o700)
        receipt = directory / "current.json"
        meta = self.release("1.9.0", b"old")
        package = directory / desk.package_name(meta)

        def check(expected):
            code, body = self.request("/api/overview", **self.auth())
            self.assertEqual(code, 200)
            pair = (("1.9.0", str(package)) if expected == "installed" else
                    ("1.9.0", None) if expected == "damaged" else (None, None))
            self.assertEqual(
                (body["desktopPackageStatus"], body["desktopVersion"], body["desktopPath"]), (expected, *pair)
            )

        check("absent")
        with patch.object(self.server, "desktop", object()):
            check("absent")
        receipt.write_text("{")
        receipt.chmod(0o600)
        check("unverified")
        priv.write_record(receipt, meta)
        check("damaged")
        package.write_bytes(b"old")
        check("installed")
        real = Path.lstat

        def foreign_package(path):
            info = real(path)
            return os.stat_result((*info[:4], info.st_uid + 1, *info[5:])) if path == package else info

        with patch.object(Path, "lstat", autospec=True, side_effect=foreign_package):
            check("unverified")
        priv.write_record(receipt, dict(meta, architecture="wrong"))
        check("unverified")
        priv.write_record(receipt, meta)
        package.write_bytes(b"size mismatch")
        check("damaged")
        package.write_bytes(b"old")
        for item in (package, receipt):
            saved = item.rename(item.with_suffix(".saved"))
            item.symlink_to(saved)
            check("unverified")
            item.unlink()
            saved.rename(item)
        with patch("hcm.server.versions.linux_desktop_release", return_value=self.release("1.10.0", b"new")):
            code, body = self.request("/api/desktop/plan", "POST", {"operation": "repair"}, **self.auth())
            self.assertEqual(code, 409)
            self.assertIn("System status → Check again", body["error"])
        with patch("hcm.server.versions.linux_desktop_release", side_effect=OSError):
            self.assertEqual(self.request("/api/desktop/plan", "POST", {}, **self.auth())[0], 409)

    def test_receipt_changed_during_staging(self):
        state = self.server.workspace.state
        old, new, changed = (
            self.release(v, bs) for v, bs in [("1.9.0", b"old"), ("1.10.0", b"new"), ("1.11.0", b"newer")]
        )
        directory = state / desk.DESKTOP_PACKAGES
        directory.mkdir(mode=0o700)
        receipt = directory / "current.json"
        (directory / desk.package_name(old)).write_bytes(b"old")
        (directory / desk.package_name(changed)).write_bytes(b"newer")
        priv.write_record(receipt, old)
        src = state / "source"
        src.write_bytes(b"new")
        pen = state / "result"
        plan = {"release": new, "source": str(src), "installedPackage": desk.installed_package_evidence(state)}
        assert plan["installedPackage"]["version"] == "1.9.0"
        desk.check_install_receipt(state, plan)
        with (
            patch.object(desk, "linux_desktop_release", return_value=new),
            patch.object(desk, "BWRAP", str(src)),
            patch.object(desk, "unpack", side_effect=lambda *args: priv.write_record(receipt, changed)),
            patch.object(desk, "cache_mark", side_effect=AssertionError("no icon change")),
            patch.object(desk, "register_desktop_entries", side_effect=AssertionError("no registration")),
        ):
            desk.install_package(state, plan, pen)
        assert not (directory / desk.package_name(new)).exists() and json.loads(receipt.read_text()) == changed
        self.assertIn("changed after review", json.loads(pen.read_text())["message"])

    def test_retired_docker_removal_preserves_other_approval(self):
        self.server.plans["ssh"] = ("fixture-code", {})
        for endpoint in ("plan", "apply"):
            for package in ("docker.io", "docker-ce", "snap-docker"):
                with self.subTest(endpoint=endpoint, package=package), patch("hcm.server.sudo_terminal") as terminal:
                    status, result = self.request("/api/docker-remove/" + endpoint, "POST",
                                                  {"package": package, "replace": True}, **self.auth())
                    self.assertEqual(status, 409)
                    self.assertIn("no longer removes or replaces Docker", result["error"])
                    self.assertEqual(set(self.server.plans), {"ssh"})
                    terminal.assert_not_called()

    def test_desktop_apply_refuses_changed_installed_receipt(self):
        original = {"status": "installed", "version": "1.9.0", "path": "/fixture/old.AppImage"}
        changed = {"status": "installed", "version": "1.11.0", "path": "/fixture/new.AppImage"}
        release = self.release("1.10.0", b"test fixture")
        with (patch("hcm.desktop_client.installed_package_evidence", return_value=original) as installed,
              patch("hcm.server.versions.linux_desktop_release", return_value=release),
              patch("hcm.desktop_client.install_package") as install):
            status, plan = self.request("/api/desktop/plan", "POST", {"operation": "update"}, **self.auth())
            self.assertEqual(status, 200)
            self.assertEqual(plan["comparison"], "Newer version available")
            installed.return_value = changed
            status, result = self.request("/api/desktop/apply", "POST", {"code": plan["code"]}, **self.auth())
            self.assertEqual(status, 409)
            self.assertIn("changed after review", result["error"])
            install.assert_not_called()

    def test_retired_choosers_and_updater_do_not_spawn(self):
        with patch("hcm.server.subprocess.run") as run:
            for route in ("desktop/choose", "backup/choose", "hcm-update/plan", "hcm-update/apply"):
                self.assertEqual(self.request("/api/" + route, "POST", {}, **self.auth())[0], 404)
            run.assert_not_called()
        self.assertFalse(self.server.plans)

    def test_desktop_reset_requires_confirmation_and_closed_role(self):
        from hcm.desktop_client import desktop_lock, preference_path
        state = self.server.workspace.state
        local, cloud = (preference_path(state, role) for role in ("local", "cloud"))
        for path in (local, cloud):
            path.write_text("{}")
        route = "/api/managed/desktop/reset"
        body = {"environment": "local", "confirm": True}
        self.assertEqual(self.request(route, "POST", body)[0], 403)
        for invalid in ({"environment": "local"}, dict(body, confirm=1), dict(body, environment="../cloud")):
            self.assertEqual(self.request(route, "POST", invalid, **self.auth())[0], 409)
        with desktop_lock(state, "local"):
            self.assertEqual(self.request(route, "POST", body, **self.auth())[0], 409)
        self.assertTrue(local.exists())
        with desktop_lock(state, "cloud"):
            self.assertEqual(self.request(route, "POST", body, **self.auth())[0], 200)
        self.assertFalse(local.exists())
        self.assertTrue(cloud.exists())

    def test_rejects_cross_origin_wrong_host_and_missing_token(self):
        self.assertEqual(self.request("/api/overview")[0], 403)
        self.assertEqual(self.request("/api/overview", **self.auth(Host="other.test"))[0], 403)
        self.assertEqual(self.request("/api/overview", **self.auth(Origin="http://other.test"))[0], 403)
        self.assertEqual(self.request("/api/overview", **self.auth())[0], 200)

    def test_workspace_preview_confirmation_and_replay(self):
        workspace = self.home / "work"
        for operation in ("plan", "apply", "apply"):
            status, _ = self.request("/api/workspace/" + operation, "POST", {"path": str(workspace)}, **self.auth())
            self.assertEqual(status, 410)
        self.assertFalse(workspace.exists())

    def test_retired_workspace_request_preserves_a_symlink_and_respects_the_lock(self):
        path = self.home / "work"
        path.mkdir()
        link = path / "local-agents"
        link.symlink_to(self.home, target_is_directory=True)
        self.assertEqual(self.request("/api/workspace/plan", "POST", {"path": str(path)}, **self.auth())[0], 410)
        self.assertEqual(link.readlink(), self.home)
        with self.server.lock:
            self.assertEqual(self.request("/api/workspace/plan", "POST", {}, **self.auth())[0], 409)

    def test_existing_permissions_preserved_on_retired_plan(self):
        path = self.home / "existing"
        path.mkdir()
        path.chmod(0o755)
        status, _ = self.request("/api/workspace/plan", "POST", {"path": str(path)}, **self.auth())
        self.assertEqual(status, 410)
        self.assertEqual(path.stat().st_mode & 0o777, 0o755)

    def test_retired_maintenance_backup_removal_preserves_files(self):
        state = self.server.workspace.state
        directory = state / ("service-" + "a" * 64 + "-backup")
        directory.mkdir(mode=0o700)
        journal = directory.with_name(directory.name[:-7] + ".json")
        journal.write_text('{"status":"verified"}')
        journal.chmod(0o600)
        backup = directory / ".env"
        backup.write_text("KEY=synthetic-private-value\n")
        backup.chmod(0o600)
        status, inventory = self.request("/api/maintenance", **self.auth())
        self.assertEqual(status, 404)
        self.assertNotIn("synthetic-private-value", json.dumps(inventory))
        status, reply = self.request("/api/maintenance/plan", "POST",
                                     {"action": "backups", "ids": [str(backup.relative_to(state))]}, **self.auth())
        self.assertEqual(status, 409)
        self.assertIn("Storage & Backups", reply["error"])
        self.assertTrue(backup.exists())

    def test_retired_model_automation_has_no_maintenance_plan(self):
        status, result = self.request("/api/maintenance/plan", "POST", {"action": "retire-model-units"}, **self.auth())
        self.assertEqual(status, 409)
        self.assertIn("retired", result["error"])
        self.assertNotIn("maintenance", self.server.plans)

    def test_install_progress_and_worker_exit(self):
        from hcm.privilege import transfer_progress
        record = self.home / "test.json"
        report = transfer_progress(record, "Downloading Desktop", 100)
        with patch("time.monotonic", return_value=1e10):
            report(42)
        self.server.vendor_job = threading.current_thread(), record
        _, value = self.request("/api/desktop/result", **self.auth())
        self.assertEqual(value, {"status": "pending", "message": "Downloading Desktop",
                                 "bytesDone": 42, "bytesTotal": 100})
        self.server.vendor_job = threading.Thread(), record
        self.assertEqual(self.request("/api/desktop/result", **self.auth())[1]["status"], "interrupted")
        record.write_text('{"status": "verified", "message": "Installed"}')
        self.assertEqual(self.request("/api/desktop/result", **self.auth())[1]["status"], "verified")

    @patch("hcm.server.sudo_terminal", new=lambda: "/usr/bin/xterm")
    @patch("hcm.inventory.managed_installation", return_value="Incomplete")
    def test_partial_setup_requires_current_inspection(self, inventory):
        for body in ({}, {"operation": "install"}, {"operation": "install", "reference": "a"*64}):
            status, _ = self.request("/api/managed/plan", "POST", body, **self.auth())
            self.assertEqual(status, 409)

    @patch("hcm.server.sudo_terminal", new=lambda: "/usr/bin/xterm")
    @patch("hcm.inventory.managed_installation", return_value="Incomplete")
    def test_setup_inspection_bound_to_both_review_routes(self, inventory):
        from types import SimpleNamespace
        from hcm import agent_release, server
        state = self.server.workspace.state
        record = state / "privilege-test.json"
        completed = SimpleNamespace(poll=lambda: 0)
        evidence = dict(operation="inspect-recovery", status="verified", inspection="test", setupTarget=str(state),
                        inspectedAt=time.monotonic()-500, detailState="incomplete", footprint="Incomplete",
                        setupReference="a"*64)
        self.server.popup = completed, record

        def post(path, body):
            return self.request("/api/" + path, "POST", body, **self.auth())

        with (patch("hcm.discovery.docker_evidence", return_value={"socketState": "valid"}),
              patch("hcm.discovery.docker_absence", return_value="present"),
              patch("hcm.desktop_client.display_problem", return_value=None),
              patch("hcm.desktop_client.BWRAP", "/bin/true"), patch.object(server, "NFT", "/bin/true"),
              patch("hcm.server.subprocess.Popen") as launch):
            for public in ("Incomplete", "Installed"):
                inventory.return_value = public
                evidence.update(footprint=public)
                for family, request in (("managed", {}), ("managed", {"operation": "install"}),
                                        ("workflow", {"operation": "setup"})):
                    priv.write_record(record, evidence)
                    status, overview = self.request("/api/overview", **self.auth())
                    self.assertEqual(overview["setupMode"], "resume")
                    self.assertNotIn(evidence["setupReference"], json.dumps(overview))
                    status, plan = post(family + "/plan", request)
                    self.assertEqual(status, 200, plan)
                    self.assertLessEqual(self.server.managed_deadline, evidence["inspectedAt"] + 600)
                    priv.write_record(record, dict(evidence, setupReference="b"*64))
                    status, _ = post(family + "/apply", {"code": plan["code"]})
                    self.assertEqual(status, 409)
            inventory.return_value = "Incomplete"
            evidence.update(footprint="Incomplete")
            for change in (dict(operation="inspect-storage"), dict(setupTarget="/other"), dict(footprint="Installed"),
                           dict(inspectedAt=time.monotonic()-700), dict(detailState="absent"), dict(status="failed")):
                priv.write_record(record, {**evidence, **change})
                self.assertEqual(post("managed/plan", {})[0], 409)
            priv.write_record(record, evidence)
            _, plan = post("workflow/plan", {"operation": "setup"})
            self.assertEqual(post("workflow/cancel", {"code": plan["code"]})[0], 200)
            self.assertEqual(post("managed/plan", {})[0], 409)
            launch.assert_not_called()
            self.server.popup = completed, record
            status, plan = post("managed/plan", {})
            self.assertEqual(status, 200)
            self.assertEqual(post("managed/apply", {"code": plan["code"]})[0], 202)
            launch.assert_called_once()
            self.server.popup = None
            self.assertEqual(post("managed/plan", {})[0], 409)

            inventory.return_value = "Missing"
            candidate = reviewed_agent()
            with (patch("hcm.managed_service.STATE", state),
                  patch.object(agent_release, "discover", return_value=candidate) as discover):
                self.assertEqual(post("managed/plan", {})[0], 409)
                self.server.popup = completed, record
                priv.write_record(record, dict(evidence, detailState="absent", recovery={"state": "absent"},
                                               setupReference=None, footprint=None))
                _, overview = self.request("/api/overview", **self.auth())
                self.assertEqual(overview["setupMode"], "fresh")
                _, plan = post("workflow/plan", {"operation": "setup"})
                step = plan["steps"][0]
                self.assertEqual(step["setup"]["mode"], "fresh")
                self.assertEqual(step["setup"]["agent"], candidate)
                action = step["actions"][0]
                self.assertEqual(json.loads(action[action.index("--agent") + 1]), candidate)
                _, direct = post("managed/plan", {})
                discover.return_value = {**candidate, "configDigest": "sha256:" + "f"*64}
                self.assertEqual(post("managed/apply", {"code": direct["code"]})[0], 409)
                discover.return_value = candidate
                _, plan = post("workflow/plan", {"operation": "setup"})
                inventory.return_value = "Incomplete"
                self.assertEqual(post("workflow/apply", {"code": plan["code"]})[0], 409)
                launch.assert_called_once()

    def test_install_preview_does_not_inspect_owner_docker_access(self):
        with (patch("hcm.server.inventory.managed_installation", return_value="Missing"),
              patch("hcm.agent_release.discover", return_value=reviewed_agent()),
              patch("hcm.managed_service.STATE", self.home / "missing-service"),
              patch("hcm.server.shutil.which", return_value="/usr/bin/xterm"),
              patch("os.getgrouplist", return_value=[100, 101]) as groups,
              patch("hcm.server.subprocess.Popen") as popup):
            status, reply = self.request("/api/managed/plan", "POST", {"operation": "install"}, **self.auth())
            self.assertEqual(status, 200, reply)
            self.assertIn("managed", self.server.plans)
            groups.assert_not_called()
            popup.assert_not_called()

    @patch("hcm.server.sudo_terminal", new=lambda: "/usr/bin/xterm")
    def test_workflow_client_reads_only_verified_storage(self):
        from workflow_client import WorkflowClient

        with self.assertRaises(ValueError):
            WorkflowClient("http://localhost:1234/#" + self.server.token)
        client = WorkflowClient("http://" + self.server.authority + "/#" + self.server.token)
        with patch("hcm.server.subprocess.Popen") as launch:
            self.assertIsNone(client.storage(lambda _: False))
            launch.assert_not_called()

        def finish(*_):
            process, record = self.server.popup
            priv.write_record(record, {"status": "verified", "storage": {"logicalBytes": 14}})
            process.poll.return_value = 0

        with (patch("hcm.server.subprocess.Popen") as launch, patch("workflow_client.time.sleep", finish)):
            launch.return_value.poll.return_value = None
            self.assertEqual(client.storage(lambda _: True), {"logicalBytes": 14})
            launch.assert_called_once()
        with patch("hcm.models.rescan_engines", return_value=[]) as scan:
            self.assertEqual(self.request("/api/models/rescan")[0], 403)
            scan.assert_not_called()
            self.assertEqual(client.request("models/rescan"), {"engines": [], "protectedSelection": None})

    @patch("hcm.server.sudo_terminal", new=lambda: "/usr/bin/xterm")
    def test_inspection_plan_apply_and_result(self):
        from workflow_client import WorkflowClient
        client = WorkflowClient("http://" + self.server.authority + "/#" + self.server.token)
        rows = [dict(profile=name, raw="openrouter", selected="openrouter", state="configured")
                for name in ("default", "work")]

        def finish(*_):
            process, record = self.server.popup
            priv.write_record(record, {"status": status, "providers": providers})
            process.poll.return_value = 0

        with patch("hcm.server.subprocess.Popen") as launch, patch("workflow_client.time.sleep", finish):
            self.assertIsNone(client.managed("inspect-cloud", lambda _: False))
            launch.assert_not_called()
            for status, providers, expected in (("verified", rows, rows), ("failed", rows, []),
                    ("verified", [dict(rows[0], token="secret-canary")], [])):
                launch.reset_mock(return_value=True)
                launch.return_value.poll.return_value = None
                result = client.managed("inspect-cloud", lambda plan: True)
                self.assertEqual(result.get("providers", []), expected)
                self.assertNotIn("secret-canary", json.dumps(result))

    @patch("hcm.server.sudo_terminal", new=lambda: "/usr/bin/xterm")
    def test_expired_managed_review_cannot_be_replayed(self):
        _, plan = self.request("/api/managed/plan", "POST",
                               dict(operation="update", reference="a" * 64), **self.auth())
        with patch("hcm.server.subprocess.Popen") as launch:
            self.server.managed_deadline = 0
            for _ in range(2):
                status, _ = self.request("/api/managed/apply", "POST", {"code": plan["code"]}, **self.auth())
                self.assertEqual(status, 409)
                self.assertNotIn("managed", self.server.plans)
            launch.assert_not_called()

    def test_managed_apply_conflict_only_before_launch(self):
        from hcm.server import Handler

        reply = Handler.reply

        def lose_ack(handler, status, value):
            if status == 202:
                raise OSError("Lost launch acknowledgement")
            reply(handler, status, value)

        with (patch("hcm.server.sudo_terminal", return_value="/usr/bin/xterm"),
              patch("hcm.server.subprocess.Popen") as launch,
              patch.object(Handler, "reply", lose_ack),
              patch.object(self.server, "handle_error")):
            status, plan = self.request("/api/managed/plan", "POST",
                                        dict(operation="update", reference="a" * 64), **self.auth())
            self.assertEqual(status, 200)
            self.assertEqual(self.request("/api/managed/apply", "POST", dict(code="expired"), **self.auth()),
                             (409, {"error": "Review this plan before confirming."}))
            launch.assert_not_called()
            with self.assertRaises(http.client.RemoteDisconnected):
                self.request("/api/managed/apply", "POST", dict(code=plan["code"]), **self.auth())
            launch.assert_called_once()
            self.assertIs(self.server.popup[0], launch.return_value)
            self.assertNotIn("managed", self.server.plans)

    def test_uninstall_only_plans_keep_data_and_consumes_the_review(self):
        def post(route, **body):
            return self.request("/api/managed/" + route, "POST", body, **self.auth())

        body = {"operation": "remove-managed", "reference": "a" * 64}
        with (patch("hcm.server.shutil.which", return_value="/usr/bin/xterm"),
              patch("hcm.server.subprocess.Popen") as popup):
            for mode in (None, "delete", "backup", "other"):
                self.assertEqual(post("plan", **body, removalMode=mode)[0], 409)
            popup.assert_not_called()
            status, review = post("plan", **body, removalMode="keep")
            self.assertEqual(status, 200)
            self.assertEqual(post("apply", code=review["code"])[0], 202)
            self.assertEqual(post("apply", code=review["code"])[0], 409)
            popup.assert_called_once()

    def test_second_launch_reuses_the_live_session_and_stores_no_address(self):
        import browser_fixture
        state, url = self.server.workspace.state, "http://127.0.0.1:1234/#" + "a" * 43
        with browser_fixture.session_handoff(state, url):
            self.assertEqual(browser_fixture.live_session(state), url)
            self.assertEqual((state / browser_fixture.SESSION_SOCKET).stat().st_mode & 0o777, 0o600)
            self.assertFalse([path for path in state.iterdir() if path.is_file() and url[-43:] in path.read_text(errors="replace")])
        self.assertFalse((state / browser_fixture.SESSION_SOCKET).exists())
        with patch("browser_fixture.time.sleep"), self.assertRaisesRegex(ValueError, "did not answer"):
            browser_fixture.live_session(state)

    def test_second_launcher_exits_and_closing_the_owner_ends_the_session(self):
        import signal
        import socket
        import subprocess
        import sys
        from urllib.parse import urlsplit
        root = Path(__file__).resolve().parent.parent
        env = {**os.environ, "HOME": str(self.home), "PYTHONPATH": str(root)}
        env.pop("XDG_STATE_HOME", None)

        def launch():
            process = subprocess.Popen([sys.executable, root / "tests/browser_fixture.py", root], cwd=root, env=env,
                                       stdout=subprocess.PIPE, text=True)
            self.addCleanup(process.stdout.close)
            self.addCleanup(process.kill)
            for line in process.stdout:
                if line.startswith("http://127.0.0.1:"):
                    return process, line.strip()
            self.fail("The launcher published no address.")

        def reachable(url):
            try:
                socket.create_connection(("127.0.0.1", urlsplit(url).port), 1).close()
                return True
            except OSError:
                return False

        owner, first = launch()
        second, again = launch()
        self.assertEqual(again, first)
        self.assertEqual(second.wait(timeout=10), 0)
        self.assertTrue(owner.poll() is None and reachable(first))
        owner.send_signal(signal.SIGHUP)
        owner.wait(timeout=10)
        self.assertFalse(reachable(first))
        fresh, url = launch()
        self.assertNotEqual(url, first)
        fresh.send_signal(signal.SIGHUP)
        fresh.wait(timeout=10)

    def test_native_only_cli_refuses_browser_startup(self):
        from hcm import server

        with patch("sys.argv", ["hermes-config-manager"]):
            self.assertEqual(server.main(), 1)
        with patch("sys.argv", ["hermes-config-manager", "--no-open"]), self.assertRaises(SystemExit) as error:
            server.main()
        self.assertEqual(error.exception.code, 2)

    def test_cli_report_does_not_start_a_server(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from hcm import server

        source = self.home / "app" / "hcm" / "server.py"
        source.parent.mkdir(parents=True)
        state = self.home / "state" / "hermes-config-manager"
        with patch.object(server, "__file__", str(source)), patch.object(server, "LocalServer") as listener, \
                patch.object(server, "platform", return_value="Native Ubuntu") as label, \
                patch.object(server, "diagnostic_report", return_value={"platform": "Native Ubuntu"}) as report, \
                patch.object(Path, "home", return_value=self.home), patch.dict(os.environ, XDG_STATE_HOME=str(state.parent)), \
                patch("sys.argv", ["hermes-config-manager", "--report"]), redirect_stdout(StringIO()):
            self.assertEqual(server.main(), 0)
        listener.assert_not_called()
        label.assert_called_once_with(require_display=False)
        report.assert_called_once_with(state, "Native Ubuntu")
        self.assertEqual(json.loads((source.parent.parent / "report" / "diagnostics.json").read_text()),
                         {"platform": "Native Ubuntu"})

    def test_docker_group_membership_changes_are_not_offered(self):
        for kind in ("group", "remove-group"):
            with self.subTest(kind=kind):
                status, reply = self.request("/api/prerequisite/plan", "POST", {"kind": kind}, **self.auth())
                self.assertEqual(status, 410)
                self.assertIn("Existing access is preserved", reply["error"])
                self.assertNotIn("prerequisite", self.server.plans)

    def test_startup_review_bound_to_receipt_direction_and_one_use_expiry(self):
        from contextlib import nullcontext
        from types import SimpleNamespace
        import io
        key = "hcm-" + "9"*16
        row = dict(id=key, product="Ollama", port=11434, role="neither", windows=False, listening=True)
        status = dict(localServers=[row])
        body = dict(action="provider-startup", server=key, enable=True, reference="b"*64)
        target = SimpleNamespace(mode="serve", unit=Path("ollama.service"))

        def evidence(*args):
            reply = io.StringIO(json.dumps(status))
            reply.status = 200
            return nullcontext(reply)

        def inspect(home, state, server, enable):
            if not enable:
                raise ValueError("Off already")
            return body, target, None, None, dict(source="ollama", port=11434)

        def post(name, request):
            return self.request("/api/maintenance/" + name, "POST", request, **self.auth())

        with patch("hcm.managed_files.FileClient.request", side_effect=evidence), \
                patch("hcm.privilege.system_startup_status", side_effect=ValueError), \
                patch("hcm.provider_startup.inspect_user", side_effect=inspect), \
                patch("hcm.provider_startup.change_user") as change:
            code, result = self.request("/api/models/startup", **self.auth())
            self.assertEqual(code, 200)
            self.assertEqual(result["rows"][0]["host"], "user")
            self.assertFalse(result["rows"][0]["enabled"])
            self.assertEqual(post("plan", dict(body, command="bad"))[0], 409)
            self.assertEqual(post("plan", dict(body, reference="c"*64))[0], 409)
            code, first = post("plan", body)
            self.assertEqual(code, 200)
            self.server.startup_deadline = 0
            self.assertEqual(post("apply", {"code": first["code"]})[0], 409)
            change.assert_not_called()
            _, latest = post("plan", body)
            self.assertNotEqual(first["code"], latest["code"])
            self.assertEqual(post("apply", {"code": latest["code"]})[0], 202)
            self.server.vendor_job[0].join(5)
            change.assert_called_once()
            self.assertEqual(post("apply", {"code": latest["code"]})[0], 409)

    def test_server_assignments_revalidate_and_consume_review_before_terminal(self):
        from contextlib import nullcontext
        import io

        key = "hcm-" + "a" * 16
        status = {"serverReview": "a" * 64,
                  "environments": [{"environment": name, "running": False} for name in ("local", "cloud")],
                  "localServers": [{"id": key, "port": 1235, "role": "neither", "listening": True}]}
        change = {"operation": "assign-servers", "reference": status["serverReview"], "assignments": {key: "local"}}

        def evidence(*args):
            reply = io.StringIO(json.dumps(status))
            reply.status = 200
            return nullcontext(reply)

        def post(name, request):
            return self.request("/api/managed/" + name, "POST", request, **self.auth())

        with patch("hcm.server.sudo_terminal", return_value="xterm"), patch("hcm.server.subprocess.Popen") as terminal, \
                patch("hcm.managed_service.service_version", return_value="current"), \
                patch("hcm.managed_files.FileClient.request", side_effect=evidence):
            self.assertEqual(post("plan", dict(change, port=9999))[0], 409)
            self.assertEqual(post("plan", dict(change, assignments={key: "cloud"}))[0], 409)
            code, first = post("plan", change)
            self.assertEqual(code, 200)
            self.assertIn("1235", first["settings"][0])
            status["environments"][0]["running"] = True
            self.assertEqual(post("apply", {"code": first["code"]})[0], 409)
            status["environments"][0]["running"] = False
            self.assertEqual(post("apply", {"code": first["code"]})[0], 409)
            terminal.assert_not_called()
            _, latest = post("plan", change)
            self.assertEqual(post("apply", {"code": latest["code"]})[0], 202)
            terminal.assert_called_once()
            self.assertEqual(post("apply", {"code": latest["code"]})[0], 409)
            terminal.assert_called_once()

    def test_recovery_result_displays_names_without_persisting_them(self):
        from hcm import privilege

        code = "a" * 64
        record = self.server.workspace.state / f"privilege-{code}.json"
        self.server.open_recovery_details(record, code)
        recovery = {"state": "maintenance", "restoreIssues": [
            {"area": "safe", "kind": "missing", "file": "private-test-name", "missing": 1}]}
        privilege.send_recovery_names(recovery, code)
        privilege.write_record(record, {"status": "verified", "recovery": recovery})
        self.server.popup = (SimpleNamespace(poll=lambda: 0), record)
        status, result = self.request("/api/managed/result", **self.auth())
        self.assertEqual(status, 200)
        self.assertEqual(result["recovery"]["restoreIssues"][0]["file"], "private-test-name")
        self.assertNotIn("private-test-name", record.read_text())
        self.server.open_recovery_details(None)
        _, result = self.request("/api/managed/result", **self.auth())
        self.assertNotIn("file", result["recovery"]["restoreIssues"][0])

    def test_verified_backup_result_supplies_only_page_receipt_fields(self):
        from hcm import privilege

        record = self.server.workspace.state / "privilege-result.json"
        self.server.popup = (SimpleNamespace(poll=lambda: 0), record)
        for exported in (False, True):
            receipt = {"id": "a" * 32, "size": 42, "digest": "b" * 64, "exported": exported}
            privilege.write_record(record, {"status": "verified", "portable": {**receipt, "private": "/private.zip"}})
            status, result = self.request("/api/managed/result", **self.auth())
            self.assertEqual(status, 200)
            self.assertEqual(result["portable"], receipt)
            for invalid in ({"size": True}, {"digest": "invalid"}):
                privilege.write_record(record, {"status": "verified", "portable": {**receipt, **invalid}})
                _, result = self.request("/api/managed/result", **self.auth())
                self.assertNotIn("portable", result)

    def test_combined_backup_shapes_and_single_use(self):
        import io
        from contextlib import nullcontext
        from types import SimpleNamespace

        reference = "a" * 64
        roles = [{"role": role, "running": False, "paused": False} for role in ("cloud", "local")]
        evidence = {"uninstall": {"reference": reference}, "backupStop": {"binding": "b" * 64, "roles": roles}}
        operation = {"operation": "portable-create-export"}

        def status(*args):
            reply = io.StringIO(json.dumps(evidence))
            reply.status = 200
            return nullcontext(reply)

        def post(route, request):
            return self.request("/api/managed/" + route, "POST", request, **self.auth())

        with (patch("hcm.managed_files.FileClient.request", side_effect=status),
              patch("hcm.managed_service.service_version", return_value="current"),
              patch("hcm.inventory.managed_installation", return_value="Installed") as install,
              patch("hcm.privilege.retained_status", return_value=None) as retained,
              patch("hcm.server.sudo_terminal", return_value="/usr/bin/xterm"), patch("hcm.server.subprocess.Popen") as start):
            for body in (operation, dict(operation, reference=None), dict(operation, reference="c" * 64),
                         dict(operation, reference=reference, backup="a" * 32),
                         dict(operation, reference=reference, destination="/private.zip")):
                self.assertEqual(post("plan", body)[0], 409)
            code, plan = post("plan", dict(operation, reference=reference))
            self.assertEqual(code, 200, plan)
            self.assertEqual(plan["stopImpact"], roles)
            evidence["backupStop"]["binding"] = "d" * 64
            self.assertEqual(post("apply", {"code": plan["code"]})[0], 409)
            start.assert_not_called()
            install.return_value = "Missing"
            retained.return_value = "retained"
            state = self.server.workspace.state
            previous = state / "previous-recovery.json"
            priv.write_record(state / "managed-retained.json", {"status": "retained", "mode": "keep"})
            priv.write_record(previous, {"status": "verified", "detailState": "legacy-removed",
                                         "recovery": {"state": "legacy-removed", "mode": "keep"}})
            self.server.popup = (SimpleNamespace(poll=lambda: 0), previous)
            with patch("hcm.managed_service.UNIT_PATH", self.server.workspace.state / "missing.service"):
                code, plan = post("plan", dict(operation, reference=reference))
                self.assertEqual(code, 200, plan)
                self.assertEqual(plan["stopImpact"], [])
                self.assertTrue(plan["retained"])
                self.assertEqual(post("apply", {"code": plan["code"]})[0], 202)
                self.assertEqual(post("apply", {"code": plan["code"]})[0], 409)
            start.assert_called_once()
            from hcm.privilege import write_record
            process, path = self.server.popup
            process.poll.return_value = 1
            message = "Protected backup portable-20261229T120000Z.zip was saved. Check installation status and Check storage."
            write_record(path, {"status": "failed", "message": message, "portable": {"private": "/private.zip"}})
            code, public = self.request("/api/managed/result", **self.auth())
            self.assertEqual(code, 200)
            self.assertEqual(public["message"], message)
            self.assertNotIn("portable", public)
            _, overview = self.request("/api/overview", **self.auth())
            self.assertIsNone(overview["managedRetained"])
            for known in ("cancelled", "refused"):
                message = "Nothing was stopped or created. Review the current installation and start the backup again."
                write_record(path, {"status": known, "message": message})
                code, public = self.request("/api/managed/result", **self.auth())
                self.assertEqual((code, public["status"], public["message"]), (200, known, message))
                _, overview = self.request("/api/overview", **self.auth())
                self.assertEqual(overview["managedRetained"], "retained")
            write_record(path, {"status": "pending", "plan": operation})
            code, public = self.request("/api/managed/result", **self.auth())
            self.assertEqual((code, public["status"]), (200, "interrupted"))
            self.assertIn("The backup or export may have finished", public["message"])
            _, overview = self.request("/api/overview", **self.auth())
            self.assertIsNone(overview["managedRetained"])

    def test_storage_requires_xterm_and_refuses_when_it_disappears(self):
        with (patch("hcm.server.shutil.which", return_value="/usr/bin/xterm") as which,
              patch("hcm.server.subprocess.Popen") as process,
              patch("hcm.privilege.retained_status", return_value="retained"),
              patch("hcm.managed_service.UNIT_PATH", self.server.workspace.state / "missing.service"),
              patch("hcm.inventory.managed_installation", return_value="Missing")):
            self.addCleanup(setattr, self.server, "popup", None)
            for op in ("inspect-storage", "portable-create"):
                with self.subTest(operation=op):
                    request = {"operation": op, **({"reference": "a" * 64} if op == "portable-create" else {})}
                    which.return_value = None
                    status, error = self.request("/api/managed/plan", "POST", request, **self.auth())
                    self.assertEqual(status, 409)
                    self.assertIn("sudo apt install xterm", error["error"])
                    which.return_value = "/usr/bin/xterm"
                    status, plan = self.request("/api/managed/plan", "POST", request, **self.auth())
                    self.assertEqual(status, 200, plan)
                    which.return_value = None
                    status, error = self.request("/api/managed/apply", "POST", {"code": plan["code"]}, **self.auth())
                    self.assertEqual(status, 409)
                    self.assertIn("sudo apt install xterm", error["error"])
                    process.assert_not_called()
            which.return_value = "/usr/bin/xterm"
            status, plan = self.request("/api/managed/plan", "POST", {"operation": "inspect-storage"}, **self.auth())
            self.assertEqual(status, 200)
            status, result = self.request("/api/managed/apply", "POST", {"code": plan["code"]}, **self.auth())
            self.assertEqual(status, 202)
            self.assertEqual(result["terminal"], "window")
            self.assertEqual(process.call_args.args[0][0], "/usr/bin/xterm")

    def test_restore_and_deletion_use_xterm(self):
        with (patch("hcm.server.sudo_terminal", return_value="/usr/bin/xterm"),
              patch("hcm.backup_envelope.summary_record", return_value={"summary": {}, "digest": "f" * 64}),
              patch("hcm.server.subprocess.Popen") as process):
            self.addCleanup(setattr, self.server, "popup", None)
            for op in ("portable-restore", "delete-backup", "delete-backups", "delete-retained", "delete-all"):
                with self.subTest(operation=op):
                    self.server.popup = None
                    request = {"operation": op, "reference": "d" * 64}
                    if op in ("portable-restore", "delete-backup"):
                        request["backup"] = "a" * 32
                    status, plan = self.request("/api/managed/plan", "POST", request, **self.auth())
                    self.assertEqual(status, 200, plan)
                    status, result = self.request("/api/managed/apply", "POST", {"code": plan["code"]}, **self.auth())
                    self.assertEqual(status, 202, result)
                    self.assertEqual(result["terminal"], "window")
                    self.assertEqual(process.call_args.args[0][0], "/usr/bin/xterm")

    def test_deletion_requires_review_before_launching_sudo(self):
        with (patch("hcm.server.sudo_terminal", return_value="/usr/bin/xterm"),
              patch("hcm.server.subprocess.Popen") as process):
            status, error = self.request("/api/managed/plan", "POST", {"operation": "delete-retained"}, **self.auth())
            self.assertEqual(status, 409)
            self.assertIn("Check storage", error["error"])
            process.assert_not_called()
            reference = "d" * 64
            status, plan = self.request("/api/managed/plan", "POST",
                                        {"operation": "delete-retained", "reference": reference}, **self.auth())
            self.assertEqual(status, 200, plan)
            self.assertEqual(plan["actions"][0][-2:], ["--reference", reference])
            process.assert_not_called()

    def test_missing_xterm_explains_install_at_preview_and_apply(self):
        request = {"operation": "cloud-provider", "environment": "cloud", "reference": "b" * 64}
        with patch("hcm.server.shutil.which", return_value=None) as which:
            status, error = self.request("/api/managed/plan", "POST", request, **self.auth())
            self.assertEqual(status, 409)
            self.assertIn("sudo apt install xterm", error["error"])
            which.return_value = "/usr/bin/xterm"
            _, plan = self.request("/api/managed/plan", "POST", request, **self.auth())
            which.return_value = None
            approved = {"code": plan["code"]}
            status, error = self.request("/api/managed/apply", "POST", approved, **self.auth())
            self.assertEqual(status, 409)
            self.assertIn("sudo apt install xterm", error["error"])

    def test_retired_plans_are_refused_before_starting_a_terminal(self):
        with (patch("hcm.server.subprocess.Popen") as terminal,
              patch("hcm.server.sudo_terminal", return_value="/usr/bin/xterm")):
            for source in ("llmster", "windows-llmster", "lmstudio", "windows-lmstudio"):
                request = dict(operation="model-bind", modelVendor=source, environment="local", reference="a"*64)
                self.assertEqual(self.request("/api/managed/plan", "POST", request, **self.auth())[0], 409)
            for role in ("cloud", "local"):
                request = dict(operation="model-stop", environment=role, reference="a"*64)
                self.assertEqual(self.request("/api/managed/plan", "POST", request, **self.auth())[0], 409)
            for action in ("install", "configure", "start", "load-saved", "update", "apply-reload"):
                self.assertEqual(self.request("/api/models/plan", "POST", {"action": action}, **self.auth())[0], 409)
            terminal.assert_not_called()

    def test_local_only_requires_explicit_current_review_before_terminal(self):
        code = "a" * 64
        plan = {"operation": "model-bind", "approval": {"authentication": "disabled", "service": "legacy"}}
        self.server.plans["managed"] = (code, plan)
        self.server.managed_deadline = float("inf")
        with (patch("hcm.server.subprocess.Popen") as terminal, patch("hcm.server.sudo_terminal", return_value="/usr/bin/xterm"),
              patch("hcm.server.current_plan", return_value=plan)):
            approve = {"code": code, "confirmation": "local-only"}
            self.assertEqual(self.request("/api/managed/apply", "POST", approve, **self.auth())[0], 409)
            plan["approval"]["service"] = "current"
            self.assertEqual(self.request("/api/managed/apply", "POST", {"code": code}, **self.auth())[0], 409)
            terminal.assert_not_called()
            self.assertEqual(self.request("/api/managed/apply", "POST", approve, **self.auth())[0], 409)
            terminal.assert_not_called()

    def test_online_provider_uses_one_review_and_waits_for_terminal_exit(self):
        request = {"operation": "cloud-provider-online", "environment": "cloud", "reference": "a" * 64}
        with patch("hcm.server.subprocess.Popen") as popup, patch("hcm.server.sudo_terminal", return_value="/usr/bin/xterm"):
            status, plan = self.request("/api/managed/plan", "POST", request, **self.auth())
            self.assertEqual(status, 200)
            body = {"code": plan["code"]}
            self.assertEqual(self.request("/api/managed/apply", "POST", body, **self.auth())[0], 202)
            popup.assert_called_once()
            process, record = self.server.popup
            process.poll.return_value = None
            record.write_text(json.dumps({"status": "unchanged", "providerFinished": True,
                                          "message": "No changes.", "private": "fixture-secret"}))
            _, waiting = self.request("/api/managed/result", **self.auth())
            self.assertEqual(waiting["status"], "pending")
            self.assertEqual(waiting["message"], "Finishing the private terminal.")
            process.poll.return_value = 1
            _, finished = self.request("/api/managed/result", **self.auth())
            self.assertEqual(finished["status"], "unchanged")
            self.assertNotIn("fixture-secret", json.dumps(finished))
            self.assertEqual(self.request("/api/managed/apply", "POST", body, **self.auth())[0], 409)

    def test_retired_storage_transactions_are_refused_before_launch(self):
        with patch("hcm.server.subprocess.Popen") as terminal, patch("hcm.server.shutil.which", return_value="/usr/bin/xterm"):
            for operation in ("restore", "migrate-storage", "migrate-image"):
                request = {"operation": operation, "reference": "b" * 64}
                if operation == "restore":
                    request["backup"] = "a" * 32
                status, result = self.request("/api/managed/plan", "POST", request, **self.auth())
                self.assertEqual(status, 409)
                self.assertIn("retired", result["error"])
            terminal.assert_not_called()

    def test_helper_actions_refuse_an_older_running_service_before_launch(self):
        from hcm import managed_files, managed_service

        code = self.home / "old-service"
        code.mkdir()
        with (patch.object(managed_service, "CODE", code),
              patch.object(managed_service, "service_version") as service_version,
              patch.object(managed_files.FileClient, "request",
                           side_effect=managed_files.OlderFileService(managed_files.OLDER_INSTALLATION)),
              patch("hcm.server.sudo_terminal", return_value="/usr/bin/xterm"),
              patch("hcm.server.subprocess.Popen") as terminal):
            for operation in ("helper-pair", "helper-unpair"):
                with self.subTest(operation=operation):
                    request = {"operation": operation, "reference": "a" * 64}
                    service_version.return_value = "current"
                    status, plan = self.request("/api/managed/plan", "POST", request, **self.auth())
                    self.assertEqual(status, 200, plan)
                    service_version.return_value = "different"
                    status, result = self.request("/api/managed/apply", "POST", {"code": plan["code"]}, **self.auth())
                    self.assertEqual(status, 409, result)
                    self.assertEqual(result["error"], managed_files.OLDER_INSTALLATION)
                    status, result = self.request("/api/managed/plan", "POST", request, **self.auth())
                    self.assertEqual(status, 409, result)
                    self.assertEqual(result["error"], managed_files.OLDER_INSTALLATION)
                    self.assertNotIn("managed", self.server.plans)
            terminal.assert_not_called()

    def test_retired_request_revokes_only_matching_review(self):
        unit = self.home / ".config/systemd/user/hermes-gateway.service"
        unit.parent.mkdir(parents=True)
        unit.write_text("owner")
        def post(route, **body):
            return self.request("/api/" + route, "POST", body, **self.auth())

        with (patch("hcm.services.read_state") as inspect, patch("hcm.services.run_bounded") as execute,
              patch("hcm.server.sudo_terminal") as terminal):
            execute.return_value = (0, "")
            for slot, route in (("dispatch", "agents/dispatch"), ("workspace", "workspace")):
                for operation in ("plan", "apply"):
                    inspect.side_effect = [str(unit), str(unit), "inactive"]
                    status, review = post("service/plan", kind="gateway-stop")
                    self.assertEqual(status, 200)
                    self.server.plans[slot] = ("old", {})
                    self.assertEqual(post(route + "/" + operation, code="old")[0], 410)
                    self.assertNotIn(slot, self.server.plans)
                    execute.assert_not_called()
                    self.assertEqual(post("service/apply", code="wrong")[0], 409)
                    self.assertEqual(post("service/apply", code=review["code"])[0], 202)
                    worker, record = self.server.vendor_job
                    worker.join(5)
                    self.assertFalse(worker.is_alive())
                    self.assertEqual(json.loads(record.read_text())["status"], "verified")
                    execute.assert_called_once()
                    execute.reset_mock()
                    self.assertEqual(post("service/apply", code=review["code"])[0], 409)
            inspect.side_effect = [str(unit), "/changed.service"]
            status, review = post("service/plan", kind="gateway-stop")
            self.assertEqual(status, 200)
            self.assertEqual(post("workspace/plan")[0], 410)
            self.assertEqual(post("service/apply", code=review["code"])[0], 202)
            worker, record = self.server.vendor_job
            worker.join(5)
            self.assertFalse(worker.is_alive())
            self.assertEqual(json.loads(record.read_text())["status"], "failed")
            execute.assert_not_called()

            for slot, request, old, supported in (
                ("legacy-gateway-migrate", {"remove": False}, {"removeOnly": False}, {"removeOnly": True}),
                ("prerequisite", {"kind": "group"}, {"kind": "group"}, {"kind": "linger"}),
            ):
                for plan in (old, supported):
                    self.server.plans[slot] = ("prior", plan)
                    self.assertEqual(post(slot + "/plan", **request)[0], 410)
                    self.assertEqual(slot in self.server.plans, plan == supported)
            terminal.assert_not_called()

    @patch("hcm.server.subprocess.Popen")
    def test_old_profile_plans_are_revoked_and_independent_data_preserved(self, launch):
        profile = self.home / ".hermes"
        profile.mkdir()
        config = profile / "config.yaml"
        config.write_text("independent")
        self.assertEqual(self.request("/api/inventory")[0], 403)
        self.server.plans["ssh"] = ("keep", {})
        for kind in ("access", "folders", "credentials", "delete", "modify", "dispatch"):
            for operation in ("apply", "plan"):
                self.server.plans[kind] = ("old", {})
                status, _ = self.request(f"/api/agents/{kind}/{operation}", "POST", {"code": "old"}, **self.auth())
                self.assertEqual(status, 410)
                self.assertNotIn(kind, self.server.plans)
                self.assertEqual(self.server.plans["ssh"], ("keep", {}))
                self.assertIsNone(self.server.vendor_job)
        launch.assert_not_called()
        self.assertEqual(config.read_text(), "independent")
        self.assertFalse((self.home / "hermes-work").exists())

    def test_report_exports_only_sanitized_operation_status(self):
        state = self.server.workspace.state
        record = state / ("privilege-" + "c" * 64 + ".json")
        record.write_text(json.dumps({"status": "failed", "message": "synthetic-private-value",
                                      "plan": {"kind": "managed", "operation": "restore", "environment": "synthetic-private-role"},
                                      "completed": [["synthetic-private-argument"]], "remaining": [["other"]]}))
        record.chmod(0o600)
        self.assertEqual(self.request("/api/report")[0], 403)
        status, payload = self.request("/api/report", **self.auth())
        self.assertEqual(status, 200)
        row, = payload["operations"]
        self.assertRegex(row.pop("updatedAt"), r"^\d{4}-\d{2}-\d{2}T")
        self.assertEqual(row, {"category": "privilege", "id": "cccccccccccc", "operation": "Restore managed data",
                              "status": "failed", "completed": 1, "remaining": 1})
        self.assertNotIn("synthetic-private", json.dumps(payload))

    def test_retired_setup_endpoints_refuse_old_plans(self):
        state = self.server.workspace.state
        launcher = self.home / ".local/bin/hermes-agent-setup"
        launcher.parent.mkdir(parents=True)
        launcher.write_bytes(b"# owner modified helper\n")
        profiles = self.home / ".hermes/profiles"
        profiles.mkdir(parents=True)
        before = profiles.stat().st_mtime_ns
        for kind in ("create", "tooling"):
            self.server.plans[kind] = ("old-approval", {"name": "retired-fixture"})
            path = f"/api/agents/{kind}"
            self.assertEqual(self.request(path + "/apply", "POST", {"code": "old-approval"}, **self.auth())[0], 410)
            self.assertNotIn(kind, self.server.plans)
            self.assertEqual(self.request(path + "/plan", "POST", {}, **self.auth())[0], 410)
        self.assertEqual(list(state.glob("agent-operation-*")), [])
        self.assertEqual(profiles.stat().st_mtime_ns, before)
        self.assertEqual(launcher.read_bytes(), b"# owner modified helper\n")
        self.assertEqual(self.request("/api/prerequisite/plan", "POST", {"kind": "group"}, **self.auth())[0], 410)

    def test_retired_result_urls_are_absent_during_active_operations(self):
        state = self.server.workspace.state
        pending = state / "result.json"
        pending.write_text('{"status":"pending"}')
        self.server.popup = SimpleNamespace(poll=lambda: None), pending
        self.server.vendor_job = threading.current_thread(), pending
        for operation in ("wsl", "wsl-restore", "ssh", "ssh-remove", "agent-sandbox",
                          "legacy-model-migrate", "legacy-gateway-migrate", "hermes", "hermes-upgrade", "agents", "studio-upgrade", "hcm-update"):
            with self.subTest(operation=operation):
                self.assertEqual(self.request(f"/api/{operation}/result", **self.auth())[0], 404)
        for operation in ("managed", "docker", "prerequisite", "service", "models",
                          "maintenance", "desktop"):
            with self.subTest(operation=operation):
                status, result = self.request(f"/api/{operation}/result", **self.auth())
                self.assertEqual(status, 200, result)
                self.assertEqual(result["status"], "pending")

    def test_retired_host_installers_and_services_leave_home_untouched(self):
        for action in ("hermes", "hermes-upgrade"):
            for operation in ("plan", "apply"):
                path = f"/api/{action}/{operation}"
                body = {"code": "a" * 64} if operation == "apply" else {}
                self.assertEqual(self.request(path, "POST", body, **self.auth())[0], 410)
        for kind in ("engine", "desktop"):
            self.assertEqual(self.request("/api/service/plan", "POST", {"kind": kind}, **self.auth())[0], 409)
        self.assertEqual(self.request("/api/service/apply", "POST", {"code": "a" * 64}, **self.auth())[0], 409)
        self.assertFalse((self.home / ".hermes").exists())
        self.assertFalse((self.home / ".local/bin/hermes").exists())

    def test_old_maintenance_and_studio_endpoints_refuse_plans_and_apply(self):
        for action in ("retire-copies", "windows-key-remove", "hermes-restore", "hermes-remove", "gateway-remove"):
            with self.subTest(action=action):
                self.assertEqual(self.request("/api/maintenance/plan", "POST", {"action": action}, **self.auth())[0], 409)
                self.server.plans["maintenance"] = ("old-code", {"action": action})
                self.assertEqual(self.request("/api/maintenance/apply", "POST", {"code": "old-code"}, **self.auth())[0], 409)
        for family in ("studio-remove", "studio-upgrade"):
            for stage in ("plan", "apply"):
                self.assertEqual(self.request(f"/api/{family}/{stage}", "POST", {"code": "old-code"}, **self.auth())[0], 404)
        self.assertIsNone(self.server.vendor_job)

    def test_retired_gateway_actions_leave_independent_gateway_alone(self):
        unit = self.home / ".config/systemd/user/hermes-gateway.service"
        unit.parent.mkdir(parents=True)
        unit.write_text("existing independent gateway")
        self.server.plans["unrelated"] = ("prior", {})
        service = self.enterContext(patch("hcm.server.services.preview"))
        maintenance = self.enterContext(patch("hcm.server.maintenance.preview"))
        for path, payload, result in [
            ("legacy-gateway-migrate", {"remove": False}, 410),
            ("service", {"kind": "gateway-install"}, 409),
            ("service", {"kind": "gateway-start"}, 409),
            ("service", {"kind": "gateway-restart"}, 409),
            ("service", {"kind": "gateway-repair"}, 409),
            ("maintenance", {"action": "gateway-repair"}, 409),
        ]:
            with self.subTest(path=path, payload=payload):
                status, _ = self.request("/api/" + path + "/plan", "POST", payload, **self.auth())
                self.assertEqual(status, result)
                self.assertEqual(self.server.plans, {"unrelated": ("prior", {})})
                self.assertEqual(unit.read_text(), "existing independent gateway")
                self.assertFalse((self.home / ".hermes").exists())
        service.assert_not_called()
        maintenance.assert_not_called()
