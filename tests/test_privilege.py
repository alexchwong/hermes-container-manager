from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import stat
import select
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import mock_open, patch
from subprocess import CompletedProcess
from zipfile import ZipFile

from hcm import privilege, protected_engine
from hcm.privilege import DEFAULTS, SUDO, supported_listing, verify_policy


def listing(owner="operator"):
    return (f"Matching Defaults entries for {owner} on host:\n    {DEFAULTS}\n\n"
            f"User {owner} may run the following commands on host:\n\n"
            "Sudoers entry: /etc/sudoers\n"
            "    RunAsUsers: ALL\n    RunAsGroups: ALL\n    Commands:\n\tALL\n")


def result(status=0, stdout="", stderr=""):
    return CompletedProcess([], status, stdout, stderr)


@unittest.skipIf(os.getuid() == 0, "The privileged popup runner requires a regular user")
class CombinedBackupTest(unittest.TestCase):
    data = b"approved backup bytes"
    identifier = "a" * 32
    summary = {"format": 4, "id": identifier, "created": 0, "owner": "fixture",
               "versions": {"hcm": "0.1.0-dev", "agent": "1.0.0", "desktop": None},
               "profiles": {"cloud": ["default"], "local": ["default"]},
               "areas": dict.fromkeys(privilege.backup_envelope.AREAS, 0), "excluded": 0, "dropped": 0,
               "returns": privilege.backup_envelope.RETURN_CHANGES, "signIns": [], "keyId": "b" * 32}
    receipt = {"id": identifier, "name": f"portable-20261229T120000Z-{identifier}.zip",
               "size": len(data), "digest": hashlib.sha256(data).hexdigest(), "summary": summary}
    stream = json.dumps(receipt).encode() + b"\n" + receipt["digest"].encode() + b"\n"

    def test_backup_key_is_reused_and_one_use_selection_does_not_install_it(self):
        envelope = privilege.backup_envelope
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        original = envelope.ensure_key(home)
        key_path = envelope.key_path(home)
        self.assertEqual(envelope.ensure_key(home), original)
        self.assertEqual(list(key_path.parent.iterdir()), [key_path])
        saved_key = home / "kept-key.json"
        key_path.rename(saved_key)
        state = home / "state"
        state.mkdir(mode=0o700)
        nonce = "a" * 32
        privilege.write_record(state / f"backup-key-{nonce}.json", str(saved_key))
        self.assertEqual(envelope.read_key_selection(state, nonce, home, os.getuid()), original)
        self.assertFalse(key_path.exists())
        link = home / "link.json"
        link.symlink_to(saved_key)
        with self.assertRaises(envelope.BackupKeyError):
            envelope.read_key(link, os.getuid())
        saved_key.chmod(0o644)
        with self.assertRaises(envelope.BackupKeyError):
            envelope.read_key_selection(state, nonce, home, os.getuid())

    def launch(self, root, destination, stream, *, earlier=(), child_setup="", ticket=0, injections=(), notices=None,
               authentication_error=None):
        plan = {**privilege.with_sudo([[sys.executable, "-c", "pass"]], "Test"),
                "kind": "managed", "operation": privilege.COMBINED_BACKUP,
                "reviewUntil": int(time.monotonic()) + 600}
        code = privilege.code_for(plan)
        record = root / f"privilege-{code}.json"
        privilege.write_record(record, {"status": "pending", "plan": plan})
        popen = subprocess.Popen
        ensure_key = privilege.backup_envelope.ensure_key

        def start(command, **kwargs):
            self.assertEqual(command[:3], [SUDO, "-n", "--"])
            self.assertNotIn(str(destination), command)
            return popen([sys.executable, "-c", f"import os\n{child_setup}\nos.write(1, {stream!r})"], **kwargs)

        with ExitStack() as stack:
            for boundary in (patch.object(privilege, "open", mock_open(), create=True), patch("sys.stdin.isatty", return_value=True),
                             patch("sys.stdout.isatty", return_value=True), patch("signal.signal"),
                             patch.object(privilege, "current_plan", return_value=plan),
                             patch.object(privilege, "invoke", return_value=result(ticket)),
                             patch.object(privilege.backup_envelope, "ensure_key", side_effect=lambda _: ensure_key(root)),
                             patch("builtins.input", side_effect=[*map(str, earlier), str(destination), "", ""]), *injections):
                stack.enter_context(boundary)
            printed = stack.enter_context(patch("builtins.print"))
            auth = stack.enter_context(patch.object(privilege, "verify_policy", side_effect=authentication_error))
            child = stack.enter_context(patch.object(privilege.subprocess, "Popen", side_effect=start))
            privilege.run(root, code)
            self.assertEqual(privilege.run(root, code), 1)
            auth.assert_called_once_with(plan)
            if notices is not None:
                notices.extend(str(item.args[0]) for item in printed.call_args_list if item.args)
        saved = json.loads(record.read_text())
        for path in (*earlier, destination):
            if path:
                self.assertNotIn(str(path), record.read_text())
        self.assertFalse(any(path.name.startswith((".hcm-", ".partial-")) for path in root.iterdir()))
        return saved, child.call_count

    def test_saved_backup_supplies_explicit_export_status_for_the_page(self):
        with tempfile.TemporaryDirectory() as directory:
            outcome = {}
            command = [sys.executable, "-I", "-c", "import sys; print(sys.argv[1])", json.dumps(self.receipt)]
            result = privilege.run_saved_backup(command, Path(directory), outcome)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(outcome["portable"], {**self.receipt, "exported": False})

    def test_combined_owner_publication_and_no_overwrite(self):
        for competing in (False, True):
            with self.subTest(competing=competing), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                path = root / "private.zip"
                setup = f"open({str(path)!r}, 'wb').write(b'competing')" if competing else ""
                saved, starts = self.launch(root, path, self.stream + self.data, child_setup=setup)
                self.assertEqual(starts, 1)
                self.assertEqual(saved["status"], "failed" if competing else "verified")
                self.assertEqual(path.read_bytes(), b"competing" if competing else self.data)
                if competing:
                    self.assertIn("did not publish a copy", saved["message"])
                else:
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                    self.assertEqual(saved["portable"], {**self.receipt, "exported": True})

    def test_rejected_destination_starts_no_child(self):
        for scenario in ("relative", "suffix", "link", "existing", "length", "lookup", "no-publication"):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                path = root / "private.zip"
                injections = ()
                if scenario == "relative":
                    path = Path("relative.zip")
                elif scenario == "suffix":
                    path = path.with_suffix(".tar")
                elif scenario == "link":
                    (root / "link").symlink_to(root, target_is_directory=True)
                    path = root / "link" / path.name
                elif scenario == "existing":
                    path.write_bytes(b"existing")
                elif scenario == "length":
                    path = root / ("é" * 128 + ".zip")
                elif scenario == "lookup":
                    original = os.stat

                    def unavailable(name, *args, **kwargs):
                        if name == path.name and kwargs.get("dir_fd") is not None:
                            raise PermissionError("synthetic lookup refusal")
                        return original(name, *args, **kwargs)

                    injections = (patch.object(privilege.os, "stat", side_effect=unavailable),)
                elif scenario == "no-publication":
                    injections = (patch.object(privilege, "publish_owner_zip", side_effect=OSError),)
                notices = []
                saved, starts = self.launch(root, "", self.stream + self.data, earlier=(path,),
                                            injections=injections, notices=notices)
                self.assertEqual((saved["status"], starts), ("cancelled", 0))
                self.assertIn("Nothing was stopped or created.", saved["message"])
                if scenario in ("no-publication", "lookup"):
                    self.assertTrue(any("Linux filesystem" in message and "encrypted" in message for message in notices))
                if scenario == "existing":
                    self.assertEqual(path.read_bytes(), b"existing")
                elif scenario != "length":
                    self.assertFalse(path.exists())

    def test_correct_destination_in_same_authenticated_run(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            occupied = root / "occupied.zip"
            occupied.write_bytes(b"existing")
            destination = root / "valid.zip"
            notices = []
            saved, starts = self.launch(root, destination, self.stream + self.data,
                                        earlier=(root / "missing" / "first.zip", occupied), notices=notices)
            self.assertEqual((saved["status"], starts), ("verified", 1))
            self.assertTrue(any("folder does not exist" in message for message in notices))
            self.assertTrue(any("Existing files are preserved" in message for message in notices))
            self.assertEqual(occupied.read_bytes(), b"existing")
            self.assertEqual(destination.read_bytes(), self.data)
            self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o600)

    def test_stream_failures_leave_no_copy(self):
        for stream, saved_receipt in ((b"", False), (b"instrumentation\n" + self.stream, False),
                                      (self.stream + self.data[:-1], True), (self.stream + self.data + b"?", True),
                                      (self.stream[:-65] + b"f" * 64 + b"\n" + self.data, True),
                                      (self.stream + b"?" + self.data[1:], True)):
            with self.subTest(stream=stream), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                path = root / "private.zip"
                saved, starts = self.launch(root, path, stream)
                self.assertEqual((saved["status"], starts), ("failed", 1))
                self.assertFalse(path.exists())
                self.assertEqual(self.receipt["name"] in saved["message"], saved_receipt)
                self.assertIn("review recovery", saved["message"].lower())
                self.assertIn("This attempt did not publish a copy", saved["message"])
                if not saved_receipt:
                    self.assertIn("A protected backup may have been saved", saved["message"])
                summaries = privilege.backup_envelope.saved_summaries(root)
                self.assertEqual(summaries, [self.summary] if saved_receipt else [])

    def test_before_work_outcome_and_ticket_cleanup(self):
        rechecks = iter((False, True, False))

        def recheck(state, reviewed):
            return {**reviewed, "effect": "Target changed"} if next(rechecks) else reviewed

        password_error = ValueError("Sudo authentication failed. Use your Ubuntu account password.")
        drift = (patch.object(privilege, "current_plan", side_effect=recheck),)
        for reason, auth_error, injections, ticket, expected, guidance in (
                ("interrupt", None, (patch("builtins.input", side_effect=[InterruptedError, ""]),), 0,
                 "refused", "Start Create and export backup again when ready"),
                ("end of input", None, (patch("builtins.input", side_effect=[EOFError, ""]),), 0,
                 "refused", "Start Create and export backup again when ready"),
                ("failed password", password_error, (), 0, "refused", "Use your Ubuntu account password"),
                ("changed review", None, drift, 0, "refused", "Review a new plan"),
                ("failed cleanup", password_error, (), 1, "failed", "Run sudo -k in Ubuntu")):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                destination = root / "private.zip"
                saved, starts = self.launch(root, destination, b"", ticket=ticket, injections=injections,
                                            authentication_error=auth_error)
                self.assertEqual((saved["status"], starts), (expected, 0))
                self.assertEqual("Nothing was stopped or created." in saved["message"], expected == "refused")
                self.assertIn(guidance, saved["message"])
                self.assertFalse(destination.exists())

        for exit_code, ticket, expected in (
                (protected_engine.BACKUP_UNSTARTED_EXIT, 0, "refused"),
                (protected_engine.BACKUP_UNSTARTED_EXIT, 1, "failed"),
                (1, 0, "failed")):
            with self.subTest(exit_code=exit_code, ticket=ticket), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                destination = root / "private.zip"
                saved, starts = self.launch(root, destination, b"", child_setup=f"raise SystemExit({exit_code})", ticket=ticket)
                self.assertEqual((saved["status"], starts), (expected, 1))
                self.assertEqual("Nothing was stopped or created" in saved["message"],
                                 exit_code == protected_engine.BACKUP_UNSTARTED_EXIT)
                self.assertEqual("sudo -k" in saved["message"], bool(ticket))
                self.assertFalse(destination.exists())

    def test_late_failure_preserves_published_copy(self):
        for failure, status, message in (("ticket", "failed", "sudo -k"),
                                         ("export", "failed", "Check that it was saved"),
                                         ("record", "uncertain", "Check Activity")):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                export = root / "export"
                export.mkdir(mode=0o700)
                path = export / "private.zip"
                original = os.fsync
                state_syncs = 0

                def sync(fd):
                    nonlocal state_syncs
                    info = os.fstat(fd)
                    if os.path.samestat(info, root.stat()):
                        state_syncs += 1
                    if failure == "export" and os.path.samestat(info, export.stat()):
                        raise OSError("synthetic failure")
                    if failure == "record" and state_syncs > 1 and os.path.samestat(info, root.stat()):
                        raise OSError("synthetic failure")
                    original(fd)

                saved, starts = self.launch(root, path, self.stream + self.data, ticket=int(failure == "ticket"),
                                            injections=(patch.object(privilege.os, "fsync", side_effect=sync),))
                self.assertEqual((saved["status"], starts), (status, 1))
                self.assertEqual(path.read_bytes(), self.data)
                self.assertIn(message, saved["message"])
                self.assertEqual(saved["portable"]["id"], self.receipt["id"])
                if failure != "record":
                    self.assertIn(self.receipt["name"], saved["message"])

    def test_changed_review_only_records_zero_steps_on_the_claimed_record(self):
        plan = {"kind": "managed", "operation": privilege.COMBINED_BACKUP}
        code = privilege.code_for(plan)
        for replaced in (False, True):
            with self.subTest(replaced=replaced), tempfile.TemporaryDirectory() as directory:
                state = Path(directory)
                record = state / f"privilege-{code}.json"
                review = {"status": "pending", "plan": plan}
                privilege.write_record(record, review)

                def revalidate(*_):
                    if replaced:
                        privilege.write_record(record, review)
                    raise ValueError("The reviewed backup changed. Rescan before continuing.")

                with (patch.object(privilege, "open", mock_open(), create=True),
                      patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True),
                      patch.object(privilege, "current_plan", side_effect=revalidate) as current,
                      patch.object(privilege, "verify_policy") as authenticate):
                    self.assertEqual(privilege.run(state, code), 1)
                    self.assertEqual(privilege.run(state, code), 1)
                current.assert_called_once_with(state, plan)
                authenticate.assert_not_called()
                self.assertTrue((state / f"claim-{code}").is_file())
                result = json.loads(record.read_text())
                if replaced:
                    self.assertEqual(result, review)
                else:
                    self.assertEqual(result["status"], "refused")
                    self.assertEqual(result["completed"], [])

    def test_force_killing_launcher_leaves_no_named_partial(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "private.zip"
            script = """import sys
from pathlib import Path
from hcm.privilege import create_export_portable
create_export_portable([sys.executable, '-c', sys.argv[2]], Path(sys.argv[1]), {})
"""
            child = (f"import os, time\nos.write(1, {(self.stream + self.data[:1])!r})\n"
                     "print('Transfer started', file=__import__('sys').stderr, flush=True)\n"
                     "time.sleep(1)\nos.write(1, b'next')")
            with subprocess.Popen([sys.executable, "-c", script, str(path), child], stderr=subprocess.PIPE) as launcher:
                try:
                    self.assertTrue(select.select([launcher.stderr], [], [], 10)[0])
                    self.assertEqual(launcher.stderr.readline(), b"Transfer started\n")
                finally:
                    launcher.kill()
                    launcher.communicate(timeout=10)
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_capacity_and_timeout_after_receipt_leave_no_copy(self):
        import errno

        for scenario in ("capacity", "timeout"):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as directory:
                fsync = os.fsync
                parse_receipt = privilege.backup_receipt
                wait = select.select
                received = False

                def receipt(line):
                    nonlocal received
                    response = parse_receipt(line)
                    received = True
                    return response

                def fail_sync(fd):
                    if scenario == "capacity" and received and os.fstat(fd).st_nlink == 0:
                        raise OSError(errno.ENOSPC, "fixture full")
                    fsync(fd)

                def wait_for_output(*args):
                    return ([], [], []) if received and scenario == "timeout" else wait(*args)

                root = Path(directory)
                path = root / "private.zip"
                saved, starts = self.launch(root, path, self.stream + self.data, injections=(
                    patch.object(privilege, "backup_receipt", side_effect=receipt),
                    patch.object(privilege.os, "fsync", side_effect=fail_sync),
                    patch.object(privilege.select, "select", side_effect=wait_for_output),
                ))
                self.assertEqual((saved["status"], starts), ("failed", 1))
                self.assertIn(self.receipt["name"], saved["message"])
                self.assertFalse(path.exists())


class PrivilegeTest(unittest.TestCase):
    def test_backup_and_deletion_password_wording_names_the_operation(self):
        import io
        from contextlib import nullcontext
        from hcm import inventory, managed_files, managed_service

        reference = "a" * 64
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            for operation, words in (
                ("delete-backup", "the selected backup"),
                ("delete-backups", "all protected backups"),
                ("delete-retained", "retained data"),
                ("delete-all", "all managed data and protected backups"),
            ):
                with self.subTest(operation=operation):
                    plan = privilege.managed_plan(state, "fixture", operation, reference,
                                                  backup="b" * 32 if operation == "delete-backup" else None)
                    self.assertEqual(plan["effect"], f"Permanently delete {words}.")
            for retained in (False, True):
                status = {"uninstall": {"reference": reference}, "backupStop": {"binding": reference, "roles": []}}
                with (patch.object(privilege, "retained_status", return_value="retained" if retained else None),
                      patch.object(inventory, "managed_installation", return_value="Missing" if retained else "Installed"),
                      patch.object(managed_service, "service_version", return_value="current"),
                      patch.object(managed_service, "UNIT_PATH", state / "absent.service"),
                      patch.object(managed_files.FileClient, "request") as request):
                    for operation, action in (("portable-create", "Create"),
                                              (privilege.COMBINED_BACKUP, "Create and export")):
                        with self.subTest(operation=operation, retained=retained):
                            response = io.StringIO(json.dumps(status))
                            response.status = 200
                            request.return_value = nullcontext(response)
                            plan = privilege.managed_plan(state, "fixture", operation, reference)
                            expected = ("from retained data." if retained else
                                        "after stopping managed sessions and Library copying. Both gateways stay stopped.")
                            self.assertEqual(plan["effect"], f"{action} an encrypted backup {expected}")

    @unittest.skipIf(os.getuid() == 0, "The privileged popup runner requires a regular user")
    def test_terminal_closed_during_backup_authentication_reports_interruption(self):
        from contextlib import redirect_stdout
        import io

        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            plan = {**privilege.with_sudo([["/usr/bin/true"]], "Create an encrypted backup."),
                    "kind": "managed", "operation": "portable-create"}
            code = privilege.code_for(plan)
            record = state / f"privilege-{code}.json"
            privilege.write_record(record, {"status": "pending", "plan": plan})
            with (redirect_stdout(io.StringIO()), patch("builtins.open", mock_open()), patch("builtins.input", return_value=""),
                  patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True),
                  patch("signal.signal"), patch.object(privilege, "current_plan", return_value=plan),
                  patch.object(privilege, "verify_policy", side_effect=lambda _: privilege.stop_for_signal()),
                  patch.object(privilege, "invoke", return_value=result()) as invoke,
                  patch.object(privilege.backup_envelope, "ensure_key") as ensure_key):
                self.assertEqual(privilege.run(state, code), 1)
            saved = json.loads(record.read_text())
            self.assertEqual(saved["status"], "interrupted")
            self.assertEqual(saved["completed"], [])
            ensure_key.assert_not_called()
            invoke.assert_called_once_with([SUDO, "-k"], capture=True)

    def test_accepts_only_qualified_default(self):
        default = listing()
        self.assertTrue(supported_listing(default, "operator"))
        self.assertFalse(supported_listing(default, "another"))
        for addition in ("timestamp_type=global", "!authenticate", "listpw=never"):
            self.assertFalse(supported_listing(default.replace("use_pty", "use_pty, " + addition), "operator"))
        self.assertFalse(supported_listing(default.replace("\tALL", "    Options: !authenticate\n\tALL"), "operator"))
        self.assertFalse(supported_listing(default + "Some unrecognised policy", "operator"))

    def test_mixed_policy_refuses_before_authentication(self):
        with patch("hcm.privilege.invoke", side_effect=[
            result(stdout="Sudo version 1.9.15"), result(),
            result(1, stderr="sudo: a password is required"), result()
        ]) as invoke:
            with self.assertRaises(ValueError):
                verify_policy({"actions": [["/usr/bin/apt-get", "install", "-y", "docker.io"]]})
            self.assertFalse(any("-v" in call.args[0] for call in invoke.call_args_list))

    def test_unqualified_sudo_rs_refuses_even_if_present(self):
        with patch("hcm.privilege.invoke", return_value=result(stderr="sudo-rs 0.2.5")) as invoke:
            with self.assertRaises(ValueError):
                verify_policy({"actions": []})
            self.assertEqual(invoke.call_count, 1)

    def test_ubuntu_2604_sudo_rs_requires_password_and_checks_cleanup(self):
        required = result(1, stderr="sudo: interactive authentication is required\n")
        policy = ("User operator may run the following commands on host:\n\n"
                  "Sudoers entry:\n    RunAsUsers: ALL\n    RunAsGroups: ALL\n    Commands:\n\tALL\n")
        plan = {"actions": [["/usr/bin/true"]], "cleanup": [["/usr/bin/id", "-u"]],
                "effect": "Check the selected action."}
        for suffix in ("", "-0ubuntu1", "-0ubuntu1.2", "-0ubuntu1.3"):
            with self.subTest(suffix=suffix), patch("hcm.privilege.pwd.getpwuid") as user, patch(
                    "hcm.privilege.invoke", side_effect=[result(stdout=f"sudo-rs 0.2.13{suffix}\n"),
                    result(), required, required, required, result(), result(stdout=policy)]) as invoke:
                user.return_value.pw_name = "operator"
                verify_policy(plan)
                self.assertEqual(invoke.call_args_list[4].args[0], [SUDO, "-n", "-l", "--", "/usr/bin/id", "-u"])
                self.assertEqual(invoke.call_args_list[5].args[0], [SUDO, "-p", plan["effect"], "-v"])

    def test_modern_sudo_rs_fails_closed_before_prompt(self):
        version = result(stdout="sudo-rs 0.2.13-0ubuntu1.2\n")
        required = result(1, stderr="sudo: interactive authentication is required\n")
        for replies in ([result(stdout="sudo-rs 0.2.130")], [result(stdout="sudo-rs 0.2.13-custom")],
                        [result(stdout=version.stdout, stderr="warning")], [version, result(), result()],
                        [version, result(), result(1, stderr="unknown")], [version, result(), required, result()]):
            with self.subTest(replies=replies), patch("hcm.privilege.invoke", side_effect=replies) as invoke:
                with self.assertRaises(ValueError):
                    verify_policy({"actions": [["/usr/bin/id", "-u"]]})
                self.assertFalse(any("-v" in call.args[0] for call in invoke.call_args_list))

    def test_sudo_rs_listing_requires_single_password_required_rule(self):
        default = ("User operator may run the following commands on host:\n\n"
                   "Sudoers entry:\n    RunAsUsers: ALL\n    RunAsGroups: ALL\n"
                   "    Commands:\n\tALL\n")
        self.assertTrue(supported_listing(default, "operator", rust=True))
        tagged = default.replace("    Commands:", "    Options: !authenticate\n    Commands:")
        self.assertFalse(supported_listing(tagged, "operator", rust=True))
        self.assertFalse(supported_listing(default + tagged, "operator", rust=True))


    def test_protected_connection_accepts_owner_docker_group(self):
        import stat
        import struct
        from hcm import protected_engine

        with (patch("os.geteuid", return_value=0),
              patch("os.getgrouplist", return_value=[100, 101]) as groups,
              patch.object(protected_engine, "socket_snapshot", return_value=(1, 2, 101, stat.S_IFSOCK | 0o660)),
              patch.object(protected_engine.socket, "socket") as socket):
            connection = socket.return_value
            connection.getsockopt.return_value = struct.pack("3i", 42, 0, 0)
            self.assertIs(protected_engine.connect(1000), connection)
            connection.connect.assert_called_once_with(str(protected_engine.DOCKER_SOCKET))
            groups.assert_not_called()

    def test_protected_refusal_emits_only_safe_reason(self):
        import io
        from hcm import managed_service, protected_engine

        with (patch("sys.argv", ["managed_service.py", "install", "/private"]),
              patch("os.geteuid", return_value=0),
              patch.object(managed_service, "install", side_effect=lambda state: protected_engine.connect(1000)),
              patch.object(protected_engine, "socket_snapshot", side_effect=protected_engine.EngineRefused("unsafe socket")),
              patch("sys.stderr", new_callable=io.StringIO) as err):
            with self.assertRaisesRegex(SystemExit, "Cannot verify the Docker socket"):
                managed_service.main()
            self.assertEqual(err.getvalue(), "HCM-FAILURE:docker-socket\n")

    @unittest.skipIf(os.getuid() == 0, "The privileged popup runner requires a regular user")
    def test_cloud_picker_clears_sudo_and_records_result_without_dismissal(self):
        import json
        from pathlib import Path
        import tempfile
        from hcm import privilege, protected_engine

        for rc, status in [(0, "verified"), (1, "failed"), (protected_engine.PROVIDER_CANCELLED, "cancelled"),
                           (protected_engine.PROVIDER_INVALID, "failed"), (protected_engine.PROVIDER_UNCHANGED, "unchanged")]:
            with self.subTest(rc=rc), tempfile.TemporaryDirectory() as directory:
                state = Path(directory)
                plan = privilege.managed_plan(state, "nonce", "cloud-provider", "a" * 64, "cloud")
                code = privilege.code_for(plan)
                record = state / f"privilege-{code}.json"
                privilege.write_record(record, {"status": "pending", "plan": plan})

                with (patch("builtins.open", mock_open()), patch("builtins.print"),
                      patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True),
                      patch("signal.signal"), patch.object(privilege, "verify_policy"),
                      patch.object(privilege, "invoke", side_effect=[result(rc, "private-code", "private-code"), result()]) as invoke,
                      patch("builtins.input") as pause):
                    self.assertEqual(privilege.run(state, code), int(rc != 0))
                    pause.assert_not_called()
                    self.assertFalse(invoke.call_args_list[0].kwargs["capture"])
                    self.assertEqual(invoke.call_args.args[0], [SUDO, "-k"])
                    self.assertNotIn("private-code", record.read_text())
                    saved = json.loads(record.read_text())
                    self.assertEqual(saved["status"], status)
                    self.assertTrue(saved["providerFinished"])

    @unittest.skipIf(os.getuid() == 0, "The privileged popup runner requires a regular user")
    def test_only_unattended_recovery_releases_attention_after_authentication(self):
        cases = [("portable-recover", None, True), ("repair-service", None, True),
                 ("recover-transaction", None, True), ("portable-recover", "keep", False),
                 ("cloud-provider-online", None, False)]
        for operation, choice, unattended in cases:
            with self.subTest(operation=operation, choice=choice), tempfile.TemporaryDirectory() as directory:
                state = Path(directory)
                plan = {**privilege.with_sudo([["/usr/bin/false"]], "Test"), "kind": "managed",
                        "operation": operation, "choice": choice}
                code = privilege.code_for(plan)
                record = state / f"privilege-{code}.json"
                initial = {"status": "pending", "plan": plan}
                privilege.write_record(record, initial)

                def verify(_):
                    self.assertEqual(json.loads(record.read_text()), initial)

                def invoke(command, **_):
                    if command == [SUDO, "-k"]:
                        return result()
                    running = json.loads(record.read_text())
                    if unattended:
                        self.assertEqual(running["operation"], operation)
                        self.assertIs(running["needsOwner"], False)
                    else:
                        self.assertEqual(running, initial)
                    return result(1)

                with (patch("builtins.open", mock_open()), patch("builtins.print"),
                      patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True),
                      patch("signal.signal"), patch.object(privilege, "current_plan", return_value=plan) as recheck,
                      patch.object(privilege, "verify_policy", side_effect=verify), patch.object(privilege, "invoke", side_effect=invoke)):
                    self.assertEqual(privilege.run(state, code), 1)
                    self.assertEqual(recheck.call_count, 2)

    @unittest.skipIf(os.getuid() == 0, "The privileged popup runner requires a regular user")
    def test_apt_failure_names_the_reviewed_package_and_stage_without_output(self):
        packages = {"docker": "docker.io", **privilege.PREREQUISITES}
        for kind, package in packages.items():
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                state = Path(directory)
                plan = {**privilege.with_sudo([[privilege.APT, "install", "-y", "--no-remove", package]], "Test"),
                        "kind": kind, "target": package}
                code = privilege.code_for(plan)
                record = state / f"privilege-{code}.json"
                privilege.write_record(record, {"status": "pending", "plan": plan})
                with (patch("builtins.open", mock_open()), patch("builtins.print"),
                      patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True),
                      patch("signal.signal"), patch.object(privilege, "current_plan", return_value=plan),
                      patch.object(privilege, "verify_policy"),
                      patch.object(privilege, "invoke", side_effect=[result(42, "private output", "private output"), result()])):
                    self.assertEqual(privilege.run(state, code), 1)
                saved = json.loads(record.read_text())
                self.assertEqual(saved["status"], "failed")
                self.assertIn(f"{package} installation failed during apt install (exit status 42)", saved["message"])
                self.assertIn("rescan prerequisites", saved["message"])
                self.assertNotIn("private output", record.read_text())

    @unittest.skipIf(os.getuid() == 0, "The privileged popup runner requires a regular user")
    def test_policy_interruption_survives_terminal_exit(self):
        for failure, ticket in ((EOFError("private"), 0), (OSError("private"), 1)):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                state = Path(directory)
                plan = {**privilege.with_sudo([["/usr/bin/false"]], "Test"), "kind": "managed"}
                code = privilege.code_for(plan)
                record = state / f"privilege-{code}.json"
                privilege.write_record(record, {"status": "pending", "plan": plan})
                with (patch("builtins.open", mock_open()), patch("builtins.print"), patch("signal.signal"),
                      patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True),
                      patch.object(privilege, "current_plan", return_value=plan),
                      patch.object(privilege, "verify_policy", side_effect=failure),
                      patch.object(privilege, "invoke", return_value=result(ticket))):
                    self.assertEqual(privilege.run(state, code), 1)
                saved = json.loads(record.read_text())
                self.assertIn("Review Activity and rescan", saved["message"])
                self.assertNotIn("private", saved["message"])
                self.assertEqual("sudo -k" in saved["message"], bool(ticket))
                self.assertEqual(saved["completed"], [])

    @unittest.skipIf(os.getuid() == 0, "The privileged popup runner requires a regular user")
    def test_failed_step_saves_safe_reason_and_clears_ticket_without_dismissal(self):
        import json
        from pathlib import Path
        import tempfile
        from hcm import privilege, discovery

        for marker, reason in [("docker-socket", "Docker socket"), ("unknown", "administrator command failed"),
                               ("agent-unavailable", "Check registry"), ("agent-changed", "Check releases"),
                               ("agent-missing", "Restore that exact image"), ("portable-creation", "Check storage")]:
            with self.subTest(marker=marker), tempfile.TemporaryDirectory() as directory:
                state = Path(directory)
                plan = {**privilege.with_sudo([["/usr/bin/false"]], "Test"), "kind": "managed"}
                code = privilege.code_for(plan)
                record = state / f"privilege-{code}.json"
                privilege.write_record(record, {"status": "pending", "plan": plan})

                failure = result(1, stdout="secret", stderr=f"secret\nHCM-FAILURE:{marker}\n")
                with (patch("builtins.open", mock_open()), patch("builtins.print"),
                      patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True),
                      patch("signal.signal"), patch.object(privilege, "current_plan", return_value=plan),
                      patch.object(privilege, "verify_policy"), patch.object(privilege, "invoke", side_effect=[failure, result()]) as invoke,
                      patch("builtins.input") as pause):
                    self.assertEqual(privilege.run(state, code), 1)
                    self.assertTrue(invoke.call_args_list[0].kwargs["stream_stdout"])
                    self.assertTrue(invoke.call_args_list[0].kwargs["capture"])
                    pause.assert_not_called()
                    self.assertEqual(invoke.call_args.args[0], [SUDO, "-k"])
                saved = json.loads(record.read_text())
                self.assertEqual(saved["status"], "failed")
                self.assertIn(reason, saved["message"])
                self.assertNotIn("secret", record.read_text())
                saved["message"] = "secret"
                privilege.write_record(record, saved)
                report = discovery.diagnostic_report(state, "test")
                self.assertNotIn("secret", json.dumps(report))
                row = report["operations"][0]
                self.assertEqual((row["exitCode"], row["completed"], row["remaining"]), (1, 0, 1))
                self.assertIn(reason, row["reason"])

    @unittest.skipIf(os.getuid() == 0, "The privileged popup runner requires a regular user")
    def test_interactive_assignment_results_keep_only_fixed_reasons(self):
        import io
        import json
        from pathlib import Path
        import tempfile
        from hcm import discovery, managed_service, privilege, protected_engine

        for code, status in (("assignment-cancelled", "cancelled"), ("assignment-stale", "refused"),
                             ("assignment-ollama", "failed"), ("assignment-docker-socket", "failed"),
                             ("assignment-docker-policy", "failed"), ("assignment-docker-tcp", "failed"),
                             ("assignment-history", "refused"), ("assignment-workers", "failed"),
                             ("assignment-docker-operation", "failed"), ("assignment-storage-full", "failed"),
                             ("assignment-cloud-boundary", "failed"), ("assignment-saved", "failed"),
                             ("assignment-recovery", "failed"), ("assignment-restart", "refused"),
                             ("setup-busy", "failed"), ("docker-operation", "failed"),
                             ("storage-full", "failed"), ("model-token", "failed"),
                             ("protected-service", "failed"), (None, "verified")):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as directory:
                state = Path(directory)
                plan = {**privilege.with_sudo([["/usr/bin/false"]], "Test"), "kind": "managed",
                        "operation": "assign-servers", "awaitRestart": False}
                key = privilege.code_for(plan)
                record = state / f"privilege-{key}.json"
                privilege.write_record(record, {"status": "pending", "plan": plan})
                rc = 0
                if code:
                    if code.startswith("assignment-"):
                        error = managed_service.AssignmentRefused(code)
                    elif code == "model-token":
                        error = managed_service.ModelTokenRefused("private-canary")
                    elif code == "protected-service":
                        error = PermissionError("private-canary")
                    else:
                        error = protected_engine.EngineRefused("private-canary", code)
                    with (patch("sys.argv", ["hcm", "assign-servers", "ref", "--assignments", "{}"]),
                          patch("os.geteuid", return_value=0), patch.object(managed_service, "review_assignments", side_effect=error),
                          patch("sys.stderr", new_callable=io.StringIO) as terminal, self.assertRaises(SystemExit) as end):
                        managed_service.main()
                    rc = end.exception.code
                    self.assertIsInstance(rc, int)
                    self.assertIn(protected_engine.FAILURES[code], terminal.getvalue())
                    self.assertNotIn("private-canary", terminal.getvalue())
                with (patch("builtins.open", mock_open()), patch("builtins.print"), patch("builtins.input"),
                      patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True),
                      patch("signal.signal"), patch.object(privilege, "current_plan", return_value=plan),
                      patch.object(privilege, "verify_policy"),
                      patch.object(privilege, "invoke", side_effect=[result(rc, None, None), result()]) as invoke):
                    self.assertEqual(privilege.run(state, key), int(bool(code)))
                    self.assertFalse(invoke.call_args_list[0].kwargs["capture"])
                    self.assertEqual(invoke.call_count, 2)
                saved = json.loads(record.read_text())
                self.assertEqual(saved["status"], status)
                self.assertEqual(saved.get("failure"), code)
                self.assertNotIn("private-canary", record.read_text())
                privilege.write_record(record, {**saved, "message": "private-canary"})
                report = discovery.diagnostic_report(state, "test")
                self.assertNotIn("private-canary", json.dumps(report))
                row, = report["operations"]
                self.assertEqual(row["operation"], "Model server assignments")
                self.assertEqual(row["status"], status)
                if code:
                    self.assertEqual(row["reason"], discovery.REPORT_REASONS[code])
                    if code in ("assignment-workers", "assignment-docker-socket", "assignment-docker-policy",
                                "assignment-docker-tcp", "assignment-saved", "assignment-storage-full", "assignment-cloud-boundary",
                                "assignment-docker-operation", "assignment-recovery"):
                        self.assertTrue(row["recovery"])
                    if code == "assignment-ollama":
                        self.assertEqual(rc, 71)
                        self.assertFalse(row.get("recovery"))
                    self.assertEqual(row["exitCode"], rc)
                else:
                    self.assertNotIn("reason", row)

    @unittest.skipIf(os.getuid() == 0, "The privileged popup runner requires a regular user")
    def test_batch_executes_every_confirmed_command_in_order(self):
        import json
        from pathlib import Path
        import tempfile

        from hcm.privilege import DPKG, code_for, run, with_sudo, write_record

        actions = [["/usr/bin/apt-get", "update"],
                   ["/usr/bin/apt-get", "install", "-y", "bubblewrap"]]
        plan = {**with_sudo(actions, "Install bubblewrap."), "kind": "bubblewrap", "target": "bubblewrap"}
        code = code_for(plan)
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            record = state / f"privilege-{code}.json"
            write_record(record, {"status": "pending", "plan": plan})
            completed = []

            def invoke(argv, **_):
                if argv[0] == DPKG:
                    return result(stdout="installed")
                if argv[:3] == [SUDO, "-n", "--"]:
                    completed.append(argv[3:])
                return result()

            with (patch("builtins.open", mock_open()),
                  patch("builtins.print"),
                  patch("hcm.privilege.sys.stdin.isatty", return_value=True),
                  patch("hcm.privilege.sys.stdout.isatty", return_value=True),
                  patch("hcm.privilege.signal.signal"),
                  patch("hcm.privilege.current_plan", return_value=plan),
                  patch("hcm.privilege.verify_policy"),
                  patch("hcm.privilege.invoke", side_effect=invoke)):
                self.assertEqual(run(state, code), 0)
            self.assertEqual(completed, actions)
            self.assertEqual(len(completed), 2)
            self.assertEqual(json.loads(record.read_text())["remaining"], [])


class LifecyclePlanTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name)
        self.enterContext(patch.dict(os.environ, {"XDG_DATA_HOME": str(self.state / "data")}))

    def plan(self, operation, reference="a" * 64, **options):
        from hcm.privilege import current_plan, managed_plan
        plan = managed_plan(self.state, "nonce", operation, reference, **options)
        self.assertEqual(plan, current_plan(self.state, plan, options.get("selected_source")))
        return plan

    def test_maintenance_prompts_describe_the_approved_effect(self):
        profile = "research"
        cases = (
            ("remove-profile", dict(environment="local", profile=profile),
             "Deleting the profile Local Hermes / research and its private sessions is permanent. Make a backup first and save any keys separately."),
            ("credentials", dict(environment="local", profile=profile, keys=["TOKEN"]),
             "Deleting the selected saved keys from Local Hermes / research is permanent. Back up the keys separately first because HCM backups exclude them."),
            ("dispatch", dict(environment="local", profiles=[profile]), "Set the Local Kanban dispatch list."),
            ("cloud-provider-online", dict(environment="cloud"), "Open Cloud network access to sign in to a Hermes provider."),
            ("cloud-provider", dict(environment="cloud"), "Open Hermes provider settings without network access."),
        )
        for operation, kwargs, effect in cases:
            with self.subTest(operation=operation):
                self.assertEqual(self.plan(operation, **kwargs)["effect"], effect)

    def test_restore_prompt_distinguishes_a_clean_destination_and_replacement(self):
        source = self.state / "restore.zip"
        self.make_reviewed_zip(source)
        candidate = {"version": "1.2.3"}
        with patch("hcm.agent_release.identity", return_value=candidate):
            for reference, kwargs, effect in (
                (None, dict(agent=candidate), "Install managed Hermes and restore the selected backup."),
                (None, dict(destination_reference="a" * 64), "Replace both homes and stores with the selected backup."),
                ("a" * 64, {}, "Continue the interrupted restore using the same ZIP."),
            ):
                with self.subTest(effect=effect):
                    plan = privilege.managed_plan(self.state, "nonce", "portable-restore", reference,
                                                  source=str(source), **kwargs)
                    self.assertEqual(plan["effect"], effect)

    def test_restore_effect_tracks_the_reviewed_data_for_both_sources(self):
        from hcm.managed_service import retained_restore_review

        source = self.state / "restore.zip"
        self.make_reviewed_zip(source)
        privilege.remember_backup(self.state, CombinedBackupTest.receipt)
        empty = retained_restore_review(None, None, {"mode": "backups-only"})
        for selection in ({"source": str(source)}, {"backup": CombinedBackupTest.identifier}):
            for destination, expected in (
                (empty, "Install managed Hermes and restore the selected backup."),
                ("a" * 64, "Replace both homes and stores with the selected backup."),
            ):
                with self.subTest(destination=destination, source=next(iter(selection))):
                    plan = self.plan("portable-restore", None, destination_reference=destination, **selection)
                    self.assertEqual(plan["effect"], expected)
                    self.assertIn(destination, plan["actions"][0])
            self.assertEqual(self.plan("portable-restore", **selection)["effect"],
                             "Continue the interrupted restore using the same ZIP.")

    def test_recovery_instructions_avoid_retired_tabs(self):
        for code in protected_engine.FAILURES:
            with self.subTest(code=code):
                self.check_refusal("repair-service", code)
                self.assertNotRegex(protected_engine.FAILURES[code], r"\b(Components|Backup and recovery|Agents|Checks|Models|Inference|Configure Local Providers|Check official Linux release)\b")

    def test_external_zip_reports_only_fixed_refusals_to_terminal_and_activity(self):
        for op, marker in (("portable-inspect", "restore-preparation"), ("portable-restore", "agent-unavailable"),
                           ("portable-restore", "private-marker")):
            self.check_refusal(op, marker)

    def test_interactive_recovery_preserves_prompts_and_only_fixed_reasons(self):
        for op, options in (("portable-recover", dict(reference="a" * 64)), ("repair-service", {}),
                            ("recover-transaction", dict(reference="a" * 64)),
                            ("portable-restore", {}),
                            ("reinstall", dict(reference="a"*64, choice="reuse")),
                            ("resume-removal", dict(reference="a"*64, mode="keep"))):
            for marker in ("docker-operation", "recovery-changed", "private-marker"):
                with self.subTest(op=op, options=options, marker=marker):
                    self.check_refusal(op, marker, **options)

    def check_refusal(self, operation, marker, **options):
        from hcm import discovery

        state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source = state / "private-marker.zip"
        external = operation in ("portable-inspect", "portable-restore")
        if external:
            self.make_reviewed_zip(source)
            options = {**options, "source": str(source)}
        if operation == "portable-restore":
            options["destination_reference"] = "a" * 64
        plan = privilege.managed_plan(state, "nonce", operation, **options)
        code = privilege.code_for(plan)
        record = state / f"privilege-{code}.json"
        privilege.write_record(record, {"status": "pending", "plan": plan})
        content = source.read_bytes() if external else None

        def child(args, **kwargs):
            if args == [SUDO, "-k"]:
                return result()
            self.assertIn(operation, args)
            if external:
                self.assertEqual(kwargs["stdin"].read(), content)
            else:
                self.assertIsNone(kwargs.get("stdin"))
            if options.get("mode") != "keep":
                self.assertIsNone(kwargs.get("stdout"))
            raw = f"private-marker token=secret\nHCM-FAILURE:{marker}\n"
            return result(1, stderr=raw if kwargs.get("stderr") == subprocess.PIPE else None)

        with (patch("builtins.open", mock_open()), patch("builtins.print") as terminal,
              patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True),
              patch("signal.signal"), patch.object(privilege, "verify_policy"),
              patch.object(privilege.backup_envelope, "read_key", return_value={"id": CombinedBackupTest.summary["keyId"]}),
              patch.object(subprocess, "run", side_effect=child) as run,
              patch("builtins.input", side_effect=[""])):
            self.assertEqual(privilege.run(state, code), 1)
            self.assertEqual(run.call_args.args[0], [SUDO, "-k"])
        expected = marker if marker != "private-marker" else "administrator-step"
        saved = json.loads(record.read_text())
        report = discovery.diagnostic_report(state, "test")
        self.assertEqual((saved["failure"], saved["status"], saved["exitCode"]), (expected, "failed", 1))
        if operation == "resume-removal":
            self.assertEqual(privilege.retained_status(state), "removing")
        if operation == "repair-service":
            self.assertTrue((state / "managed-update.json").exists())
        self.assertEqual(report["operations"][0]["reason"], discovery.REPORT_REASONS[expected])
        output = str(terminal.call_args_list)
        self.assertIn(protected_engine.FAILURES[expected], output)
        self.assertNotRegex(output + str(saved) + str(report), "private-marker|token=secret")

    def test_only_live_server_choices_reach_the_private_terminal(self):
        from contextlib import nullcontext
        import io
        import json
        key = "hcm-" + "1" * 16
        row = dict(id=key, role="neither", port=1234, listening=True)
        status = dict(serverReview="a" * 64, localServers=[row],
                      environments=[dict(environment=role, running=False) for role in ("local", "cloud")])

        def evidence(*args):
            reply = io.StringIO(json.dumps(status))
            reply.status = 200
            return nullcontext(reply)

        with patch("hcm.managed_service.service_version", return_value="current"), \
                patch("hcm.managed_files.FileClient.request", side_effect=evidence):
            plan = self.plan("assign-servers", assignments={key: "local"})
            self.assertIn("assign-servers", plan["actions"][0])
            self.assertIn("1234", plan["settings"][0])
            status["environments"][0]["running"] = True
            for stop in (None, {"role": "cloud", "workers": 2}, {"role": "local", "workers": -1}):
                status["serverStop"] = stop
                with self.assertRaises(ValueError):
                    self.plan("assign-servers", assignments={key: "local"})
            status["serverStop"] = {"role": "local", "workers": 2}
            plan = self.plan("assign-servers", assignments={key: "local"})
            self.assertIn("2 active Kanban tasks", plan["settings"][-1])
            for changes in ({}, {key: "cloud"}, {key: "neither"}, {"hcm-" + "2" * 16: "local"}):
                with self.assertRaises(ValueError):
                    self.plan("assign-servers", assignments=changes)
            row["listening"] = False
            with self.assertRaises(ValueError):
                self.plan("assign-servers", assignments={key: "local"})

    def test_inspect_cloud_is_read_only(self):
        plan = self.plan("inspect-cloud", reference=None)
        self.assertEqual(plan["actions"][0][-1], "inspect-cloud")
        with self.assertRaises(ValueError):
            self.plan("inspect-cloud")

    @staticmethod
    def make_reviewed_zip(path):
        # This fixture exercises review and the runner's argument binding. The protected reader is mocked.
        with ZipFile(path, "w") as archived:
            archived.writestr("about.json", json.dumps(CombinedBackupTest.summary))
            archived.writestr("data.zip.gpg", b"test transport bytes")

    def test_portable_review_describes_the_authorized_destination(self):
        source = self.state / "review.zip"
        self.make_reviewed_zip(source)
        for operation, wording in (
            ("portable-inspect", "destination Agent"),
            ("portable-restore", "recorded Agent"),
            ("portable-export", "recorded Agent"),
        ):
            with self.subTest(operation=operation):
                plan = self.plan(operation, reference="a" * 64 if operation == "portable-export" else None,
                                 backup="b" * 32 if operation == "portable-export" else None,
                                 source=str(source) if operation in {"portable-inspect", "portable-restore"} else None,
                                 destination_reference="a" * 64 if operation == "portable-restore" else None)
                self.assertIn(wording, plan["settings"][0])
                self.assertNotIn("@sha256:", plan["settings"][0])
        from test_guided_setup import agent_candidate

        agent = agent_candidate()
        plan = self.plan("portable-restore", reference=None, source=str(source), agent=agent)
        self.assertEqual(plan["agent"], agent)
        self.assertIn("Use the reviewed Agent release.", plan["settings"])

    @unittest.skipIf(os.getuid() == 0, "The privileged popup runner requires a regular user")
    def test_cancelling_backup_key_selection_never_starts_restore(self):
        source = self.state / "restore.zip"
        self.make_reviewed_zip(source)
        saved_backup = CombinedBackupTest.receipt
        privilege.remember_backup(self.state, saved_backup)
        for selection in ({"source": str(source)}, {"backup": saved_backup["id"]}):
            with self.subTest(selection=selection):
                plan = self.plan("portable-restore", reference=None, destination_reference="b" * 64, **selection)
                code = privilege.code_for(plan)
                record = self.state / f"privilege-{code}.json"
                privilege.write_record(record, {"status": "pending", "plan": plan})
                with (patch("builtins.open", mock_open()), patch("builtins.print"),
                      patch("builtins.input", return_value=""), patch("signal.signal"),
                      patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True),
                      patch.object(privilege.backup_envelope, "read_key", side_effect=FileNotFoundError),
                      patch.object(privilege, "verify_policy") as authenticate,
                      patch.object(subprocess, "run", return_value=result()) as command):
                    self.assertEqual(privilege.run(self.state, code), 1)
                authenticate.assert_not_called()
                self.assertEqual([entry.args[0] for entry in command.call_args_list], [[SUDO, "-k"]])
                saved = json.loads(record.read_text())
                self.assertEqual(saved["status"], "cancelled")
                self.assertEqual(saved["completed"], [])
                self.assertFalse(list(self.state.glob("backup-key-*.json")))

    def test_portable_operations_never_pass_owner_path_to_the_privileged_entry(self):
        import sys
        from hcm.privilege import export_portable
        for operation, backup in (("portable-create", None), ("portable-export", "b" * 32)):
            with (patch("hcm.privilege.retained_status", return_value="retained"),
                  patch("hcm.managed_service.UNIT_PATH", self.state / "missing.service"),
                  patch("hcm.inventory.managed_installation", return_value="Missing")):
                plan = self.plan(operation, backup=backup)
            self.assertNotIn(str(self.state), " ".join(plan["actions"][0]))
            self.assertIn("--reference", plan["actions"][0])
            with self.assertRaisesRegex(ValueError, "Choose|Review"):
                self.plan(operation, reference=None, backup=backup)
        with self.assertRaises(ValueError):
            self.plan("portable-export", reference=None, backup="/tmp/external.zip")
        script = "import hashlib,sys; data=b'fixture'; print(hashlib.sha256(data).hexdigest(),flush=True); sys.stdout.buffer.write(data)"
        dest = self.state / "copy.zip"
        with self.assertRaises(ValueError):
            export_portable([sys.executable, "-c", script.replace("write(data)", "write(data[:1])")], dest)
        self.assertFalse(dest.exists())
        self.assertFalse(list(self.state.glob(".partial-*")))
        export_portable([sys.executable, "-c", script], dest)
        self.assertEqual(dest.read_bytes(), b"fixture")
        self.assertEqual(dest.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(FileExistsError):
            export_portable([sys.executable, "-c", script], dest)

    def test_native_portable_review_rechecks_bytes_on_the_passed_descriptor(self):
        source = self.state / "selected-private.zip"
        self.make_reviewed_zip(source)
        reference = "a" * 64
        with source.open("rb") as stream:
            plan = self.plan("portable-inspect", reference=None, source=reference, selected_source=stream)
            self.assertEqual(plan, privilege.current_plan(self.state, plan, stream))
        self.assertTrue(plan["nativeSource"])
        self.assertNotIn(str(source), json.dumps(plan))
        self.assertNotIn(reference, " ".join(plan["actions"][0]))
        with self.assertRaises(ValueError):
            privilege.current_plan(self.state, plan)
        with ZipFile(source, "w") as archive:
            archive.writestr("about.json", json.dumps(CombinedBackupTest.summary))
            archive.writestr("data.zip.gpg", b"different bytes")
        with source.open("rb") as changed:
            self.assertNotEqual(plan, privilege.current_plan(self.state, plan, changed))

    def test_native_saved_export_stages_only_exact_reviewed_bytes(self):
        data = b"test ZIP stream"
        digest = hashlib.sha256(data).hexdigest()
        plan = {"operation": "portable-export", "reference": digest, "outputSize": str(len(data))}
        for suffix in (b"", b"trailing"):
            code = f"import sys; sys.stdout.buffer.write({digest.encode() + b'\n' + data + suffix!r})"
            with tempfile.TemporaryFile(dir=self.state) as output:
                if suffix:
                    with self.assertRaises(ValueError):
                        privilege.stage_native_backup([sys.executable, "-c", code], output, plan, {}, self.state)
                else:
                    result = privilege.stage_native_backup([sys.executable, "-c", code], output, plan, {}, self.state)
                    self.assertEqual(json.loads(result.stdout), {"size": len(data), "digest": digest})

    def test_modes_are_explicit_and_paths_are_never_accepted(self):
        from hcm.managed_service import CODE
        action = self.plan("remove-managed", mode="keep")["actions"][0]
        self.assertEqual(action[2:], [str(CODE / "hcm/managed_service.py"), "remove-managed", "a" * 64, "--mode", "keep"])
        for operation, options in (("remove-managed", {"mode": ""}), ("remove-managed", {"mode": "all"}),
                                   ("uninstall-update", {}), ("uninstall-update", {"mode": "backup"}),
                                   ("resume-removal", {"mode": "purge"}), ("recover-update", {"mode": "delete"}),
                                   ("reinstall", {"choice": "../../etc"}), ("backup", {"choice": "fresh"}),
                                   ("remove-managed", {"mode": "delete", "reference": "short"})):
            with self.subTest(operation=operation, options=options), self.assertRaises(ValueError):
                self.plan(operation, **options)
        with self.assertRaises(ValueError):
            self.plan("remove-managed")
        with self.assertRaises(ValueError):
            self.plan("uninstall-update", mode="delete")

    @unittest.skipIf(os.getuid() == 0, "The privileged popup runner requires a regular user")
    def test_results_keep_hints_accurate_and_never_claim_a_failed_removal(self):
        import json
        from hcm import privilege
        for operation, options, rc, stderr, stdout, expected, hint in (
                ("install", {"reference": None}, 1, "HCM-FAILURE:setup-conflict\n", "", "failed", None),
                ("remove-managed", {"mode": "keep"}, 1, "HCM-FAILURE:removal-changed\n", "", "failed", None),
                ("remove-managed", {"mode": "keep"}, 0, "", "HCM-KEPT:" + "b" * 64 + "\n", "verified", "retained"),
                ("remove-managed", {"mode": "keep"}, 1, "HCM-FAILURE:removal-incomplete\n", "", "failed", "removing"),
                ("inspect-recovery", {"reference": None}, 0, "", '{"state": "removing", "mode": "delete"}', "verified", "removing")):
            with self.subTest(operation=operation, rc=rc, stderr=stderr):
                (self.state / "managed-retained.json").unlink(missing_ok=True)
                plan = self.plan(operation, **options)
                code = privilege.code_for(plan)
                record = self.state / f"privilege-{code}.json"
                (self.state / f"claim-{code}").unlink(missing_ok=True)
                privilege.write_record(record, {"status": "pending", "plan": plan})

                def invoke(argv, **_):
                    return result(rc, stdout, stderr) if argv[:3] == [SUDO, "-n", "--"] else result()

                with (patch.object(privilege, "invoke", side_effect=invoke), patch.object(privilege, "verify_policy"),
                      patch("sys.stdin") as stdin, patch("sys.stdout") as output, patch("builtins.open", mock_open()),
                      patch("builtins.input"), patch.object(privilege, "private_directory")):
                    stdin.isatty.return_value = output.isatty.return_value = True
                    privilege.run(self.state, code)
                saved = json.loads(record.read_text())
                self.assertEqual(saved["status"], expected)
                if operation in ("install", "inspect-recovery"):
                    self.assertEqual(saved["operation"], operation)
                marker = self.state / "managed-retained.json"
                self.assertEqual(json.loads(marker.read_text())["status"] if marker.exists() else None, hint)
                receipt = self.state / "managed-reuse.json"
                if options.get("mode") == "keep" and rc == 0:
                    self.assertEqual(json.loads(receipt.read_text()), {"reference": "b" * 64})
                else:
                    self.assertFalse(receipt.exists())


    @unittest.skipIf(os.getuid() == 0, "The privileged popup runner requires a regular user")
    def test_failed_desktop_retirement_retries_only_that_step(self):
        import base64
        from hcm import privilege
        from hcm.desktop_client import DESKTOP_PACKAGES, desktop_lock, package_name, register_desktop_entries
        register_desktop_entries()
        entries = self.state / "data/applications"
        self.assertEqual(len(list(entries.glob("hcm-hermes-*.desktop"))), 2)
        packages = self.state / DESKTOP_PACKAGES
        packages.mkdir(mode=0o700)
        arch = {"x86_64": "x86_64", "aarch64": "arm64"}[os.uname().machine]
        data = b"synthetic"
        release = {"version": "1.2.3", "architecture": arch, "size": len(data),
                   "sha512": base64.b64encode(hashlib.sha512(data).digest()).decode(),
                   "url": f"https://hermes-assets.nousresearch.com/releases/tag/rc.1-v1.2.3/HermesBundled-1.2.3-linux-{arch}.AppImage"}
        cached = packages / package_name(release)
        cached.write_bytes(data)
        privilege.write_record(packages / "current.json", release)

        def run(plan, during=None, stdout=""):
            code = privilege.code_for(plan)
            record = self.state / f"privilege-{code}.json"
            privilege.write_record(record, {"status": "pending", "plan": plan})
            commands = []

            def invoke(argv, **_):
                if argv[:3] != [SUDO, "-n", "--"]:
                    return result()
                commands.append(argv[3:])
                if during:
                    during()
                return result(0, stdout)

            with (patch.object(privilege, "invoke", side_effect=invoke), patch.object(privilege, "verify_policy"),
                  patch("sys.stdin") as stdin, patch("sys.stdout") as output, patch("builtins.open", mock_open()),
                  patch("builtins.input"), patch.object(privilege, "private_directory")):
                stdin.isatty.return_value = output.isatty.return_value = True
                privilege.run(self.state, code)
            return json.loads(record.read_text()), commands

        opened = desktop_lock(self.state, "local")
        saved, _ = run(self.plan("remove-managed", mode="keep"), during=opened.__enter__)
        opened.__exit__(None, None, None)
        self.assertEqual((saved["status"], saved["failure"]), ("failed", "client-retirement"))
        self.assertEqual(cached.read_bytes(), data)
        self.assertTrue((packages / "current.json").exists())
        self.assertEqual(len(list(entries.glob("hcm-hermes-*.desktop"))), 2)

        saved, _ = run(self.plan("inspect-recovery", None), stdout='{"state": "legacy-removed", "mode": "keep", "remaining": []}')
        self.assertTrue(saved["recovery"]["clientPending"])

        retry = self.plan("resume-removal", mode="keep")
        receipt = packages / "current.json"
        saved, _ = run(retry, during=lambda: receipt.write_bytes(b"{"))
        self.assertEqual((saved["status"], saved["failure"]), ("failed", "client-retirement"))
        self.assertEqual(receipt.read_bytes(), b"{")
        retry = self.plan("resume-removal", mode="keep")
        self.assertTrue(any("Preserve the unverified Desktop receipt" in warning for warning in retry["warnings"]))
        saved, commands = run(retry)
        self.assertEqual(saved["status"], "verified", saved)
        self.assertEqual(commands, retry["actions"])
        self.assertFalse(receipt.exists())
        self.assertEqual([item.read_bytes() for item in packages.glob("unverified-receipt-*.json")], [b"{"])
        self.assertFalse(list(entries.glob("hcm-hermes-*.desktop")))
        self.assertEqual(cached.read_bytes(), data)
        self.assertEqual(privilege.retained_status(self.state), "retained")

    def test_pending_update_hint_survives_until_recovery_verifies(self):
        from hcm.privilege import recovery_hints
        marker = self.state / "managed-update.json"
        recovery_hints(self.state, updating=True)
        recovery_hints(self.state)
        self.assertTrue(marker.exists())
        recovery_hints(self.state, updating=False)
        self.assertFalse(marker.exists())
