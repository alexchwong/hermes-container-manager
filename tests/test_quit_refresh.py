"""Race the authenticated desktop endpoints against real pending reads."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import io
from email.message import Message
import http.client
from pathlib import Path
import ssl
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from hcm.desktop_session import session_tls
from hcm.server import Handler, LocalServer


class QuitRefreshTest(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        state = home / "state"
        state.mkdir(mode=0o700)
        context, _ = session_tls()
        # Hold the authenticated response at a known point, independent of
        # host package discovery time and the runner's installed programs.
        self.enterContext(patch("hcm.server.inventory.scan", return_value={}))
        self.release = threading.Event()
        self.started = threading.Event()
        self.quitting = threading.Event()
        case = self

        class HeldReply(Handler):
            def reply_headers(self, *args, **kwargs):
                if self.command == "GET":
                    case.started.set()
                    if not case.release.wait(8):
                        raise AssertionError("Held GET reply timed out after 8s (limit 8s)")
                super().reply_headers(*args, **kwargs)

        class ObservedServer(LocalServer):
            def prepare_native_quit(self, **kwargs):
                case.quitting.set()
                super().prepare_native_quit(**kwargs)

        self.server = self.enterContext(ObservedServer(home, state, "Native Ubuntu", desktop_tls=context,
                                                      request_handler=HeldReply))
        listener = threading.Thread(target=self.server.serve_forever)
        listener.start()
        self.addCleanup(listener.join, 3)
        self.addCleanup(self.server.shutdown)
        self.pool = self.enterContext(ThreadPoolExecutor(3))
        self.addCleanup(self.release.set)

    def request(self, route):
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        tls.check_hostname = False
        tls.verify_mode = ssl.CERT_NONE
        client = http.client.HTTPSConnection("127.0.0.1", self.server.server_port, context=tls, timeout=10)
        client._http_vsn, client._http_vsn_str = 10, "HTTP/1.0"
        post = route.startswith("native/quit")
        try:
            client.request("POST" if post else "GET", "/api/" + route, b"{}" if post else None,
                           {"Origin": "hcm://desktop", "Host": self.server.authority,
                            "X-HCM-Token": self.server.token, "Content-Type": "application/json"})
            response = client.getresponse()
            response.read()
            return response.status
        finally:
            client.close()

    def hold(self, route):
        self.started.clear()
        self.release.clear()
        self.quitting.clear()
        result = self.pool.submit(self.request, route)
        self.assertTrue(self.started.wait(5), f"{route} reply timed out after 5s (limit 5s)")
        return result

    def test_refresh_drains_before_check_and_commit(self):
        for route in ("inventory", "managed/desktop/local", "managed/desktop/cloud", "models/rescan",
                      "files/status?store=library&path=", "overview"):
            with self.subTest(route=route):
                read = self.hold(route)
                quit_request = self.pool.submit(self.request, "native/quit" if route == "overview" else "native/quit-check")
                self.assertTrue(self.quitting.wait(3), "Quit arrival timed out after 3s (limit 3s)")
                time.sleep(.05)
                self.release.set()
                read.result()
                self.assertEqual(quit_request.result(), 200)

    def test_download_refuses_promptly_then_idle_retry(self):
        content = io.BytesIO(b"sample")
        content.status = 200
        content.headers = Message()
        content.headers["Content-Length"] = "6"
        self.enterContext(patch.object(self.server.file_client, "request", return_value=nullcontext(content)))
        read = self.hold("files/download?store=library&path=sample")
        try:
            for route in ("native/quit-check", "native/quit"):
                start = time.monotonic()
                self.assertEqual(self.request(route), 409)
                elapsed = time.monotonic() - start
                self.assertLess(elapsed, 1, f"{route} took {elapsed:.2f}s (limit 1s)")
        finally:
            self.release.set()
        self.assertEqual(read.result(), 200)
        self.assertEqual(self.request("native/quit"), 200)

    def test_refresh_burst_and_new_review_after_check(self):
        one = self.hold("inventory")
        two = self.hold("overview")
        check = self.pool.submit(self.request, "native/quit-check")
        self.assertTrue(self.quitting.wait(3), "Quit check timed out after 3s (limit 3s)")
        self.release.set()
        one.result()
        two.result()
        self.assertEqual(check.result(), 200)
        self.server.managed_deadline = time.monotonic() + 60
        self.server.plans["managed"] = ("new", {})
        read = self.hold("overview")
        try:
            self.assertEqual(self.request("native/quit"), 409)
        finally:
            self.release.set()
        read.result()
        self.assertTrue(self.server.cancel_plan("managed", "new"))
        self.assertEqual(self.request("native/quit"), 200)

    def test_refresh_timeout_leaves_session_usable(self):
        read = self.hold("overview")
        with patch("hcm.server.REFRESH_DRAIN_SECONDS", .1):
            self.assertEqual(self.request("native/quit"), 409)
        self.release.set()
        read.result()
        self.assertEqual(self.request("overview"), 200)
        self.assertEqual(self.request("native/quit"), 200)
