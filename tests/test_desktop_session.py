"""Exercise native backend handoff and the actual protected API listener."""
import base64
import fcntl
import hashlib
import json
from pathlib import Path
import secrets
import selectors
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest


class DesktopSessionTest(unittest.TestCase):
    def backend_command(self, *, terminal_fixture=False):
        fixture = ("from hcm import server; server.privileged_terminal = lambda _: '/usr/bin/false'; "
                   if terminal_fixture else "")
        return [sys.executable, "-c",
                fixture + "from pathlib import Path; from sys import argv; "
                "from hcm.desktop_session import serve_desktop; "
                "serve_desktop(Path(argv[1]), Path(argv[2]), 'Native Ubuntu')",
                str(self.home), str(self.state)]

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.home / "state"
        self.state.mkdir(mode=0o700)
        self.backend, self.ready = self.start_backend()
        self.authority = f"127.0.0.1:{self.ready['port']}"

    def start_backend(self, *, terminal_fixture=False):
        # Use the real pipe and backend. Host support is separately checked by
        # desktop_session.main before it enters this session.
        backend = self.enterContext(subprocess.Popen(
            self.backend_command(terminal_fixture=terminal_fixture),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ))
        self.addCleanup(self.finish_backend, backend)
        with selectors.DefaultSelector() as selector:
            selector.register(backend.stdout, selectors.EVENT_READ)
            started = time.monotonic()
            self.assertTrue(selector.select(15),
                            f"Desktop readiness timed out after {time.monotonic() - started:.2f}s (limit 15s)")
            ready = json.loads(backend.stdout.readline(2048))
        self.assertEqual(ready["pid"], backend.pid)
        return backend, ready

    def finish_backend(self, backend):
        backend.stdin.close()
        started = time.monotonic()
        try:
            self.assertEqual(backend.wait(timeout=5), 0)
        except subprocess.TimeoutExpired:
            backend.kill()
            self.fail(f"Desktop pipe shutdown timed out after {time.monotonic() - started:.2f}s (limit 5s)")
        self.assertEqual(backend.stdout.read(2048), b"")

    def request(self, request, *, with_body=False):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        with socket.create_connection(("127.0.0.1", self.ready["port"]), timeout=5) as connection:
            with context.wrap_socket(connection) as peer:
                digest = hashlib.sha256(peer.getpeercert(binary_form=True)).hexdigest()
                self.assertEqual(digest, self.ready["certificateSha256"])
                peer.sendall(request.encode("ascii"))
                with peer.makefile("rb") as response:
                    status = int(response.readline().split()[1])
                    if not with_body:
                        return status
                    while response.readline() not in (b"\r\n", b""):
                        pass
                    return status, json.load(response)

    def test_native_api_requires_origin_and_token_and_never_serves_browser_assets(self):
        path = "/api/workflow/result"
        prefix = f"GET {path} HTTP/1.0\r\nHost: {self.authority}\r\n"
        credentials = f"Origin: hcm://desktop\r\nX-HCM-Token: {self.ready['token']}\r\n"
        self.assertEqual(self.request(prefix + credentials + "\r\n"), 200)
        self.assertEqual(self.request(prefix + "\r\n"), 403)
        self.assertEqual(self.request(prefix + credentials + "X-HCM-Token: duplicate\r\n\r\n"), 403)
        self.assertEqual(self.request(prefix.replace(path, "/") + credentials + "\r\n"), 403)
        self.assertEqual(self.request(prefix.replace(path, "/manager.js") + credentials + "\r\n"), 403)

    def test_ambiguous_framing_is_refused(self):
        path = "/api/workflow/result"
        prefix = (f"GET {path} HTTP/1.0\r\nHost: {self.authority}\r\n"
                  f"Origin: hcm://desktop\r\nX-HCM-Token: {self.ready['token']}\r\n")
        self.assertEqual(self.request(prefix + "Transfer-Encoding: chunked\r\n\r\n"), 403)
        self.assertEqual(self.request(prefix + "Content-Length: 0\r\nContent-Length: 0\r\n\r\n"), 403)
        self.assertEqual(self.request(prefix.replace("HTTP/1.0", "HTTP/1.1") + "\r\n"), 403)

    def test_native_workflow_and_direct_route_never_propose_a_self_update(self):
        credentials = (f"Host: {self.authority}\r\nOrigin: hcm://desktop\r\n"
                       f"X-HCM-Token: {self.ready['token']}\r\nContent-Type: application/json\r\n")
        direct = f"POST /api/hcm-update/plan HTTP/1.0\r\n{credentials}Content-Length: 2\r\n\r\n{{}}"
        self.assertEqual(self.request(direct), 404)
        body = '{"operation":"upgrade"}'
        status, plan = self.request(f"POST /api/workflow/plan HTTP/1.0\r\n{credentials}"
                                    f"Content-Length: {len(body)}\r\n\r\n{body}", with_body=True)
        self.assertEqual(status, 200)
        self.assertFalse(any(step["kind"] == "hcm" for step in plan["steps"]))
        self.assertNotIn("eligible", plan["components"]["hcm"])

    def test_contending_backend_publishes_no_readiness(self):
        competing = subprocess.run(self.backend_command(), input=b"", capture_output=True, timeout=10)
        self.assertEqual(competing.returncode, 1)
        self.assertEqual(competing.stdout, b"")
        self.assertIn(b"HCM already owns this session", competing.stderr)

    def test_replacement_backend_rejects_previous_token_and_approval(self):
        def post(route, payload, token):
            body = json.dumps(payload)
            request = (f"POST /api/managed/{route} HTTP/1.0\r\nHost: {self.authority}\r\n"
                       f"Origin: hcm://desktop\r\nX-HCM-Token: {token}\r\n"
                       f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n{body}")
            return self.request(request, with_body=True)

        # Simulate terminal availability only. A real terminal must never be
        # launched by this test, even if stale approval is accepted by mistake.
        self.finish_backend(self.backend)
        self.backend, original = self.start_backend(terminal_fixture=True)
        self.ready = original
        self.authority = f"127.0.0.1:{original['port']}"
        status, plan = post("plan", {"operation": "inspect-storage"}, original["token"])
        self.assertEqual(status, 200)
        self.assertEqual(plan["operation"], "inspect-storage")
        old_code = plan["code"]
        self.finish_backend(self.backend)
        self.backend, self.ready = self.start_backend(terminal_fixture=True)
        self.authority = f"127.0.0.1:{self.ready['port']}"
        self.assertNotEqual(self.ready["token"], original["token"])
        self.assertNotEqual(self.ready["certificateSha256"], original["certificateSha256"])

        status, fresh_plan = post("plan", {"operation": "inspect-storage"}, self.ready["token"])
        self.assertEqual(status, 200)
        self.assertNotEqual(fresh_plan["code"], old_code)
        self.assertEqual(post("apply", {"code": fresh_plan["code"]}, original["token"])[0], 403)
        status, refusal = post("apply", {"code": old_code}, self.ready["token"])
        self.assertEqual(status, 409)
        self.assertIn("Review this plan", refusal["error"])
        self.assertEqual(list(self.state.glob("privilege-*.json")), [])
        self.assertIsNone(self.backend.poll())

    def post(self, route, payload):
        body = json.dumps(payload)
        return self.request(f"POST /api/{route} HTTP/1.0\r\nHost: {self.authority}\r\n"
                            f"Origin: hcm://desktop\r\nX-HCM-Token: {self.ready['token']}\r\n"
                            f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n{body}",
                            with_body=True)

    def test_late_cancellation_cannot_open_exit_or_apply_another_review(self):
        self.finish_backend(self.backend)
        self.backend, self.ready = self.start_backend(terminal_fixture=True)
        self.authority = f"127.0.0.1:{self.ready['port']}"

        def review():
            status, plan = self.post("managed/plan", {"operation": "inspect-storage"})
            self.assertEqual(status, 200)
            return {"family": "managed", "code": plan["code"]}

        old, fresh = review(), review()
        self.assertNotEqual(old, fresh)
        for stale in (old, dict(fresh, family="desktop")):
            self.assertEqual(self.post("review/cancel", stale), (200, {"status": "cancelled"}))
            for route in ("native/quit-check", "native/quit"):
                self.assertEqual(self.post(route, {})[0], 409)
        self.assertEqual(self.post("review/cancel", fresh), (200, {"status": "cancelled"}))
        self.assertEqual(self.post("managed/apply", {"code": fresh["code"]})[0], 409)
        self.assertFalse(list(self.state.glob("privilege-*.json")))
        self.assertEqual(self.post("native/quit-check", {}), (200, {"status": "idle"}))
        self.assertEqual(self.post("native/quit", {})[0], 200)

    def test_rescan_after_restart_seals_late_start_and_keeps_activity(self):
        from hcm import privilege
        plan = {"kind": "docker", "nonce": "delayed"}
        code = privilege.code_for(plan)
        record = self.state / f"privilege-{code}.json"
        privilege.write_record(record, {"status": "pending", "plan": plan}, durable=True)
        self.finish_backend(self.backend)
        self.backend, self.ready = self.start_backend()
        self.authority = f"127.0.0.1:{self.ready['port']}"
        self.assertEqual(self.post("native/quit-check", {})[0], 409)
        with privilege.writer_gate(self.state):
            self.assertEqual(self.post("native/rescan", {})[0], 409)
        self.assertFalse((self.state / ("claim-" + code)).exists())
        self.assertEqual(self.post("native/rescan", {})[0], 200)
        self.assertTrue((self.state / ("claim-" + code)).exists())
        self.assertEqual(json.loads(record.read_text())["status"], "interrupted")
        from hcm.discovery import operation_records
        self.assertIn(("privilege", code[:12], "interrupted"),
                      [(kind, ident, entry["status"]) for kind, ident, entry, _ in operation_records(self.state)])
        self.assertEqual(self.post("native/quit-check", {})[0], 200)
        self.assertEqual(self.post("native/quit", {})[0], 200)

    def test_check_again_works_while_a_desktop_is_open(self):
        from hcm import privilege
        plan = {"kind": "docker", "nonce": "stranded"}
        record = self.state / f"privilege-{privilege.code_for(plan)}.json"
        for role in ("local", "cloud"):
            lock = self.state / f"desktop-{role}.lock"
            lock.touch(mode=0o600, exist_ok=True)
            with lock.open("rb") as holder:
                fcntl.flock(holder, fcntl.LOCK_EX)
                self.assertEqual(self.post("native/rescan", {}), (200, {"status": "checked"}))
                privilege.write_record(record, {"status": "pending", "plan": plan}, durable=True)
                status, refusal = self.post("native/rescan", {})
                self.assertEqual(status, 409)
                self.assertIn(role.title(), refusal["error"])
            record.unlink()

    def test_quit_refuses_an_independent_role_then_stops_after_release(self):
        request = (f"POST /api/native/quit HTTP/1.0\r\nHost: {self.authority}\r\n"
                   f"Origin: hcm://desktop\r\nX-HCM-Token: {self.ready['token']}\r\n"
                   "Content-Type: application/json\r\nContent-Length: 2\r\n\r\n{}")
        check = request.replace("/api/native/quit ", "/api/native/quit-check ")
        self.assertEqual(self.request(check, with_body=True), (200, {"status": "idle"}))
        self.assertIsNone(self.backend.poll())
        for role in ("local", "cloud"):
            lock = self.state / f"desktop-{role}.lock"
            lock.touch(mode=0o600, exist_ok=True)
            with lock.open("rb") as holder:
                fcntl.flock(holder, fcntl.LOCK_EX)
                status, body = self.request(request, with_body=True)
                self.assertEqual(status, 409)
                self.assertIn(role.title(), body["error"])
                self.assertEqual(self.request(check, with_body=True), (status, body))
                self.assertIsNone(self.backend.poll())
        self.assertEqual(self.request(request), 200)
        started = time.monotonic()
        try:
            self.assertEqual(self.backend.wait(timeout=5), 0)
        except subprocess.TimeoutExpired:
            self.fail(f"Native quit timed out after {time.monotonic() - started:.2f}s (limit 5s)")

    def test_quit_refuses_unverified_durable_work(self):
        record = self.state / ("privilege-" + "a" * 64 + ".json")
        record.touch(mode=0o600)
        record.write_text('{"status":"pending"}')
        request = (f"POST /api/native/quit HTTP/1.0\r\nHost: {self.authority}\r\n"
                   f"Origin: hcm://desktop\r\nX-HCM-Token: {self.ready['token']}\r\n"
                   "Content-Type: application/json\r\nContent-Length: 2\r\n\r\n{}")
        self.assertEqual(self.request(request), 409)
        self.assertEqual(json.loads(record.read_text())["status"], "pending")
        record.write_text('{"status":"wrong"}')
        self.assertEqual(self.request(request), 409)
        record.write_text('{"status":"verified"}')
        record.chmod(0o644)
        self.assertEqual(self.request(request), 409)
        record.chmod(0o600)
        self.assertEqual(self.request(request), 200)

    def test_parent_eof_waits_for_an_admitted_connection(self):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        with socket.create_connection(("127.0.0.1", self.ready["port"]), timeout=5) as connection:
            with context.wrap_socket(connection) as peer:
                self.backend.stdin.close()
                request = (f"GET /api/workflow/result HTTP/1.0\r\nHost: {self.authority}\r\n"
                           f"Origin: hcm://desktop\r\nX-HCM-Token: {self.ready['token']}\r\n\r\n")
                peer.sendall(request.encode("ascii"))
                with peer.makefile("rb") as response:
                    self.assertEqual(int(response.readline().split()[1]), 200)

    @unittest.skipUnless(shutil.which("node"), "Node is required for the desktop host connection")
    def test_pinned_read_during_slow_adoption(self):
        self.finish_backend(self.backend)
        marker = self.state / "checking"
        def command(**kwargs):
            return [sys.executable, "-c", """
from pathlib import Path
import sys, time
from hcm import desktop_session, server
home, state = map(Path, sys.argv[1:])
desktop_session.__file__ = str(home / "hcm/desktop_session.py")
(home / "managed-tools").mkdir()
server.inventory.managed_installation = lambda: "Installed"
def slow(app):
    (state / "checking").touch()
    for _ in range(120):
        if (state / "finish").exists():
            return
        time.sleep(.1)
server.adopt_managed_tools = slow
desktop_session.serve_desktop(home, state, "Native Ubuntu")
""", str(self.home), str(self.state)]
        self.backend_command = command
        backend, ready = self.start_backend()
        try:
            deadline = time.monotonic() + 4
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertTrue(marker.exists())
            probe = """const ready = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
require("./desktop/session-request.cjs").sessionRequest(ready, "/api/workflow/result")
.then(reply => console.log(reply.status));"""
            result = subprocess.run(["node", "-e", probe], input=json.dumps(ready),
                                    capture_output=True, text=True, timeout=5, check=True)
            self.assertEqual(result.stdout.strip(), "200")
        finally:
            (self.state / "finish").touch()

    def test_import_survives_a_relay_that_closes_both_directions_together(self):
        """Windows reaches WSL through a relay that drops the reply once the client ends its side."""
        from hcm import server as host
        from hcm.desktop_session import session_tls

        def pump(source, target):
            try:
                while data := source.recv(65536):
                    target.sendall(data)
            except OSError:
                pass
            for end in (source, target):
                try:
                    end.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        def relay(listener, port):
            while True:
                try:
                    client, _ = listener.accept()
                except OSError:
                    return
                upstream = socket.create_connection(("127.0.0.1", port), timeout=10)
                for end in (client, upstream):
                    self.addCleanup(end.close)
                for pair in ((client, upstream), (upstream, client)):
                    threading.Thread(target=pump, args=pair, daemon=True).start()

        probe = r"""
const fs = require('node:fs');
const { importPortableZip } = require('./desktop/session-request.cjs');
const session = JSON.parse(fs.readFileSync(0, 'utf8'));
(async () => {
    const handle = await fs.promises.open(session.file);
    const size = (await handle.stat({ bigint: true })).size;
    const send = (reference, selection) => importPortableZip(session, reference.repeat(64), 'portable-inspect', 'fixture.zip', selection);
    const file = await send('a', { handle, size, unchanged: async () => true });
    const bytes = await send('b', { bytes: Buffer.from('held in memory'), size: 14n });
    await handle.close();
    process.stdout.write(JSON.stringify([file.status, bytes.status]));
})().catch(error => { process.stderr.write(error.message); process.exitCode = 1; });
"""
        context, pin = session_tls()
        selected = self.home / "fixture.zip"
        selected.write_bytes(bytes(range(256)) * 4096)
        state = self.home / "relay-state"
        state.mkdir(mode=0o700)
        with host.LocalServer(self.home, state, "WSL2 Ubuntu", desktop_tls=context) as app, \
                socket.create_server(("127.0.0.1", 0)) as listener:
            port = listener.getsockname()[1]
            app.authority = f"127.0.0.1:{port}"
            for target, args in ((app.serve_forever, ()), (relay, (listener, app.server_port))):
                threading.Thread(target=target, args=args, daemon=True).start()
            try:
                session = {"port": port, "certificateSha256": pin, "token": app.token, "file": str(selected)}
                result = subprocess.run(["node", "-e", probe], input=json.dumps(session),
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual((result.returncode, result.stdout), (0, "[201,201]"), result.stderr)
                # Bytes past the framed length are still refused.
                data = b"fixture"
                body = data + hashlib.sha256(data).hexdigest().encode() + b"\n"
                for extra, status in ((b"", 201), (b"x", 409)):
                    head = "\r\n".join((
                        "POST /api/transfers/import HTTP/1.0", "Host: " + app.authority, "Origin: hcm://desktop",
                        "X-HCM-Token: " + app.token, "X-HCM-Transfer-Reference: " + secrets.token_hex(32),
                        "X-HCM-Transfer-Direction: import", "X-HCM-Transfer-Consumer: portable-zip",
                        "X-HCM-Transfer-Operation: portable-inspect", "Content-Type: application/octet-stream",
                        f"Content-Length: {len(body)}", f"X-HCM-Transfer-Length: {len(data)}",
                        "X-HCM-Transfer-Name: " + base64.b64encode(b"fixture.zip").decode(), "", ""))
                    client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                    client.check_hostname = False
                    client.verify_mode = ssl.CERT_NONE
                    with socket.create_connection(("127.0.0.1", port), timeout=10) as raw, client.wrap_socket(raw) as peer:
                        peer.sendall(head.encode() + body + extra)
                        with peer.makefile("rb") as response:
                            self.assertEqual(int(response.readline().split()[1]), status)
            finally:
                app.shutdown()

    def test_node_checks_the_pipe_pin_before_sending_the_request(self):
        probe = r"""
const fs = require('node:fs');
const { sessionRequest } = require('./desktop/session-request.cjs');
const ready = JSON.parse(fs.readFileSync(0, 'utf8'));
async function check() {
    const get = await sessionRequest(ready, '/api/workflow/result');
    const refused = await sessionRequest(ready, '/api/workflow/plan', {});
    let checks = 0;
    const stale = await sessionRequest(ready, '/api/native/quit', {}, () => ++checks === 1)
        .then((response) => response.status, (error) => error.code);
    process.stdout.write(JSON.stringify([get.status, refused.status, stale, checks]));
}
check().catch((error) => { process.stderr.write(error.code || 'unknown'); process.exitCode = 1; });
"""
        correct = subprocess.run(["node", "-e", probe], input=json.dumps(self.ready),
                                 capture_output=True, text=True, timeout=15)
        self.assertEqual(correct.returncode, 0, correct.stderr)
        self.assertEqual(json.loads(correct.stdout), [200, 409, "HCM_SESSION_CHANGED", 2])
        self.assertIsNone(self.backend.poll())
        wrong = subprocess.run(["node", "-e", probe],
                               input=json.dumps({**self.ready, "certificateSha256": "0" * 64}),
                               capture_output=True, text=True, timeout=15)
        self.assertEqual(wrong.returncode, 1)
        self.assertEqual(wrong.stdout, "")
        self.assertEqual(wrong.stderr, "HCM_PIN_MISMATCH")
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as unavailable:
            unavailable.bind(("127.0.0.1", 0))
            refused = subprocess.run(["node", "-e", probe],
                                     input=json.dumps({**self.ready, "port": unavailable.getsockname()[1]}),
                                     capture_output=True, text=True, timeout=15)
        self.assertEqual(refused.returncode, 1)
        self.assertEqual(refused.stdout, "")
        self.assertEqual(refused.stderr, "HCM_LISTENER_UNAVAILABLE")
