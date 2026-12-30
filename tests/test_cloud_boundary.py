import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import socket
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import product_fixture
from hcm import cloud_boundary as boundary, managed_guard, managed_inference, managed_runtime, managed_service as service, protected_engine


class NetworkModeTest(unittest.TestCase):
    def mode(self, reply, *, release="6.6.114.1-microsoft-standard-WSL2", mirrored=False):
        with patch.object(boundary.os, "uname", return_value=SimpleNamespace(release=release)), \
                patch.object(boundary.os.path, "lexists", return_value=mirrored), \
                patch.object(boundary.subprocess, "run", side_effect=[reply]):
            return boundary.network_mode()

    def test_only_a_reported_nat_mode_is_supported(self):
        self.assertIsNone(boundary.mode_refusal(self.mode(None, release="6.8.0-generic")))
        self.assertEqual(self.mode(SimpleNamespace(stdout=b"nat\n")), "nat")
        self.assertIsNone(boundary.mode_refusal("nat"))
        for reply, mirrored, expected in (
                (SimpleNamespace(stdout=b"nat\n"), True, "mirrored"),
                (SimpleNamespace(stdout=b"mirrored\n"), False, "mirrored"),
                (SimpleNamespace(stdout=b"none\n"), False, "none"),
                (SimpleNamespace(stdout=b"virtioproxy\n"), False, "virtioproxy"),
                (SimpleNamespace(stdout=b""), False, "unknown"),
                (SimpleNamespace(stdout=b"\xff"), False, "unknown"),
                (FileNotFoundError(), False, "unknown"),
                (subprocess.TimeoutExpired("wslinfo", 5), False, "unknown"),
                (subprocess.CalledProcessError(1, "wslinfo"), False, "unknown")):
            with self.subTest(expected=expected, reply=reply):
                found = self.mode(reply, mirrored=mirrored)
                self.assertEqual(found, expected)
                self.assertIn("wsl --shutdown", boundary.mode_refusal(found))
        self.assertIn("wsl --update", boundary.mode_refusal("unknown"))


class ProductTest(unittest.TestCase):
    """The check that runs outside the service, against stand-ins on this computer."""

    def test_only_ollama_and_llama_cpp_are_recognised(self):
        seen, wanted = [], {"ollama": "ollama", "llama": "llama.cpp", "llama-key": "llama.cpp", "llama-loading": "llama.cpp", "silent": "silent"}
        kinds = list(product_fixture.KINDS)
        listeners = product_fixture.serve("127.0.0.1", [(kind, 0) for kind in kinds], seen)
        self.addCleanup(lambda: [listener.close() for listener in listeners])
        servers = {kind: listener.getsockname() for kind, listener in zip(kinds, listeners)}

        def direct(code, value, timeout):
            return json.loads(subprocess.run([sys.executable, "-I", "-c", code], input=json.dumps(value).encode(),
                                             capture_output=True, timeout=timeout + 2, check=True).stdout)
        with patch.object(boundary, "one_shot", side_effect=direct):
            found = boundary.recognise(set(servers.values()))
        self.assertEqual({kind: found[server] for kind, server in servers.items()}, {kind: wanted.get(kind, "other") for kind in kinds})
        self.assertEqual(len(seen), len(kinds))
        self.assertTrue(all(text.startswith("GET / HTTP/1.1") and "uthoriz" not in text for _, text in seen))

    def test_a_failed_or_foreign_reply_opens_nothing(self):
        server = ("192.168.1.9", 80)
        for reply in (OSError(), subprocess.TimeoutExpired("x", 1), [["192.168.1.8", 80, "ollama"]], [[*server, "trusted"]], [[1]], None):
            with patch.object(boundary, "one_shot", side_effect=[reply]):
                self.assertEqual(boundary.recognise({server}), {server: "silent"})

    def test_route_names_ubuntu_windows_and_direct(self):
        default = [{"gateway": "172.20.0.1", "dev": "eth0"}]
        for address, answer, mode, expected in (
                ("172.20.0.1", {"dev": "eth0"}, "nat", "windows"),
                ("192.168.1.5", {"dev": "eth0", "gateway": "172.20.0.1"}, "nat", "windows"),
                ("172.20.0.9", {"dev": "lo", "type": "local"}, "nat", "own"),
                ("172.20.0.7", {"dev": "eth0"}, "nat", "unknown"),
                ("10.8.0.5", {"dev": "tun0"}, "nat", "direct"),
                ("192.168.1.5", {"dev": "eth0", "gateway": "192.168.1.1"}, None, "direct")):
            with patch.object(boundary, "network_mode", return_value=mode), patch.object(boundary.os.path, "isdir", return_value=False), \
                    patch.object(boundary.subprocess, "run", side_effect=[SimpleNamespace(stdout=json.dumps(item)) for item in ([answer], default)]):
                self.assertEqual(boundary.route(address), expected, address)


class BoundaryCase(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(service, "STATE", self.state))
        self.route = self.enterContext(patch.object(service, "MODEL_ROUTE"))
        self.route.exists.return_value = False
        self.guard = Mock(expected={"network": "a" * 64, "roles": {"cloud": "c", "local": "l"}, "image": "i"})
        self.guard.runtime.cloud_provider.return_value = ("fingerprint", "absent", None)
        self.guard.runtime.cloud_servers = {"servers": [], "localNames": False, "unread": False}
        self.model = service.RunningModel(self.guard)
        self.model.mode = None
        self.table = Mock(table="hcm_cloud_a", bridge="br-" + "a" * 12, expected="rules", fd=os.open("/dev/null", os.O_RDONLY),
                          remote={})
        self.addCleanup(os.close, self.table.fd)
        self.establish = self.enterContext(patch.object(boundary, "establish", return_value=self.table))
        self.roles = {role: {"Id": self.guard.expected["roles"][role], "Config": {"Cmd": managed_runtime.GATEWAY_ARGS},
                             "HostConfig": {"Dns": list(managed_runtime.CLOUD_DNS)},
                             "State": {"Running": False, "Paused": False, "Pid": 0, "StartedAt": "earlier"}}
                      for role in ("cloud", "local")}

    def reason(self, role="cloud"):
        return self.model.plan(role, self.roles)[0]["launchReason"]


class RunningBoundaryTest(BoundaryCase):
    """What the service does when the kernel table is unavailable, wrong or lost."""

    def test_cloud_waits_for_the_boundary_and_says_why(self):
        self.assertIn("not ready", self.reason())
        self.establish.side_effect = boundary.BoundaryRefused("No table.")
        self.model.protect()
        self.assertEqual(self.reason(), "No table.")
        with self.assertRaises(boundary.BoundaryRefused):
            self.model.require_boundary()
        self.assertIn("Approve a Local server", self.reason("local"))
        self.establish.side_effect = None
        self.model.check_boundary()
        self.assertIsNone(self.reason())
        self.model.mode = "mirrored"
        with patch.object(boundary, "network_mode", return_value="mirrored"):
            self.assertIn("mirrored", self.reason())
            with self.assertRaises(boundary.BoundaryRefused):
                self.model.require_boundary()

    def test_disconnected_wsl_keeps_only_local_ubuntu_launch_available(self):
        self.model.protect()
        self.model.mode = "unknown"
        auth = {"source": "windows-lmstudio", "role": "local"}
        route = self.state / "model-route.json"
        managed_guard.durable_record(route, {"version": 2, "servers": {"one": {"authority": auth}}})
        with (patch.object(service, "MODEL_ROUTE", route),
              patch.object(boundary, "network_mode", return_value="none"),
              patch.object(service, "checked_assignments", return_value={"one": {"authority": auth}})):
            for role in ("cloud", "local"):
                plan = self.model.plan(role, self.roles)[0]
                self.assertIsNone(plan["actionReference"])
                self.assertEqual(plan["launchReason"], boundary.mode_refusal("none"))
            auth["source"] = "lmstudio"
            managed_guard.durable_record(route, {"version": 2, "servers": {"one": {"authority": auth}}})
            self.assertTrue(self.model.plan("local", self.roles)[0]["actionReference"])
            self.assertIsNone(self.model.plan("cloud", self.roles)[0]["actionReference"])

    def test_older_cloud_container_requires_the_original_manager(self):
        self.model.protect()
        self.roles["cloud"]["HostConfig"]["Dns"] = []
        self.assertEqual(self.reason(), service.OLD_CLOUD)
        self.assertIn(service.OLD_CLOUD, Path(service.__file__).with_name("manager.js").read_text())

    def test_status_survives_a_disconnected_local_model(self):
        self.model.protect()
        self.model.mode = "nat"
        with patch.object(service, "MODEL_ROUTE", self.state / "model-route.json") as route:
            managed_guard.durable_record(route, {"role": "local", "enabled": False})
            self.assertIn("Approve a Local server", self.reason("local"))
            self.assertIsNone(self.reason("cloud"))

    def test_losing_the_table_stops_a_running_cloud_only(self):
        for role, trips in (("cloud", 1), ("local", 0)):
            with self.subTest(role=role):
                self.guard.trip.reset_mock()
                self.table.check.side_effect = None
                self.model.boundary = self.table
                self.model.role, self.model.approval = role, ("id", 7, "now")
                self.table.check.side_effect = boundary.BoundaryRefused("changed")
                if trips:
                    with self.assertRaises(managed_runtime.RuntimeRefused):
                        self.model.check_boundary()
                    self.assertIsNone(self.model.approval)
                else:
                    self.model.check_boundary()
                self.assertEqual(self.guard.trip.call_count, trips)
                self.assertIsNone(self.model.boundary)
                self.assertEqual(list(self.model.stored), ["hcm_cloud_a"])

    def test_stopping_closes_approved_servers_first(self):
        self.model.protect()
        self.model.unprotect()
        self.assertEqual([call[0] for call in self.table.mock_calls], ["permit", "withdraw", "close"])
        self.table.permit.assert_called_once_with(())


class PrivateServerTest(BoundaryCase):
    """A server opens only while it is configured, approved, recognised and clear of Local's ports."""
    SERVER, OTHER = ("192.168.1.50", 8080), ("10.0.0.5", 11434)

    def setUp(self):
        super().setUp()
        self.route = self.enterContext(patch.object(service, "MODEL_ROUTE", self.state / "model-route.json"))
        self.guard.lock = threading.RLock()
        self.guard.blocked = False
        self.settings = self.guard.runtime.cloud_servers = {"servers": [self.SERVER], "localNames": False, "unread": False}
        self.found = self.enterContext(patch.object(boundary, "recognise", side_effect=lambda used: {
            server: self.verdicts.get(server, "ollama") for server in used}))
        self.kernel = self.enterContext(patch.object(boundary, "route", return_value="windows"))
        self.verdicts = {}
        self.model.protect()
        self.model.role, self.model.approval, self.model.cloud_fingerprint = "cloud", ("id", 7, "now"), "fingerprint"
        self.review = self.enterContext(patch.object(self.model, "verify_cloud_provider"))

    def renewed(self):
        self.table.permit.reset_mock()
        self.model.renew_servers()
        return self.table.permit.call_args

    def reserve(self, **record):
        managed_guard.durable_record(self.route, {**managed_guard.private_record(self.route), **record})

    def test_setting_and_approval_are_both_needed(self):
        self.assertIsNone(self.renewed())
        self.found.assert_not_called()  # An unapproved address is never contacted.
        self.assertEqual(self.model.server_status(), {"approved": 0, "needApproval": 1, "localNames": False, "unread": False, "closed": {}})
        service.save_servers({self.SERVER, self.OTHER})
        self.assertEqual(self.renewed().args[0], {self.SERVER})
        # An agent edits the settings while Cloud runs: another address, then another port.
        for server in (("192.168.1.1", 80), (self.SERVER[0], 8081)):
            self.settings["servers"] = [server]
            self.assertIsNone(self.renewed())
        self.settings["servers"] = [self.OTHER, *((f"10.1.0.{n}", 8000) for n in range(1, 31))]
        self.assertEqual(self.renewed().args[0], {self.OTHER})
        self.assertEqual(self.model.server_status()["needApproval"], 30)

    def test_a_wrong_answer_closes_and_a_missing_one_runs_out(self):
        service.save_servers({self.SERVER})
        for verdict, opened, kept in (("llama.cpp", {self.SERVER}, set()), ("silent", set(), {self.SERVER}), ("other", set(), set())):
            self.verdicts[self.SERVER] = verdict
            call = self.renewed()
            self.assertEqual((call.args[0], call.kwargs["keep"]), (opened, kept), verdict)
            self.assertEqual(self.model.server_status()["closed"], {} if opened else {verdict: 1})
        self.assertIsNotNone(self.model.approval)  # An unavailable server never stops Cloud.

    def test_a_port_reserved_for_local_stays_closed_only_through_windows(self):
        service.save_servers({self.SERVER})
        for record in ({"withdrawnWindows": [8080]},
                       {"withdrawnWindows": [], "withdrawnUbuntu": [[8080, managed_inference.BOOT_ID, os.getpid(), managed_inference.process_start(os.getpid())]]},
                       {"withdrawnUbuntu": [], "enabled": True, "source": "windows-lmstudio", "evidence": {"nativePort": 8080}},
                       {"source": "lmstudio", "evidence": {"port": 8080}}):
            self.reserve(**record)
            self.found.reset_mock()
            call = self.renewed()
            self.assertEqual((call.args[0], call.kwargs["keep"]), (set(), set()), record)
            self.found.assert_called_once_with(set())  # The reserved port is not contacted either.
            self.assertEqual(self.model.server_status()["closed"], {"clash": 1})
        self.kernel.return_value = "direct"
        self.assertEqual(self.renewed().args[0], {self.SERVER})
        # A restarted Ubuntu server no longer holds its port.
        self.kernel.return_value = "windows"
        self.reserve(enabled=False, withdrawnUbuntu=[[8080, "earlier boot", os.getpid(), "1"], [8080, managed_inference.BOOT_ID, os.getpid(), "1"]])
        self.assertEqual(self.renewed().args[0], {self.SERVER})

    def test_windows_recheck_requires_same_host_full_restart_and_retains_unrelated_history(self):
        self.model.role = self.model.approval = None
        self.model.helper = Mock(code=object(), lock=threading.RLock())
        compare = self.model.helper.compare_workers
        principal = "pc/S-1-5-21-1001"
        legacy = 638600000000000000
        host = "a"*32
        baseline, following = host + "/" + "b"*32 + "/16/0", host + "/" + "c"*32 + "/17/0"
        initial = {"principal": principal, "survivor": False, "boot": baseline}
        record = {"role": "local", "enabled": False, "version": 2, "servers": {}, "revision": "a"*16,
                  "withdrawnWindows": [8080, 11434], "windowsHistory": {
                      "8080": {"principal": principal, "workers": [], "boot": str(legacy)},
                      "11434": {"principal": principal, "workers": [[33, "123"]], "complete": True}}}
        managed_guard.durable_record(self.route, record)
        for failure in (ValueError(), OSError()):
            compare.side_effect = failure
            self.assertEqual(self.model.settle_windows(), {"incomplete": [8080, 11434], "reserved": []})
            self.assertEqual(managed_guard.private_record(self.route), record)
        for answer in (*(dict(initial, boot=str(legacy + offset)) for offset in (0, -10, 1, 10, 10000000)),
                       dict(initial, boot=None), initial, initial, dict(initial, principal="foreign", boot=following),
                       dict(initial, boot=following.replace(host, "e"*32)), dict(initial, boot=following[:-1] + "1"),
                       dict(initial, boot=following[:-1] + "2"), dict(initial, boot=following.replace("/17/", "/16/")),
                       dict(initial, boot=baseline.replace("/16/", "/17/"))):
            compare.side_effect = [answer, dict(initial, survivor=True)]
            self.assertEqual(self.model.settle_windows(), [8080, 11434])
            self.assertEqual(service.assess_servers({self.SERVER})[self.SERVER][1], "clash")
            self.assertEqual(self.model.windows_targets(), [8080, 11434])
            self.kernel.return_value = "direct"
            self.assertEqual(service.assess_servers({self.SERVER})[self.SERVER][1], "ollama")
            self.kernel.return_value = "windows"
        saved = self.route.read_bytes()
        def stale(workers):
            self.model.helper.code = object()
            return dict(initial, boot=following, survivor=bool(workers))
        compare.side_effect = stale
        self.assertEqual(self.model.settle_windows(), "changed")
        self.assertEqual(saved, self.route.read_bytes())
        compare.side_effect = [dict(initial, boot=following), dict(initial, survivor=True)] * 2
        with patch.object(managed_guard, "durable_record", side_effect=OSError()), self.assertRaises(OSError):
            self.model.settle_windows()
        self.assertEqual(saved, self.route.read_bytes())
        self.assertEqual(self.model.settle_windows(), [11434])
        self.assertEqual(service.assess_servers({self.SERVER})[self.SERVER][1], "ollama")
        self.assertEqual(self.model.windows_targets(), [11434])
        self.assertFalse(service.approved_servers())
        self.assertFalse(managed_guard.private_record(self.route)["enabled"])

    def test_assigned_windows_checks_share_a_deadline_and_do_not_hold_up_other_routes(self):
        service.save_servers({self.SERVER})
        self.guard.runtime.role.return_value = {"Id": "id", "State": {"Running": True, "Pid": 7, "StartedAt": "now"}}
        helper = self.model.helper
        helper.code = object()
        entered = []
        for count in range(3):
            if count:
                key = str(count)
                server = {"source": "windows-ollama", "id": "windows-ollama/1234", "pid": 33, "started": "123"}
                item = {"authority": server, "live": {"workers": [[33, "123"]], "coverage": "open"}}
                channel = Mock(assignment=item, revision="a"*16, fenced=False, lease=None)
                channel.target.pairing = helper.code
                channel.interrupt.side_effect = lambda ch=channel: setattr(ch, "fenced", True)
                self.model.channels[key] = channel
                ours, theirs = socket.socketpair()
                self.addCleanup(ours.close)
                self.addCleanup(theirs.close)
                helper.idle.append(ours)
                entered.append(threading.Event())
                def probe(peer=theirs, event=entered[-1], slow=count == 2):
                    def reply():
                        if peer.recv(4096):
                            event.set()
                        if slow:
                            try:
                                while True:
                                    peer.sendall(b" ")
                                    time.sleep(.05)
                            except OSError:
                                pass
                    threading.Thread(target=reply, daemon=True).start()
                    helper.evidence(server)
                channel.target.probe.side_effect = probe
            before = time.monotonic()
            with self.guard.lock:
                self.model.check()
                self.model.server_status()
            self.assertLess(time.monotonic() - before, 1)
            self.assertEqual(len(self.model.inspections), count)
            if count:
                self.assertTrue(entered[-1].wait(1))
        self.assertEqual(len(helper.active), 2)
        for _ in range(3):
            self.assertEqual(self.renewed().args[0], {self.SERVER})
            with self.guard.lock:
                self.model.check()
            self.assertEqual(len(self.model.inspections), 2)
        for thread, _, _ in tuple(self.model.inspections.values()):
            thread.join(5)
            self.assertFalse(thread.is_alive())
        for channel in self.model.channels.values():
            channel.target.probe.assert_called_once()
            self.assertTrue(channel.fenced)
            self.assertIsNone(channel.target.pairing)
        self.assertFalse(self.model.inspections)
        self.assertFalse(helper.active)
        self.assertTrue(self.model.approval)
        self.guard.trip.assert_not_called()
        self.model.close()
        self.assertIsNone(self.model.approval)

    def test_parallel_and_serial_checks_count_from_the_same_start(self):
        self.guard.runtime.role.return_value = {"Id": "id", "State": {"Running": True, "Pid": 7, "StartedAt": "now"}}
        item = {"authority": {"source": "windows-ollama"}, "live": {"workers": [[33, "123"]], "coverage": "open"}}
        servers = dict.fromkeys(("one", "two", "three"), item)
        managed_guard.durable_record(self.route, {"revision": "a"*16, "servers": servers})
        self.model.helper.code = object()
        clock = threading.local()
        for cycle, delays in enumerate(((1.5, 1.5, 1.5), (1.5, 3, 4.5)), 1):
            for key, delay in zip(servers, delays):
                channel = Mock(assignment=item, revision="a"*16, fenced=False, lease=None)
                channel.target.pairing = self.model.helper.code
                channel.target.server_record.return_value = item
                channel.target.probe.side_effect = lambda t=delay: setattr(clock, "elapsed", t)
                channel.interrupt.side_effect = lambda ch=channel: setattr(ch, "fenced", True)
                self.model.channels[key] = channel
            with patch.object(service, "time") as timer:
                timer.monotonic.side_effect = lambda: 10 + getattr(clock, "elapsed", 0)
                with self.guard.lock:
                    self.model.check()
                    pending = list(self.model.inspections.values())
                for thread, _, _ in pending:
                    thread.join(2)
                    self.assertFalse(thread.is_alive())
            for key, delay in zip(servers, delays):
                row = self.model.route_status({"id": key, "listening": True})
                self.assertEqual(row["active"], delay < 4)
                if delay < 4:
                    self.assertEqual((row["checkPass"], row["checkMs"]), (cycle, delay * 1000))
                else:
                    self.assertEqual(row["connectionIssue"], "check")
                    self.assertNotIn("checkMs", row)
            self.assertTrue(self.model.approval)

    def test_writer_pause_does_not_expire_a_completed_check_or_delay_a_fence(self):
        self.model.role = "local"
        item = {"authority": {"source": "lmstudio"}, "live": {"pid": 33}}
        managed_guard.durable_record(self.route, {"revision": "a"*16, "servers": {"one": item}})
        for stalled in (False, True):
            entered, release, fenced = threading.Event(), threading.Event(), threading.Event()
            channel = Mock(assignment=item, revision="a"*16, fenced=False, lease=None)
            self.model.channels["one"] = channel
            def probe():
                entered.set()
                if stalled:
                    release.wait(2)
            channel.target.probe.side_effect = probe
            channel.interrupt.side_effect = fenced.set
            # File moves can hold the same lock longer than a whole check.
            with self.subTest(stalled=stalled), self.guard.lock:
                self.model.inspect_channel("one", channel, time.monotonic() + .3)
                thread, timer, _ = self.model.inspections["one"]
                self.assertTrue(entered.wait(1))
                self.assertEqual(fenced.wait(.6), stalled)
                release.set()
            thread.join(2)
            timer.join(2)
            self.assertNotIn("one", self.model.inspections)
            self.assertEqual(fenced.is_set(), stalled)
            channel.fenced = fenced.is_set()
            self.assertNotIn("local", self.model.failures)
            row = self.model.route_status({"id": "one", "listening": True})
            self.assertEqual(row["active"], not stalled)
            self.assertEqual(row.get("connectionIssue"), "check" if stalled else None)

    def test_check_failure_closes_only_one_route_until_relaunch(self):
        self.guard.runtime.role.return_value = {"Id": "id", "State": {"Running": True, "Pid": 7, "StartedAt": "now"}}
        item = {"authority": {"source": "ollama"}, "live": {"pid": 33}}
        servers = dict.fromkeys(("one", "two"), item)
        managed_guard.durable_record(self.route, {"revision": "a"*16, "servers": servers})
        for role in ("cloud", "local"):
            self.model.role = role
            def route(key):
                return self.model.route_status({"id": key, "listening": True, "role": role})
            for failed in (True, False):
                for key in servers:
                    channel = Mock(assignment=item, revision="a"*16, fenced=False, lease=None)
                    channel.interrupt.side_effect = lambda ch=channel: setattr(ch, "fenced", True)
                    self.model.channels[key] = channel
                if failed:
                    self.model.channels["one"].target.probe.side_effect = OSError("private-canary")
                with self.guard.lock:
                    self.model.check()
                    workers = list(self.model.inspections.values())
                for thread, _, _ in workers:
                    thread.join(2)
                    self.assertFalse(thread.is_alive())
                self.assertEqual(route("one").get("connectionIssue"), "check" if failed else None)
                self.assertEqual(route("one")["active"], not failed)
                self.assertTrue(route("two")["active"])
                self.assertNotIn(role, self.model.failures)
                self.assertTrue(self.model.approval)
                self.assertNotIn("private-canary", str(route("one")))
                self.model.channels["one"].lease = Mock(closed=True)
                self.model.channels["one"].interrupt()
                self.assertEqual(route("one")["connectionIssue"], "link")
                self.model.channels.clear()
                self.assertNotIn("connectionIssue", route("one"))

    def test_obsolete_worker_refresh_cannot_affect_a_new_assignment(self):
        self.guard.runtime.role.return_value = {"Id": "id", "State": {"Running": True, "Pid": 7, "StartedAt": "now"}}
        item = {"authority": {"source": "windows-ollama"}, "live": {"workers": [[33, "123"]], "coverage": "open"}}
        managed_guard.durable_record(self.route, {"revision": "a"*16, "servers": {"one": item}})
        channel = Mock(assignment=item, revision="a"*16, fenced=False, lease=None)
        channel.target.pairing = self.model.helper.code = object()
        self.model.channels["one"] = channel
        entered, resume = threading.Event(), threading.Event()
        def refresh():
            entered.set()
            resume.wait(4)
            return item
        channel.target.server_record.side_effect = refresh
        with self.guard.lock:
            self.model.check()
            pending = self.model.inspections["one"][0]
        self.assertTrue(entered.wait(1))
        before = time.monotonic()
        with self.guard.lock:
            self.model.helper.code = None
            self.model.close()
            self.model.channels["one"] = replacement = Mock()
        self.assertLess(time.monotonic() - before, 1)
        resume.set()
        pending.join(2)
        self.assertFalse(pending.is_alive())
        replacement.interrupt.assert_not_called()
        self.assertEqual(managed_guard.private_record(self.route)["servers"]["one"], item)

    def test_boundary_loss_overrides_each_warning_state(self):
        for result in ((set(), False, False), ({8080}, False, False), (set(), True, False), ({8080}, True, False)):
            self.model.observations["Ubuntu"] = result
            self.model.role, self.model.approval = "cloud", ("id", 7, "now")
            self.model.protect()
            self.guard.trip.reset_mock()
            self.table.check.side_effect = boundary.BoundaryRefused("lost")
            with self.assertRaises(managed_runtime.RuntimeRefused):
                self.model.check_boundary()
            self.guard.trip.assert_called_once()
            self.assertIsNone(self.model.approval)
            os.close(self.model.stored[self.table.table][0])
            self.model.stored = {}

    def test_stalled_report_does_not_delay_renewal_or_boundary_loss(self):
        service.save_servers({self.SERVER})
        self.reserve(withdrawnWindows=[11434])
        self.model.mode = "nat"
        self.model.observation_session = object()
        self.model.helper = Mock()
        self.model.helper.state.return_value = "connected"
        entered, done = threading.Event(), threading.Event()
        def stall(*args, **kwargs):
            entered.set()
            done.wait(4)
            raise TimeoutError
        self.model.helper.report.side_effect = stall
        self.model.recheck_exposure()
        try:
            self.assertTrue(entered.wait(1))
            for _ in range(3):
                self.assertEqual(self.renewed().args[0], {self.SERVER})
                self.model.check_boundary()
                self.model.recheck_exposure()
            self.assertEqual(self.model.helper.report.call_count, 1)
            self.table.check.side_effect = boundary.BoundaryRefused("lost")
            with self.assertRaises(managed_runtime.RuntimeRefused):
                self.model.check_boundary()
            self.guard.trip.assert_called_once()
            self.assertIsNone(self.model.approval)
        finally:
            done.set()
            self.model.observers["Windows"].join(1)

    def test_ports_cloud_used_through_windows_are_remembered(self):
        service.save_servers({self.SERVER, self.OTHER})
        self.settings["servers"] = [self.SERVER, self.OTHER]
        self.verdicts[self.OTHER] = "other"
        self.table.permit.side_effect = lambda *_args, **_kwargs: self.assertEqual(
            managed_guard.private_record(self.route)["cloudPorts"], [8080])  # Recorded before it opens.
        self.assertIsNotNone(self.renewed())
        service.save_servers(set())
        service.disable_route()
        self.assertEqual(managed_guard.private_record(self.route), {"role": "local", "enabled": False, "cloudPorts": [8080]})
        self.reserve(enabled=True, source="windows-lmstudio", evidence={"nativePort": 1234})
        service.disable_route()
        self.assertEqual(managed_guard.private_record(self.route),
                         {"role": "local", "enabled": False, "cloudPorts": [8080], "withdrawnWindows": [1234]})

    def test_assigning_a_server_to_local_withdraws_cloud_from_its_port(self):
        self.kernel.side_effect = lambda address: "direct" if address == "10.0.0.5" else "windows"
        record = {"role": "local", "enabled": True, "source": "windows-lmstudio", "evidence": {"nativePort": 8080}, "cloudPorts": [8080],
                  "cloudServers": [["192.168.1.50", 8080], ["192.168.1.50", 8081], ["10.0.0.5", 8080]]}
        service.yield_to_local(record)
        self.assertEqual(record["cloudServers"], [["192.168.1.50", 8081], ["10.0.0.5", 8080]])
        self.assertEqual(record["cloudPorts"], [8080])

    def test_changed_settings_wait_for_review(self):
        service.save_servers({self.SERVER})
        self.review.side_effect = lambda: setattr(self.model, "cloud_fingerprint", "changed")
        self.assertIsNone(self.renewed())
        self.review.side_effect = PermissionError("blocked")
        self.assertIsNone(self.renewed())
        self.assertIsNone(self.model.approval)

    def test_own_address_stops_cloud_even_without_approval(self):
        self.assertIsNone(self.reason())
        self.kernel.return_value = "own"
        self.assertEqual(self.reason(), service.OWN_SERVER)
        service.save_servers({self.SERVER})
        self.assertEqual(self.renewed().args, ((),))
        self.assertIsNone(self.model.approval)
        self.assertEqual(self.model.failures["cloud"], service.OWN_SERVER)

    def test_status_without_a_review_never_contains_an_address(self):
        service.save_servers({self.SERVER})
        self.renewed()
        self.assertNotIn("192.168", str(self.model.server_status()) + str(self.reason()))

    def test_a_review_approves_only_one_current_address_without_probing_first(self):
        runtime = self.guard.runtime
        runtime.owner = 1031
        fingerprint = [("config.yaml", "fixture")]
        runtime.cloud_provider.return_value = (fingerprint, "configured", None)
        self.settings["servers"] = [self.SERVER, self.OTHER, ("172.20.0.1", 9)]
        self.kernel.side_effect = lambda address: "own" if address == "172.20.0.1" else "windows"
        setup = "a" * 64
        reviews = service.private_server_reviews(runtime, setup, can_approve=True)
        account = {"owner": runtime.owner}
        reviewed = next(row["reference"] for row in reviews if row["address"] == self.SERVER[0])
        own = next(row["reference"] for row in reviews if row["address"] == "172.20.0.1")
        with (patch.dict(os.environ, SUDO_UID=str(runtime.owner)),
              patch.object(service, "CODE", Path(service.__file__).resolve().parents[1]),
              patch.object(service.sys.stdin, "isatty", return_value=True),
              patch.object(service, "owner_configuration", return_value=account),
              patch.object(service, "runtime_for", return_value=runtime),
              patch.object(service.managed_guard, "Guard", return_value=self.guard),
              patch.object(service.managed_guard, "inventory", return_value=self.guard.expected),
              patch.object(service, "installed_files", return_value=[]),
              patch.object(service, "cloud_setup_reference", return_value=setup),
              patch.object(service, "environment_run_reference", return_value="runs"),
              patch.object(managed_runtime, "cloud_policy_fingerprint", return_value=fingerprint),
              patch.object(service, "remove_setup") as cleanup, patch.object(service, "start_after_review"),
              patch.object(service.subprocess, "run") as stop):
            self.found.assert_not_called()
            with self.assertRaisesRegex(protected_engine.EngineRefused, "cannot use this Ubuntu address"):
                service.configure_cloud(own, operation="cloud-approve-servers")
            self.settings["servers"].remove(self.SERVER)
            with self.assertRaisesRegex(protected_engine.EngineRefused, "changed after review"):
                service.configure_cloud(reviewed, operation="cloud-approve-servers")
            stop.assert_not_called()
            cleanup.assert_not_called()
            self.found.assert_not_called()
            self.assertFalse(self.route.exists())
            self.settings["servers"].append(self.SERVER)

            def assess(servers):
                self.assertEqual(servers, {self.SERVER})
                self.assertEqual(service.approved_servers(), {self.SERVER})
                return {self.SERVER: "ollama"}

            self.found.side_effect = assess
            self.assertEqual(service.configure_cloud(reviewed, operation="cloud-approve-servers"), 0)
            self.found.assert_called_once_with({self.SERVER})
            self.settings["servers"].remove(self.SERVER)
            offline = next(row for row in service.private_server_reviews(runtime, setup, can_approve=True)
                           if row["address"] == self.SERVER[0])
            self.assertTrue(offline["approved"])
            self.assertFalse(offline["configured"])
            self.assertEqual(service.configure_cloud(offline["reference"], operation="cloud-withdraw-servers"), 0)
            self.found.assert_called_once()
            self.assertFalse(service.approved_servers())

    def test_record_rejects_public_and_loopback_addresses(self):
        for server in (("8.8.8.8", 80), ("127.0.0.1", 80), ("192.168.1.5", "80")):
            managed_guard.durable_record(self.route, {"role": "local", "enabled": False, "cloudServers": [server]})
            with self.assertRaises(ValueError):
                service.approved_servers()

    def test_reviewed_list_is_checked_again_outside_the_container(self):
        good = '{"servers": [["192.168.1.50", 8080]], "localNames": true}'
        self.assertEqual(managed_runtime.private_servers(good), {"servers": [self.SERVER], "localNames": True, "unread": False})
        self.assertEqual(managed_runtime.private_servers("null"), {"servers": [], "localNames": False, "unread": False})
        self.assertTrue(managed_runtime.private_servers("false")["unread"])  # Hermes did not answer. Say so.
        for bad in ('{"servers": [["8.8.8.8", 80]], "localNames": false}', '{"servers": [["nas", 80]], "localNames": false}',
                    '{"servers": [["192.168.1.50", "80"]], "localNames": false}', '{"servers": []}', "[1]", "text"):
            with self.assertRaises(managed_runtime.RuntimeRefused):
                managed_runtime.private_servers(bad)


class SetupContainerTest(unittest.TestCase):
    """A setup container is accounted for whichever process dies."""

    def setUp(self):
        self.state = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(service, "STATE", self.state))
        self.verified = self.enterContext(patch.object(service, "verified_table"))
        self.runtime = managed_runtime.ManagedDocker(1000, "a" * 32)
        self.present, self.log, self.stuck = {}, [], False
        self.enterContext(patch.object(managed_runtime, "run_engine", side_effect=self.engine))
        self.enterContext(patch.object(managed_runtime, "inspect", side_effect=lambda kind, name: self.present[name]))

    def engine(self, *args, **kwargs):
        self.log.append(args[:2])
        if args[0] == "create":
            labels = dict(args[i + 1].split("=", 1) for i, item in enumerate(args) if item == "--label")
            self.present["c" * 64] = {"Id": "c" * 64, "Config": {"Labels": labels},
                                      "HostConfig": {"NetworkMode": args[args.index("--network") + 1]}}
            return b"c" * 64 + b"\n"
        if args[1] == "ls":
            wanted = args[-1].removeprefix("label=").split("=", 1)
            return "\n".join(name for name, item in self.present.items()
                             if item["Config"]["Labels"].get(wanted[0]) == wanted[1]).encode()
        if args[1] == "rm" and not self.stuck:
            del self.present[args[-1]]
        return b""

    def record(self):
        return managed_guard.private_record(self.state / service.CLOUD_SETUP)

    def test_recorded_before_start_and_removed_after_any_ending(self):
        for failure in (None, RuntimeError("timed out"), KeyboardInterrupt()):
            with self.subTest(failure=failure):
                try:
                    with service.setup_container(self.runtime, "f" * 64, "image") as identity:
                        self.assertEqual(self.record()["id"], identity)
                        if failure:
                            raise failure
                except (RuntimeError, KeyboardInterrupt) as error:
                    self.assertIs(error, failure)
                self.assertFalse(self.present)
                self.assertFalse((self.state / service.CLOUD_SETUP).exists())
        self.assertEqual(self.verified.call_count, 6)

    def test_lost_terminal_is_reconciled_by_exact_identity(self):
        lost = service.setup_container(self.runtime, "f" * 64, "image")
        lost.__enter__()
        saved = self.record()
        self.addCleanup(lambda: lost.gen.close())
        for change in ({"id": None}, {}):
            managed_guard.durable_record(self.state / service.CLOUD_SETUP, {**saved, **change})
            kept = dict(self.present)
            service.remove_setup(self.runtime)
            self.assertFalse(self.present)
            self.present.update(kept)
        self.present.clear()
        # A replacement with another identity, network or installation is never removed.
        for change in (lambda c: c.update(Id="d" * 64), lambda c: c["HostConfig"].update(NetworkMode="host"),
                       lambda c: c["Config"]["Labels"].update({managed_runtime.LABEL: "b" * 32})):
            managed_guard.durable_record(self.state / service.CLOUD_SETUP, saved)
            self.present["c" * 64] = {"Id": "c" * 64, "Config": {"Labels": {
                service.SETUP_LABEL: saved["label"], managed_runtime.LABEL: "a" * 32}}, "HostConfig": {"NetworkMode": "f" * 64}}
            change(self.present["c" * 64])
            with self.assertRaises(managed_runtime.RuntimeRefused):
                service.remove_setup(self.runtime)
            self.assertTrue(self.present and (self.state / service.CLOUD_SETUP).exists())
        self.present.clear()

    def test_failed_removal_keeps_the_record(self):
        self.stuck = True
        with self.assertRaises(managed_runtime.RuntimeRefused):
            with service.setup_container(self.runtime, "f" * 64, "image"):
                pass
        self.assertEqual(self.record()["id"], "c" * 64)
        managed_guard.durable_record(self.state / "boundary.json", {"roles": {"cloud": "1" * 64}})
        guard = managed_guard.Guard(self.runtime, self.state, [])
        with patch.object(managed_guard, "halt", return_value=True) as halt:
            guard.trip()
        halt.assert_called_once_with(["1" * 64, "c" * 64])

    def test_unproved_boundary_creates_nothing(self):
        self.verified.side_effect = boundary.BoundaryRefused("missing")
        with self.assertRaises(boundary.BoundaryRefused):
            with service.setup_container(self.runtime, "f" * 64, "image"):
                self.fail("started")
        self.assertNotIn("create", [item[0] for item in self.log])


if __name__ == "__main__":
    unittest.main()
