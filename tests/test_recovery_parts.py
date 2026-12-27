"""The disposable recovery entry point schedules each exercise exactly once."""
from contextlib import ExitStack, redirect_stdout
import io
import json
import os
import select
import socket
import subprocess
import sys
from types import SimpleNamespace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import installed_boundary
import installed_model_route as driver


class RecoveryParts(unittest.TestCase):
    def test_parent_exit_is_independent_of_a_surviving_workers_output_handle(self):
        from windows_server_moves import deliveries, stop_parent

        read, write = os.pipe()
        finished = []
        program = "import time; print('small:7b', flush=True); time.sleep(30)"
        with (os.fdopen(read) as reader, os.fdopen(write, "w") as held,
              subprocess.Popen([sys.executable, "-c", program], stdout=held, text=True) as parent):
            parent.stdout = reader
            self.assertTrue(select.select([reader], [], [], 5)[0])
            stop_parent(parent, finished)
            self.assertIsNotNone(parent.returncode)
            self.assertFalse(held.closed)
            held.close()
            self.assertEqual(deliveries(finished), ["small:7b"])

    def test_only_tcp6_is_overridden_in_the_service_network_directory(self):
        from hcm.model_channel import listeners

        def inside(args, **kwargs):
            if "mount" in args:
                source, target = args[-2:]
                self.assertEqual(target, "/proc/123/net")
                directory = Path(source)
                self.assertTrue((directory / "tcp").samefile("/proc/self/net/tcp"))
                self.assertTrue((directory / "unix").samefile("/proc/self/net/unix"))
                if stall:
                    self.assertTrue((directory / "tcp6").is_fifo())
                else:
                    with self.assertRaisesRegex(ValueError, "Incomplete TCP"):
                        list(listeners(directory / "tcp6"))

        temporary = tempfile.TemporaryDirectory
        with (patch.object(installed_boundary.subprocess, "check_output", return_value=b"123"),
              patch.object(installed_boundary.subprocess, "run", side_effect=inside) as run,
              patch.object(os.path, "samefile", side_effect=lambda a, b: str(a).endswith("/net")),
              patch.object(tempfile, "TemporaryDirectory", side_effect=lambda **kw: temporary())):
            for stall in (False, True):
                with installed_boundary.unavailable(stall=stall):
                    pass
                self.assertEqual(run.call_args.args[0][-4:], ["umount", "-n", "-l", "/proc/123/net"])

    def test_listener_replacement_after_an_accepted_provider_connection(self):
        # The provider closes its end first, leaving a real TIME_WAIT connection.
        with socket.create_server(("127.0.0.1", 0)) as provider:
            address, port = provider.getsockname()
            with socket.create_connection((address, port), 2) as client:
                connection, _ = provider.accept()
                connection.close()
                self.assertEqual(client.recv(1), b"")
        for address in ("0.0.0.0", "127.0.0.1"):
            with installed_boundary.replacement_listener(address, port) as listener:
                self.assertEqual(listener.getsockname(), (address, port))
                with self.assertRaises(OSError):
                    installed_boundary.replacement_listener(address, port)

    def test_review_with_and_without_a_running_gateway(self):
        from hcm.managed_files import FileClient

        def query(command, **kwargs):
            # Execute the same owner-side status reader without sudo.
            offset = command.index("-c")
            with patch.object(sys, "argv", ["-c", *command[offset+2:]]), redirect_stdout(io.StringIO()) as output:
                exec(command[offset + 1], {})
            return output.getvalue()

        owner = SimpleNamespace(pw_name="owner", pw_dir="/home/owner")
        for stop in (None, {"role": "local", "workers": 1}):
            status = {"serverReview": "a"*64, "localServers": [{"windows": True, "role": "cloud", "active": True}]}
            if stop:
                status["serverStop"] = stop
            response = io.StringIO(json.dumps(status))
            response.status = 200
            with (patch.object(FileClient, "request", return_value=response),
                  patch.object(driver.subprocess, "check_output", side_effect=query)):
                self.assertEqual(driver.role_status(owner, "server-review"), ["a"*64, stop])
                response = io.StringIO(json.dumps(status))
                response.status = 200
                with patch.object(FileClient, "request", return_value=response):
                    self.assertEqual(driver.role_status(owner, "assignments"), status["localServers"])

    def test_disconnected_reboot_is_hosted_only_and_restores_configuration_on_failure(self):
        import wsl_windows_foundation as relay
        with (tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)),
              patch.object(relay, "installed") as setup, patch.object(relay.subprocess, "run") as shutdown,
              patch.dict(relay.os.environ, {"RUNNER_ENVIRONMENT": "self-hosted", "RUNNER_OS": "Windows",
                                            "GITHUB_ACTIONS": "true"})):
            with self.assertRaises(RuntimeError):
                relay.installed_and_reboot(Path(tmp))
            setup.assert_not_called()
            shutdown.assert_not_called()
            relay.os.environ["RUNNER_ENVIRONMENT"] = "github-hosted"
            config = Path(tmp) / ".wslconfig"
            for original in (None, b"[wsl2]\r\nmemory=4GB\r\n"):
                if original:
                    config.write_bytes(original)
                def offline(*args, **kwargs):
                    if args[0] == "cat":
                        return SimpleNamespace(stdout="after" if b"networkingMode=none" in
                                               (config.read_bytes() if config.exists() else b"") else "before")
                    self.assertIn("--disconnected-wsl", args)
                    raise TimeoutError()
                with patch.object(relay, "wsl", side_effect=offline), self.assertRaises(TimeoutError):
                    relay.installed_and_reboot(Path(tmp))
                self.assertEqual(config.read_bytes() if config.exists() else None, original)

    def test_combined_and_parallel_coverage_match(self):
        writer = ["exercise", "inspect_as_owner", "check_detection_only", "stop_during_transfer"]
        cloud = ["review_paused_cloud_writer", "verify_cloud_provider_terminal", "boundary", "warned_boundary_loss", "interrupt_paused_writer"]
        routing = ["same_name_servers"]
        moves = ["move_ollama", "llama_servers"]
        cloud_routing = ["ubuntu_listener_warnings", "cloud_routing"]
        cuts = ["assignment_recovery"]
        calls = []
        with ExitStack() as stack:
            stack.enter_context(patch.object(driver, "STATE", Path(stack.enter_context(tempfile.TemporaryDirectory()))))
            stack.enter_context(patch.object(driver.os, "geteuid", return_value=0))
            stack.enter_context(patch.object(driver.pwd, "getpwnam"))
            stack.enter_context(patch.object(driver, "wait_for_profiles"))
            stack.enter_context(patch.object(driver.managed_guard, "private_record",
                                             return_value={"roles": {"local": "one", "cloud": "two"}}))
            for name in writer + cloud + routing + moves + cloud_routing + cuts + ["studio_fixture"]:
                target, method = (installed_boundary, "exercise") if name == "boundary" else (driver, name)
                stack.enter_context(patch.object(target, method, side_effect=lambda *args, label=name, **kw: calls.append(label)))
            for part, steps in (("recovery", writer + cloud + routing + moves + cloud_routing + cuts), ("writer-recovery", writer),
                                ("cloud-recovery", cloud), ("model-routing", ["studio_fixture"] + routing),
                                ("server-moves", moves), ("assignment-recovery", cuts), ("cloud-routing", cloud_routing),
                                ("windows-relay", ["studio_fixture", "same_name_servers"])):
                calls.clear()
                with self.subTest(part=part), patch.object(driver.sys, "argv", ["test", "--disposable", "owner", "--" + part]):
                    driver.main()
                    self.assertEqual(calls, steps)
                    if "same_name_servers" in steps:
                        self.assertEqual(driver.same_name_servers.call_args.kwargs.get("prepare_relay", False),
                                         part == "windows-relay")
                    if "exercise" in steps:
                        self.assertEqual(driver.exercise.call_args.args[-1], "--recovery")
