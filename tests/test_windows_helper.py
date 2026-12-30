"""How the service, terminal and app use the Windows helper connection. The wire itself is in windows_model_route.py."""
from contextlib import contextmanager, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import threading
import time
import unittest
from unittest.mock import Mock, patch

from hcm import cloud_boundary, managed_guard, managed_inference, managed_runtime, managed_service as service, server
from hcm.vendor_model import HelperClient, HelperClosed, HelperControl, ModelRefused, PairingChanged, WindowsHelper, helper_server

CODE = "a" * 64 + "." + "b" * 43
PAIRING = "e" * 64
SERVER = {"principal": "pc/S-1-5-21-1001", "source": "windows-lmstudio", "path": r"C:\Apps\LM Studio.exe", "sha256": "c" * 64, "port": 1234, "pid": 9, "started": "638"}


class SettlementTraceTest(unittest.TestCase):
    def test_distinguishes_incomplete_history_from_changed_pairing_without_private_data(self):
        from installed_model_route import settlement_trace
        before = dict(servers={}, enabled=False, withdrawnWindows=[10101, 10102], revision="private",
                      windowsHistory={"10101": dict(complete=True, workers=[[777, "private"]]),
                                      "10102": dict(complete=False, workers=[], principal="private")})
        after = dict(before, withdrawnWindows=[10102], revision="updated")
        trace = settlement_trace([10101, 10102], before, after, "Type recheck\nStill reserved: 10102 private")
        self.assertEqual(trace["outcome"], "reserved")
        self.assertTrue(trace["revisionChanged"])
        self.assertEqual(trace["before"]["single"]["workers"], 1)
        self.assertFalse(trace["after"]["single"]["reserved"])
        self.assertTrue(trace["after"]["router"]["reserved"])
        self.assertFalse(trace["after"]["router"]["complete"])
        for value in ("private", "777", "10101", "10102", "updated"):
            self.assertNotIn(value, json.dumps(trace))
        partial = settlement_trace([10101, 10102], before, after,
                                   "Still reserved: 10101. Could not finish checking: 10102 private")
        self.assertEqual(partial["outcome"], "incomplete")
        self.assertNotIn("private", json.dumps(partial))
        changed = settlement_trace([10101, 10102], before, before, "The session or pairing changed.")
        self.assertEqual(changed["outcome"], "changed")
        self.assertFalse(changed["revisionChanged"])


class ExposureEvidenceTest(unittest.TestCase):
    def test_process_report_must_stay_complete_on_the_second_read(self):
        from installed_model_route import confirmed_windows_keys
        full = ["first", "second"]
        read = Mock(side_effect=[full, [], full, ["first", "changed"], full, full])
        with patch("installed_boundary.time.sleep"):
            self.assertEqual(confirmed_windows_keys(read, 2, "windows-llama-cpp"), full)
        self.assertEqual(read.call_count, 6)

    """The order of evidence about a Windows server reserved for Local."""

    def setUp(self):
        self.state = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(service, "STATE", self.state))
        self.route = self.enterContext(patch.object(service, "MODEL_ROUTE", self.state / "model-route.json"))
        self.model = service.RunningModel(Mock(expected={"network": "a" * 64}))
        self.model.mode = "nat"
        self.helper = self.model.helper = Mock()
        self.helper.lock = threading.RLock()
        self.probe = self.enterContext(patch.object(self.model, "probe_exposure"))
        self.reserve({"role": "local", "enabled": True, "source": "windows-lmstudio", "evidence": {"nativePort": 1235}})

    def reserve(self, record):
        managed_guard.durable_record(self.route, record)

    def test_pairing_rechecks_prior_use_only_for_its_own_connected_helper(self):
        helper, guard = self.helper, self.model.guard
        helper.code, helper.lock = object(), threading.RLock()
        helper.state.return_value = "connected"
        helper.status.return_value = "connected", PAIRING
        helper.hold.return_value = PAIRING
        helper.report.return_value = {"servers": []}
        guard.blocked, guard.lock = False, threading.RLock()
        path = self.state / "helper.sock"
        forget = Mock()
        control = HelperControl(path, helper, Mock(), forget, self.model.settle_windows)
        self.addCleanup(control.close)
        self.enterContext(patch.object(service, "HELPER_SOCKET", path))
        self.enterContext(patch.object(service, "CODE", Path(service.__file__).resolve().parents[1]))
        self.enterContext(patch.object(service, "owner_configuration", return_value={"owner": os.getuid()}))
        self.enterContext(patch.dict(os.environ, SUDO_UID=str(os.getuid())))
        self.enterContext(patch.object(service.sys.stdin, "isatty", return_value=True))
        self.enterContext(patch.object(service, "getpass", return_value=CODE))
        self.enterContext(patch.object(cloud_boundary, "network_mode", return_value="nat"))
        self.reserve({"role": "local", "enabled": False, "withdrawnWindows": [1235],
                      "windowsHistory": {"1235": {"principal": SERVER["principal"], "complete": True,
                                                  "workers": [[9, "638"]]}}})
        saved = self.route.read_bytes()
        def pair(expected):
            output = StringIO()
            with redirect_stdout(output), patch("builtins.input") as prompt:
                service.pair_helper("helper-pair")
            prompt.assert_not_called()
            self.assertIn("Windows helper is connected", output.getvalue())
            self.assertIn(expected, output.getvalue())
            self.assertNotIn(CODE, output.getvalue())
            self.assertNotIn("connection failed", output.getvalue())
            forget.assert_not_called()
            self.assertNotIn("private-canary", output.getvalue())
            return output.getvalue()
        for role in ("local", "cloud"):
            self.model.role = role
            pair("Stop both environments")
        self.model.role = None
        with patch.object(service, "pending_maintenance", return_value=True):
            pair("Complete recovery")
        helper.status.side_effect = [("connected", PAIRING), ("connected", PAIRING), ("closed", None)]
        pair("session or pairing changed")
        helper.status.side_effect = None
        helper.compare_workers.assert_not_called()
        helper.compare_workers.return_value = {"principal": SERVER["principal"], "survivor": True}
        pair("Still reserved")
        def race(workers):
            self.model.role = "local"
            return {"principal": SERVER["principal"], "survivor": False}
        helper.compare_workers.side_effect = race
        pair("session or pairing changed")
        self.model.role = None
        self.assertEqual(saved, self.route.read_bytes())
        helper.compare_workers.side_effect = None
        helper.compare_workers.return_value["survivor"] = False
        pair("No access was granted")
        self.assertEqual(managed_guard.private_record(self.route), {"role": "local", "enabled": False})
        exited = helper.compare_workers.return_value
        survivor = dict(exited, survivor=True)
        proof = json.loads(saved)["windowsHistory"]["1235"]
        self.reserve(dict(version=2, role="local", revision="a"*16, enabled=False, servers={},
                          withdrawnWindows=[1235, 1236, 1237, 1238],
                          windowsHistory={str(port): proof for port in (1235, 1236, 1237)}))
        helper.compare_workers.side_effect = [exited, OSError("private-canary"), survivor, exited]
        text = pair("Could not finish checking: 1236")
        self.assertIn("Still reserved: 1237", text)
        self.assertIn("1238", text)
        self.assertIn("pair again", text)
        current = managed_guard.private_record(self.route)
        self.assertEqual(current["withdrawnWindows"], [1236, 1237, 1238])
        self.assertFalse(current["enabled"] or current["servers"])

        helper.compare_workers.reset_mock()
        helper.compare_workers.side_effect = None
        with patch.object(service, "time", wraps=time) as clock:
            clock.monotonic.side_effect = [0, 30, 31, 32]
            text = pair("Could not finish checking: 1236 1237 1238")
        helper.compare_workers.assert_not_called()
        self.assertNotIn("Stop prior workers", text)
        self.assertIn("remain reserved", text)
        self.assertEqual(managed_guard.private_record(self.route), current)
        pair("Still reserved: 1238")
        self.assertEqual(managed_guard.private_record(self.route)["withdrawnWindows"], [1238])
        self.reserve(json.loads(saved))
        helper.compare_workers.side_effect = HelperClosed("private-canary")
        text = pair("Could not finish checking: 1235")
        self.assertNotIn("restart", text.lower())
        self.assertNotIn("Prior Windows use ended", text)
        helper.compare_workers.side_effect = None
        pair("No access was granted")
        helper.report.side_effect = HelperClosed("Window closed.")
        with self.assertRaisesRegex(HelperClosed, "Window closed"):
            pair("connected")

    def test_installed_windows_review_uses_the_same_server_identity_as_the_service(self):
        import pwd
        import installed_model_route as driver
        owner = pwd.getpwuid(os.getuid())
        self.helper.state.return_value = "connected"
        self.helper.report.return_value = {"servers": [{**SERVER, "listeners": ["127.0.0.1"]}]}
        with (patch.object(cloud_boundary, "network_mode", return_value="nat"),
              patch.object(service, "HelperClient", return_value=self.helper),
              patch.object(driver, "MODEL_ROUTE", self.route),
              patch.object(driver, "role_status", return_value={"running": False}),
              patch.object(driver, "installed_assign", side_effect=[None, StopIteration]) as apply):
            candidates = service.windows_candidates(owner.pw_uid, self.helper)
            self.reserve({"version": 2, "servers": candidates})
            with self.assertRaises(StopIteration):
                driver.installed_windows_review(owner, SERVER["port"], "local")
            self.assertEqual(apply.call_args_list[0].args[1], dict.fromkeys(candidates, "neither"))
            self.assertEqual(apply.call_args.args[1], dict.fromkeys(candidates, "local"))
            self.assertEqual(service.assignment_steps(apply.call_args.args[1], candidates, {}, {}), {})

    def running(self):
        self.model.role, self.model.approval = "cloud", ("id", 2, "now")
        self.model.guard.lock = threading.RLock()
        self.model.observation_session = object()
        self.helper.state.return_value = "connected"

    def check(self, **kwargs):
        self.model.recheck_exposure(**kwargs)
        for worker in self.model.observers.values():
            worker.join(5)
            self.assertFalse(worker.is_alive())
        self.assertIsNotNone(self.model.approval)
        self.assertFalse(self.model.failures)
        return self.model.exposure_notice or ""

    def test_paired_report_decides_without_a_probe(self):
        self.running()
        for rows, exposed in (([], False), (["127.0.0.1"], False), (["::1", "127.0.0.1"], False),
                              (["0.0.0.0"], True), (["127.0.0.1", "192.168.1.9"], True), (["::"], True), ([], False)):
            self.helper.report.return_value = {"principal": SERVER["principal"], "servers": [], "bindings": {"1235": rows}}
            with self.subTest(rows=rows):
                notice = self.check(startup=True)
                self.assertEqual("public address" in notice, exposed)
                self.assertEqual(bool(notice), exposed)
        self.probe.assert_not_called()

    def test_invalid_or_interrupted_report_never_becomes_a_limited_negative(self):
        self.running()
        def interrupted(*args, **kwargs):
            self.helper.state.return_value = "waiting"
            raise ConnectionError()
        for error in (HelperClosed("late"), ModelRefused("odd"), ConnectionError(), ValueError(), interrupted):
            self.helper.report.side_effect = error
            self.assertIn("could not check", self.check())
        self.probe.assert_not_called()

    def test_first_and_repeat_limited_checks_use_running_container(self):
        self.running()
        for state in ("closed", "waiting"):
            self.model.observations.clear()
            self.helper.state.return_value = state
            self.probe.reset_mock()
            self.assertFalse(self.check(startup=True))
            self.probe.assert_not_called()
            self.probe.return_value = ["refused"]
            self.assertIn("another Windows address is not tested", self.check(limited=True))
            self.probe.return_value = ["answered"]
            self.assertIn("public address", self.check())
            self.assertEqual([call.args[:2] for call in self.probe.call_args_list], [([1235], "id")] * 2)
            self.probe.side_effect = TimeoutError
            self.assertIn("could not check", self.check())
            self.probe.side_effect = None

    def test_only_servers_reserved_for_local_are_checked(self):
        self.running()
        for record, ports in (({"role": "local", "enabled": False}, []),
                              ({"role": "local", "enabled": True, "source": "lmstudio", "evidence": {}}, []),
                              ({"role": "local", "enabled": False, "withdrawnWindows": [1240]}, [1240])):
            self.reserve(record)
            self.assertEqual(self.model.windows_targets(), ports)
        self.model.mode = None
        self.helper.state.return_value = "closed"
        self.assertFalse(self.check())
        self.probe.assert_not_called()

    def test_ubuntu_listener_and_partial_windows_result_are_independent(self):
        self.running()
        with socket.socket() as sock:
            sock.bind(("0.0.0.0", 0))
            sock.listen()
            port = sock.getsockname()[1]
            self.reserve({"withdrawnWindows": [1235, 1236], "pendingServers": {
                "a": {"role": "local", "source": "ollama", "port": port}}})
            self.helper.report.return_value = {"principal": SERVER["principal"], "bindings": {"1235": ["::"]}}
            notice = self.check()
            for text in ("Windows", "Ubuntu", str(port), "1235", "could not check"):
                self.assertIn(text, notice)
        self.helper.report.return_value["bindings"] = {"1235": [], "1236": ["::1"]}
        self.assertFalse(self.check())

    def test_stalled_observation_never_blocks_stop_or_replaces_new_session(self):
        self.running()
        entered, finish = threading.Event(), threading.Event()
        def delayed(*args, **kwargs):
            entered.set()
            finish.wait(3)
            return {"principal": SERVER["principal"], "bindings": {"1235": ["::"]}}
        self.helper.report.side_effect = delayed
        self.model.recheck_exposure()
        self.assertTrue(entered.wait(1))
        try:
            for _ in range(3):
                self.model.recheck_exposure()
            self.assertEqual(self.helper.report.call_count, 1)
            with self.model.guard.lock:
                self.model.close()
                self.running()
        finally:
            finish.set()
        self.model.observers["Windows"].join(2)
        self.assertFalse(self.model.exposure_notice)

    def test_expired_limited_probe_cannot_delay_renewal_status_or_stop(self):
        self.running()
        entered, resume = threading.Event(), threading.Event()
        def stalled(*args):
            entered.set()
            resume.wait(6)
            return ["answered"]
        model = self.model
        self.helper.state.return_value = "closed"
        self.probe.side_effect = stalled
        model.guard.blocked = False
        model.boundary = Mock()
        peer = ("192.168.1.2", 3456)
        model.guard.runtime.cloud_servers = {"servers": [peer], "localNames": 0, "unread": 0}
        with (patch.object(service, "approved_servers", return_value={peer}),
              patch.object(service, "assess_servers", return_value={peer: ("private", "ollama")}),
              patch.object(service, "remember_cloud_ports"),
              patch.object(model, "verify_cloud_provider")):
            try:
                model.recheck_exposure(limited=True)
                self.assertTrue(entered.wait(1))
                for _ in range(3):
                    model.renew_servers()
                    model.check_boundary()
                    self.assertEqual(model.server_status()["approved"], 1)
                    model.recheck_exposure()
                self.assertEqual(model.boundary.permit.call_count, 3)
                self.assertEqual(model.boundary.check.call_count, 3)
                self.assertEqual(self.probe.call_count, 1)
                model.observation_limits["Windows"].join(4.5)
                self.assertIn("could not check", model.exposure_notice)
                self.assertFalse(model.failures)
                with model.guard.lock:
                    model.close()
            finally:
                resume.set()
                model.observers["Windows"].join(1)
        self.assertFalse(model.exposure_notice)

    def test_expired_wait_keeps_the_window_that_connected_during_the_check(self):
        from hcm.vendor_model import WindowsHelper

        helper = WindowsHelper()
        helper.code = ("a" * 64, "b" * 43)
        helper.expires = time.monotonic() - 1
        current, window = socket.socketpair()
        real_release = helper.release

        def connected(wait):
            with helper.lock:
                helper.code = ("c" * 64, "d" * 43)
                helper.expires = None
                helper.idle.append(current)
            real_release(wait)

        with window, patch.object(helper, "release", side_effect=connected):
            try:
                self.assertEqual(helper.state(), "connected")
                self.assertEqual(helper.idle, [current])
            finally:
                real_release()

    def test_progress_cannot_extend_the_helper_deadline(self):
        from hcm.vendor_model import WindowsHelper
        helper = WindowsHelper()
        helper.code = ("a"*64, "b"*43)
        ours, theirs = socket.socketpair()
        helper.idle.append(ours)
        with theirs:
            def slow():
                theirs.recv(4096)
                for _ in range(12):
                    try:
                        theirs.sendall(b" ")
                    except OSError:
                        return
                    time.sleep(.02)
            worker = threading.Thread(target=slow)
            worker.start()
            started = time.monotonic()
            with self.assertRaises(TimeoutError):
                helper.report([1235], deadline=started + .08)
            self.assertLess(time.monotonic() - started, .2)
            worker.join(1)
        self.assertFalse(helper.active)

    def test_older_windows_approval_needs_the_new_helper(self):
        with self.assertRaisesRegex(PermissionError, "server assignments"):
            self.model.check_local_routes({"role": "local", "enabled": True, "source": "windows-lmstudio",
                                           "secret": "s", "pairing": CODE, "evidence": {"port": 12431, "model": "m"}})
        self.helper.report.assert_not_called()

    def test_code_survives_only_a_restart_and_goes_on_withdrawal(self):
        self.helper.code = tuple(CODE.split("."))
        self.model.remember_helper()
        path = self.state / service.HELPER_CODE
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        following = service.RunningModel(self.model.guard)
        following.mode, following.helper = "nat", Mock()
        following.helper.lock = threading.RLock()
        following.resume_helper()
        following.helper.hold.assert_called_once_with(CODE)
        following.mode = "mirrored"
        following.helper.hold.reset_mock()
        with patch.object(cloud_boundary, "network_mode", return_value="mirrored"):
            following.resume_helper()
        following.helper.hold.assert_not_called()
        managed_guard.durable_record(path, {"code": CODE})
        following.mode = "nat"
        following.resume_helper()
        following.helper.hold.assert_not_called()
        self.assertFalse(path.exists())
        self.model.forget_helper()
        self.assertFalse(path.exists())


class HelperControlTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "helper.sock"
        self.helper = Mock()
        self.helper.lock = threading.RLock()
        self.helper.status.return_value = "connected", PAIRING
        self.helper.hold.return_value = PAIRING
        self.saved, self.forgotten = Mock(), Mock()
        control = HelperControl(self.path, self.helper, self.saved, self.forgotten)
        self.addCleanup(control.close)
        self.client = HelperClient(self.path)

    def test_terminal_operations_and_plain_refusals(self):
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.client.pair(CODE), PAIRING)
        self.assertEqual(self.client.state(PAIRING), "connected")
        self.saved.assert_called_once()
        self.helper.report.return_value = {"servers": [], "bindings": {}}
        self.assertEqual(self.client.report(), {"servers": [], "bindings": {}})
        self.helper.link.return_value = True
        self.assertTrue(self.client.link(SERVER, "a" * 64, time.monotonic() + 5))
        self.assertFalse(self.client.link(SERVER, "a" * 64, time.monotonic() - 1))
        self.helper.link.assert_called_once()
        self.client.unpair(PAIRING)
        self.forgotten.assert_called_once_with(PAIRING)
        self.helper.report.side_effect = HelperClosed("Window closed.")
        with self.assertRaisesRegex(HelperClosed, "Window closed"):
            self.client.report()
        self.helper.report.side_effect = OSError("private detail")
        with self.assertRaises(ModelRefused) as refused:
            self.client.report()
        self.assertNotIn("private detail", str(refused.exception))

    def test_pairing_and_disconnect_are_bound_to_the_same_window(self):
        helper = WindowsHelper(port=0)
        self.addCleanup(helper.release)
        path = self.path.with_name("real-helper.sock")
        control = HelperControl(path, helper, Mock(), lambda pairing: helper.release(pairing=pairing))
        self.addCleanup(control.close)
        client = HelperClient(path)
        first = client.pair(CODE)
        self.assertEqual(helper.status(), ("waiting", None))
        with helper.lock:
            helper.expires = time.monotonic() - 1
        second = client.pair(CODE)
        self.assertNotEqual(first, second)
        self.assertNotIn(second, CODE)
        mine, window = socket.socketpair()
        self.addCleanup(window.close)
        with helper.lock:
            helper.idle.append(mine)
            helper.expires = None
        self.assertEqual(helper.status(), ("connected", second))
        with self.assertRaises(PairingChanged):
            client.unpair(first)
        with self.assertRaises(PairingChanged):
            client.pair(CODE, first)
        with self.assertRaises(PairingChanged):
            client.pair(CODE)
        self.assertEqual(client.state(first), "closed")
        self.assertEqual(client.state(second), "connected")
        third = client.pair(CODE, second)
        self.assertEqual(client.state(second), "closed")
        self.assertEqual(client.state(third), "waiting")
        with self.assertRaises(PairingChanged):
            client.unpair(second)
        self.assertEqual(client.unpair(third), "closed")
        self.assertEqual(helper.status(), ("closed", None))

    def test_stalled_upload_is_reported_and_never_retried(self):
        from hcm.vendor_model import WindowsHelper, UploadStalled, HelperRequest
        helper = WindowsHelper()
        ours, theirs = socket.socketpair()
        self.addCleanup(ours.close)
        self.addCleanup(theirs.close)
        helper.idle.append(ours)
        helper.code = "synthetic"

        @contextmanager
        def open_server(length):
            with helper.session() as sock:
                yield sock, SERVER
        request = HelperRequest(1234, open_server, lambda _: None)
        request.send(b"fixture")
        with patch("hcm.vendor_model.send_all", side_effect=UploadStalled("test")) as send:
            with self.assertRaises(UploadStalled):
                request.getresponse()
            request.finish()
        send.assert_called_once()
        self.assertEqual(helper.problem, "upload")
        self.assertFalse(helper.active)

    def test_request_and_reply_pass_through_once(self):
        ours, theirs = socket.socketpair()
        self.addCleanup(ours.close)

        @contextmanager
        def serve(name, length):
            self.assertEqual((name, length), ("windows-lmstudio/1234", 5))
            yield theirs, SERVER
            theirs.close()
        self.helper.serve = serve
        with self.client.serve("windows-lmstudio/1234", 5) as (sock, identity):
            self.assertEqual(identity, SERVER)
            sock.sendall(b"hello")
            self.assertEqual(ours.recv(16), b"hello")
            ours.sendall(b"reply")
            ours.shutdown(socket.SHUT_WR)
            self.assertEqual(sock.recv(16), b"reply")
            self.assertEqual(sock.recv(16), b"")

    def test_another_user_is_ignored(self):
        with patch("hcm.vendor_model.os.geteuid", return_value=os.geteuid() + 1), self.assertRaises((OSError, ValueError)):
            self.client.state()
        self.helper.state.assert_not_called()

    def test_descriptions_are_checked(self):
        helper_server(SERVER)
        for change in ({"source": "other"}, {"port": "1234"}, {"sha256": "C" * 64}, {"pid": 0}, {"path": "a\nb"}, {"extra": 1}):
            with self.subTest(change=change), self.assertRaises(ModelRefused):
                helper_server({**SERVER, **change})


class OpenHelperTest(unittest.TestCase):
    SCRIPT = "\\\\wsl.localhost\\Ubuntu\\home\\o'neil\\hcm\\hermes-config-manager-windows.ps1"

    def run_as(self, *, interop="enabled\n", policy=0, drives=True):
        def run(argv, **options):
            if argv[0] == "/usr/bin/wslpath":
                if argv[1] == "-u" and not drives:
                    raise subprocess.CalledProcessError(1, argv)
                return SimpleNamespace(stdout=(self.SCRIPT if argv[1] == "-w" else "/bin/true") + "\n")
            self.started.append(argv)
            return SimpleNamespace(returncode=policy)
        self.started = []
        self.enterContext(patch.object(server.subprocess, "run", side_effect=run))
        self.enterContext(patch.object(Path, "read_text", return_value=interop))

    def test_one_fixed_command_opens_a_window(self):
        self.run_as()
        self.assertTrue(server.windows_helper()["opens"])
        self.assertEqual(self.started, [])
        self.assertEqual(server.windows_helper(start=True), {"status": "opened"})
        (program, *options, command), = self.started
        self.assertEqual((program, options), ("/bin/true", ["-NoProfile", "-NonInteractive", "-Command"]))
        self.assertTrue(command.startswith("Start-Process -FilePath 'C:\\Windows\\System32\\"))
        self.assertIn("o''neil", command)
        self.assertIn('-ExecutionPolicy Bypass -File "\\\\wsl.localhost', command)

    def test_command_is_shown_when_windows_programs_cannot_start(self):
        for options in ({"interop": "disabled\n"}, {"drives": False}):
            with self.subTest(options=options):
                self.run_as(**options)
                found = server.windows_helper()
                self.assertFalse(found["opens"])
                self.assertIn("-ManagedModel", found["command"])
                with self.assertRaisesRegex(ValueError, "Copy the shown command"):
                    server.windows_helper(start=True)
        self.run_as(policy=1)
        with self.assertRaisesRegex(ValueError, "policy"):
            server.windows_helper(start=True)


if __name__ == "__main__":
    unittest.main()


class StartupWireTest(unittest.TestCase):
    def test_one_confirmed_server_no_program_arguments_and_matching_result(self):
        from hcm.vendor_model import WindowsHelper
        helper = WindowsHelper()
        helper.code = ("a"*64, "b"*43)
        server = dict(SERVER, source="windows-ollama", id="windows-ollama/11434", port=11434,
                      path=r"C:\Programs\ollama.exe", listeners=["127.0.0.1"])
        key, transaction = "hcm-" + "f"*16, "1"*32
        reply = dict(reference="d"*64, enabled=False, mode="serve", transaction=None)

        def ask(**kwargs):
            ours, theirs = socket.socketpair()
            from concurrent.futures import ThreadPoolExecutor
            with theirs, ThreadPoolExecutor(max_workers=1) as pool:
                helper.idle.append(ours)
                task = pool.submit(helper.startup, server, key, **kwargs)
                theirs.settimeout(3)
                request = json.loads(theirs.recv(4096))
                theirs.sendall(json.dumps(reply).encode() + b"\n")
                result = task.result()
                self.assertEqual(request["key"], key)
                self.assertNotIn("path", request)
                self.assertNotIn("arguments", request)
                self.assertEqual(result, reply)
                return request
        self.assertEqual(ask()["operation"], "startup-review")
        fields = dict(review=reply["reference"], enable=True, transaction=transaction, deadline=time.monotonic()+60)
        reply.update(transaction=transaction, enabled=True, reference="e"*64)
        self.assertEqual(ask(**fields)["operation"], "startup-change")
        for change in (dict(enabled=False), dict(transaction="2"*32), dict(mode="single"), dict(extra="bad")):
            with patch.dict(reply, change), self.assertRaises(ModelRefused):
                ask(**fields)
        with self.assertRaises(ModelRefused):
            helper.startup(server, key, **dict(fields, deadline=0))
        with self.assertRaises(ModelRefused):
            helper.startup(dict(server, listeners=["0.0.0.0"]), key)
        with self.assertRaises(ModelRefused):
            helper.startup(dict(server, source="windows-lmstudio"), key)
        server.update(owned=True, mode="serve")
        with self.assertRaises(ModelRefused):
            helper.startup(server, key, **fields)
        reply.update(enabled=False)
        request = ask(**dict(fields, enable=False))
        self.assertEqual(set(request), {"operation", "owned", "key", "reference", "transaction", "enable", "seconds"})
        self.assertTrue(request["owned"])

    def test_offline_list_and_inspection_use_only_receipt_metadata(self):
        from hcm.vendor_model import WindowsHelper
        helper = WindowsHelper()
        key = "hcm-" + "c"*16
        row = dict(key=key, mode="single", port=8080)
        with patch.object(helper, "session"), patch("hcm.vendor_model.send_all") as send, \
                patch("hcm.vendor_model.read_line") as read:
            read.return_value = json.dumps(dict(owned=[row]))
            self.assertEqual(helper.owned_startups(), {key: row})
            self.assertEqual(json.loads(send.call_args.args[1]), dict(operation="startup-list"))
            for rows in ([row, row], [dict(row, path="bad")], [dict(row, port=True)], [dict(row, mode="shell")]):
                read.return_value = json.dumps(dict(owned=rows))
                with self.assertRaises(ModelRefused):
                    helper.owned_startups()
        paired = Mock()
        paired.state.return_value = "connected"
        paired.owned_startups.return_value = {key: row}
        paired.startup.return_value = dict(enabled=True, mode="single", reference="e"*64)
        with patch.object(cloud_boundary, "network_mode", return_value="nat"):
            self.assertEqual(service.windows_startup(None, "", paired)[1], dict(owned=[row]))
            target, status = service.windows_startup(None, key, paired)
            self.assertEqual(target, dict(row, owned=True, source="windows-llama-cpp"))
            self.assertTrue(status["enabled"])
            paired.report.assert_not_called()
