import http.client
import json
from pathlib import Path
import ssl
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hcm import discovery
from hcm.desktop_session import session_tls
from hcm.privilege import write_record
from hcm.server import LocalServer
from hcm.terminal_attention import TerminalAttention


class TerminalAttentionTest(unittest.TestCase):
    def test_expiry_and_session_close_prevent_dispatch(self):
        attention = TerminalAttention()
        expired = attention.reserve("managed", "inspect-recovery", 1, time.monotonic() + 1)
        with patch("hcm.terminal_attention.time.monotonic", return_value=expired.deadline):
            self.assertFalse(attention.acknowledge(expired.id, 1))
            self.assertFalse(attention.wait(expired))
            self.assertFalse(attention.begin(expired))
        attention.finish(expired)
        cancelled = attention.reserve("workflow", "install", 2, time.monotonic() + 1)
        self.assertTrue(attention.acknowledge(cancelled.id, 2))
        self.assertTrue(attention.cancel(cancelled.id, 2))
        self.assertTrue(attention.was_cancelled(cancelled))
        self.assertFalse(attention.begin(cancelled))
        attention.finish(cancelled)
        stopped = attention.reserve("workflow", "install", 2, time.monotonic() + 1)
        attention.stop()
        self.assertFalse(attention.wait(stopped))
        self.assertFalse(attention.begin(stopped))

    def test_native_prerequisite_waits_for_the_exact_authenticated_acknowledgement(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        state = home / "state"
        context, _ = session_tls()
        server = self.enterContext(LocalServer(home, state, "Native Ubuntu", desktop_tls=context))
        listener = threading.Thread(target=server.serve_forever)
        listener.start()
        self.addCleanup(listener.join, 3)
        self.addCleanup(server.shutdown)

        def request(path, data=None, *, authenticated=True):
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            tls.check_hostname = False
            tls.verify_mode = ssl.CERT_NONE
            connection = http.client.HTTPSConnection("127.0.0.1", server.server_port, context=tls, timeout=3)
            try:
                connection._http_vsn = 10
                connection._http_vsn_str = "HTTP/1.0"
                headers = {"Origin": "hcm://desktop", "Host": server.authority}
                if authenticated:
                    headers["X-HCM-Token"] = server.token
                body = None
                if data is not None:
                    body = json.dumps(data).encode()
                    headers["Content-Type"] = "application/json"
                connection.request("POST" if body is not None else "GET", "/api/" + path, body, headers)
                response = connection.getresponse()
                return response.status, json.loads(response.read())
            finally:
                connection.close()

        def finish(command):
            self.assertEqual(command[:4], ["/usr/bin/xterm", "-T", "Hermes Container Manager", "-e"])
            record = server.popup[1]
            completed.append(json.loads(record.read_text())["plan"]["actions"])
            write_record(record, {"status": "verified", "message": "Fixture result."}, durable=True)
            return SimpleNamespace(wait=lambda: 0, poll=lambda: 0)

        def refuse_expired_review(family, review):
            status, expired = request(f"{family}/plan", review)
            self.assertEqual(status, 200, expired)
            with server.lock:
                server.managed_deadline = time.monotonic() - 1
            self.assertEqual(request(f"{family}/apply", {"code": expired["code"]})[0], 409)

        completed = []
        docker = {"packageStates": dict.fromkeys(discovery.DOCKER_PACKAGES, "absent"),
                  "paths": [], "socketState": "absent", "snapState": "absent"}
        with (patch("hcm.server.privileged_terminal", return_value="/usr/bin/xterm"),
              patch("hcm.privilege.invoke", return_value=SimpleNamespace(returncode=1, stdout="")) as query,
              patch.object(discovery, "docker_evidence", return_value=docker),
              patch("hcm.server.subprocess.Popen", side_effect=finish) as launch):
            query.return_value = SimpleNamespace(returncode=0, stdout="installed")
            for kind in ("bubblewrap", "xephyr", "nftables"):
                status, refusal = request("prerequisite/plan", {"kind": kind})
                self.assertEqual(status, 409)
                self.assertIn("already installed", refusal["error"])
            docker["paths"] = ["/usr/local/bin/docker"]
            self.assertEqual(request("docker/plan", {})[0], 409)
            launch.assert_not_called()
            docker["paths"] = []
            query.return_value = SimpleNamespace(returncode=1, stdout="")
            refuse_expired_review("prerequisite", {"kind": "bubblewrap"})
            status, approved = request("prerequisite/plan", {"kind": "bubblewrap"})
            self.assertEqual(status, 200, approved)
            self.assertEqual(request("prerequisite/apply", {"code": approved["code"]})[0], 202)
            status, detail = request("native/attention")
            self.assertEqual(status, 200)
            self.assertEqual((detail["status"], detail["operation"], detail["needsOwner"]), ("pending", "bubblewrap", True))
            ack = {"id": detail["id"], "step": detail["step"]}
            self.assertEqual(request("native/attention", ack, authenticated=False)[0], 403)
            self.assertEqual(request("native/attention", {**ack, "step": ack["step"] + 1})[0], 409)
            self.assertEqual(request("native/attention", {**ack, "command": "fixture"})[0], 409)
            self.assertEqual(request("native/quit", {})[0], 409)
            launch.assert_not_called()
            self.assertEqual(request("native/attention", ack), (200, {"status": "acknowledged"}))
            worker = server.vendor_job[0]
            started = time.monotonic()
            worker.join(timeout=3)
            self.assertFalse(worker.is_alive(), f"Terminal dispatch exceeded 3s (elapsed {time.monotonic() - started:.2f}s)")
            self.assertEqual(request("native/attention", ack)[0], 409)
            self.assertEqual(request("prerequisite/result")[1]["status"], "verified")
            status, approved = request("prerequisite/plan", {"kind": "bubblewrap"})
            self.assertEqual(status, 200, approved)
            self.assertEqual(request("prerequisite/apply", {"code": approved["code"]})[0], 202)
            _, detail = request("native/attention")
            cancel = {"id": detail["id"], "step": detail["step"]}
            self.assertEqual(request("native/attention/cancel", cancel), (200, {"status": "cancelled"}))
            self.assertEqual(request("native/attention", cancel)[0], 409)
            worker = server.vendor_job[0]
            started = time.monotonic()
            worker.join(timeout=3)
            self.assertFalse(worker.is_alive(), f"Terminal cancellation exceeded 3s (elapsed {time.monotonic() - started:.2f}s)")
            self.assertEqual(request("prerequisite/result")[1]["status"], "cancelled")
            launch.assert_called_once()
            self.assertEqual(completed, [[["/usr/bin/apt-get", "install", "-y", "--no-remove", "bubblewrap"]]])

            for kind, package in (("xephyr", "xserver-xephyr"), ("nftables", "nftables"), ("docker", "docker.io")):
                with self.subTest(kind=kind):
                    family = "docker" if kind == "docker" else "prerequisite"
                    review = {} if kind == "docker" else {"kind": kind}
                    refuse_expired_review(family, review)
                    status, approved = request(f"{family}/plan", review)
                    self.assertEqual(status, 200, approved)
                    action = ["/usr/bin/apt-get", "install", "-y", "--no-remove", package]
                    self.assertEqual(approved["actions"], [action])
                    self.assertEqual(request(f"{family}/apply", {"code": approved["code"]})[0], 202)
                    _, detail = request("native/attention")
                    self.assertEqual(detail["operation"], kind)
                    ack = {"id": detail["id"], "step": detail["step"]}
                    self.assertEqual(request("native/attention", ack), (200, {"status": "acknowledged"}))
                    worker = server.vendor_job[0]
                    started = time.monotonic()
                    worker.join(timeout=3)
                    self.assertFalse(worker.is_alive(), f"{kind} dispatch exceeded 3s (elapsed {time.monotonic() - started:.2f}s)")
                    self.assertEqual(request(f"{family}/result")[1]["status"], "verified")
                    self.assertEqual(completed[-1], [action])
                    self.assertEqual(request(f"{family}/apply", {"code": approved["code"]})[0], 409)
            self.assertEqual(launch.call_count, 4)
