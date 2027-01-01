import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from hcm.discovery import model_files, pending_operations, profile_assets, windows_payload


class DiscoveryTest(unittest.TestCase):
    def test_windows_status_requires_private_current_evidence_from_this_distro(self):
        state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, WSL_DISTRO_NAME="Ubuntu-24.04"))
        record = state / "windows-status.json"
        fixture = dict(schema=1, distro="Ubuntu-24.04", recordedAt=int(time.time()), apps={})
        record.touch(mode=0o600)
        record.write_text(json.dumps(fixture))
        self.assertEqual(windows_payload(state), fixture)
        for change in ({"distro": "Ubuntu-26.04"}, {"schema": True}, {"apps": []},
                       {"recordedAt": True}, {"recordedAt": 10**500}, {"recordedAt": fixture["recordedAt"] - 3601}):
            record.write_text(json.dumps({**fixture, **change}))
            self.assertTrue(windows_payload(state).startswith("Unknown."))
        record.write_text(json.dumps(fixture))
        evidence = state / "evidence.json"
        record.rename(evidence)
        record.symlink_to(evidence)
        self.assertTrue(windows_payload(state).startswith("Unknown."))
        record.unlink()
        os.mkfifo(record, mode=0o600)
        self.assertTrue(windows_payload(state).startswith("Unknown."))

    def test_inventory_reports_key_names_without_values(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            profile = home / ".hermes/profiles/example"
            profile.mkdir(parents=True)
            (profile / ".env").write_text('export API_KEY="sensitive-fixture-value"\n# DISABLED=secret\n')
            inventory = profile_assets(home, None)
            result = repr(inventory)
            self.assertIn("API_KEY", result)
            self.assertNotIn("sensitive-fixture-value", result)
            self.assertNotIn("DISABLED", result)

    def test_model_inventory_never_follows_symlinks(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            models = home / "models"
            models.mkdir()
            (models / "qwen.gguf").write_bytes(b"fixture")
            (models / "alias.gguf").symlink_to(models / "qwen.gguf")
            self.assertIn("1 model files, 7 bytes", model_files(models))


    def test_pending_operations_report_no_private_plan_content(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            record = state / ("vendor-" + "a" * 64 + ".json")
            record.write_text('{"status":"pending","plan":{"private":"fixture"}}')
            record.chmod(0o600)
            result = pending_operations(state)
            self.assertEqual(len(result), 1)
            self.assertIn("Hermes installation aaaaaaaaaaaa", result[0])
            self.assertNotIn("fixture", result[0])

    def test_closed_route_guidance_follows_the_affected_role_only(self):
        from hcm.discovery import current_findings
        for role in ("cloud", "local"):
            row = dict(role=role, active=False, listening=True, port=12345, connectionIssue="check")
            status = {"checkedAt": 1, "localServers": [row]}
            issue, = current_findings(status)
            self.assertEqual(issue["target"], role)
            self.assertIn("relaunch Hermes", issue["next"])
            self.assertNotIn("12345", str(issue))
            row.update(windows=True, historyIncomplete=True, id="private-canary")
            findings = current_findings(status)
            self.assertIn(issue, findings)
            self.assertEqual([entry["target"] for entry in findings], [role, role])
            self.assertIn("history is incomplete", str(findings))
            self.assertNotIn("private-canary", str(findings))
            self.assertNotIn("12345", str(findings))
            row.pop("historyIncomplete")
            row.update(connectionIssue="link", role="local")
            self.assertIn("LM Link", str(current_findings(status)))
            row.pop("connectionIssue")
            row.update(active=True)
            self.assertEqual(current_findings(status), [])
            status.update(windowsRecheck=True, localServers=[])
            recheck, = current_findings(status)
            self.assertIn("Restart", recheck["next"])

    def test_activity_uses_only_verified_fields_and_orders_records(self):
        import json
        from hcm.discovery import diagnostic_report
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            secret = "<b>private-canary</b>"
            states = ["verified", "cancelled", "failed", "refused", "pending", secret]
            for index, status in enumerate(states):
                path = root / ("privilege-" + str(index)*64 + ".json")
                path.write_text(json.dumps({"status": status, "message": secret, "failure": "helper-port",
                                            "plan": {"kind": "managed", "operation": "dispatch",
                                                     "environment": "local", "profiles": [secret]}}))
                path.chmod(0o600)
                os.utime(path, (100 + index, 100 + index))
            evidence = {"checkedAt": 50, "publication": {"status": "stale"}, "windowsHelper": {"problem": "upload"},
                        "environments": [{"environment": "cloud", "dispatch": [], "launchReason": secret,
                                          "privateServers": {"needApproval": 1, "closed": {"unknown": 1}}}],
                        "networkFindings": ["unsupported", "firewall", "own", "exposure", "inspection", "limited", secret],
                        "localServers": [{"role": "local", "listening": False, "port": 12431, "pending": True}]}
            result = diagnostic_report(root, "Native Ubuntu", evidence)
            self.assertEqual([r["status"] for r in result["operations"]], ["unknown", *states[-2::-1]])
            self.assertTrue(all(r["operation"] == "Kanban dispatch" for r in result["operations"]))
            self.assertEqual({r["target"] for r in result["findings"]}, {"files", "local", "cloud", "dispatch"})
            for forbidden in ("private-canary", "12431", "127.0.0.1", "ss -", "/home/"):
                self.assertNotIn(forbidden, json.dumps(result))
            self.assertIn("stalled", json.dumps(result))
            self.assertIn("listener check was incomplete", json.dumps(result))
            self.assertIn("Only the Windows gateway", json.dumps(result))
            self.assertEqual(diagnostic_report(root, "Native Ubuntu", {"incident": secret})["findings"][0]["target"],
                             "recovery")
