import errno
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import pty
import runpy
import select
import shutil
import socket
import ssl
import subprocess
import sys
import tarfile
import tempfile
import termios
import threading
import time
import unittest
from contextlib import nullcontext, redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

from hcm import managed_tools_cli, server
from hcm.desktop_client import DesktopBusy, desktop_lock, locked_packages, menu_entry, register_managed_entries
from hcm.desktop_session import session_tls


ROOT = Path(__file__).resolve().parents[1]


def run_removal_prompt(state, pending_recovery):
    # Give the ordinary subprocess its own controlling terminal for Ctrl-C.
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    reference = "a" * 64
    review = FileNotFoundError if pending_recovery else lambda _: ({"reference": reference, "running": []}, None)
    inspection = {"status": "verified", "recovery": {"state": "removing", "mode": "keep", "reference": reference}}

    def dispatch(_state, _tools, _bootstrap, plan, **_options):
        (state / plan).write_text(json.dumps(inspection) if plan == "inspect-recovery" else "removed")
        return inspection if plan == "inspect-recovery" else {"status": "verified"}

    with (patch.object(managed_tools_cli, "service_review", side_effect=review),
          patch.object(managed_tools_cli.privilege, "managed_plan", side_effect=lambda _s, _n, op, *_a, **_kw: op),
          patch.object(managed_tools_cli, "execute", side_effect=dispatch)):
        return managed_tools_cli.remove(state, state / "tools", state / "verifier")


class ManagedToolsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.owner = os.getuid()
        self.source = self.root / "source"
        self.home = self.root / "home"
        self.home.mkdir(mode=0o700)
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        self.bootstrap = runpy.run_path(str(ROOT / "packaging/hcm-managed-tools"))
        self.publish = self.bootstrap["publish"]
        files = dict.fromkeys(("hcm/desktop_client.py", "hcm/managed_service.py", "hcm/privilege.py",
                               "hcm/managed_tools_cli.py", "hcm/icons/hermes-cloud-blue-256.png",
                               "hcm/icons/hermes-local-red-256.png"), b"fixture")
        files["VERSION"] = b"1.2.3\n"
        for name, data in files.items():
            member = self.source / name
            member.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            member.write_bytes(data)
        self.evidence = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
        self.enterContext(patch.dict(self.publish.__globals__, {"official_manifest": lambda _: self.evidence}))

    def run_command(self, operation, arguments, **kwargs):
        started = time.monotonic()
        try:
            return subprocess.run(arguments, stdin=subprocess.DEVNULL, capture_output=True,
                                  text=True, timeout=10, **kwargs)
        except subprocess.TimeoutExpired:
            self.fail(f"{operation} timed out after {time.monotonic() - started:.1f}s (limit 10s)")

    def staged_backend(self):
        stage = self.root / "stage"
        runpy.run_path(str(ROOT / "tools/build-deb.py"))["stage_backend"](stage)
        return stage / "backend"

    def retained_tools(self):
        backend = self.staged_backend()
        guard = self.home / ".local/state/hcm-package"
        guard.mkdir(mode=0o700, parents=True)
        wrapper = guard / "hcm-managed-tools"
        shutil.copyfile(backend / "packaging/hcm-managed-tools", wrapper)
        location = self.home / ".local/share/hermes-managed-tools"
        location.mkdir(mode=0o700, parents=True)
        pointer = location / "current"
        pointer.write_text("1.2.3\n")
        active = location / "releases/1.2.3"
        active.parent.mkdir(mode=0o700)
        shutil.copytree(self.source, active)
        # Safe controls for the actual independent entry points.
        for name, contents in {
            "desktop_client.py": "def entry(*, role_lock_held): print('Role entry')\n",
            "managed_tools_cli.py": "def remove(*args, **kwargs): print('Removal entry')\n",
            "privilege.py": "print('Runner entry')\ndef run(state, code, *, verify_source):\n"
                            "    verify_source()\n    return 0\n",
        }.items():
            (active / "hcm" / name).write_text(contents)
        manifest = dict(runpy.run_path(str(wrapper))["CANDIDATE"], version="1.2.3",
                        service=self.evidence["hcm/managed_service.py"],
                        files={file.relative_to(active).as_posix(): hashlib.sha256(file.read_bytes()).hexdigest()
                               for file in active.rglob("*") if file.is_file()})
        proof = guard / "managed-tools-v1.2.3.json"
        proof.write_text(json.dumps(manifest))
        return backend, wrapper, active, pointer, proof, manifest

    def test_malformed_retained_inventory_refuses_commands_adoption_and_launch(self):
        backend, wrapper, active, pointer, proof, manifest = self.retained_tools()
        before = pointer.stat()
        # Replace only the account location. Execute the staged command as shipped.
        command = ("import pwd, runpy, sys, types; account = sys.argv[1]; del sys.argv[:2]; "
                   "pwd.getpwuid = lambda _: types.SimpleNamespace(pw_dir=account); "
                   "runpy.run_path(sys.argv[0], run_name='__main__')")
        state = self.state / "hermes-config-manager"
        state.mkdir(mode=0o700)
        shapes = (("null", dict(manifest, files=None)), ("array", dict(manifest, files=[])),
                  ("missing", {key: value for key, value in manifest.items() if key != "files"}),
                  ("service mismatch", dict(manifest, service="f" * 64)), ("valid", manifest))
        context, pin = session_tls()
        with (patch.object(server, "__file__", str(backend / "hcm/server.py")),
              patch.object(server.inventory, "managed_installation", return_value="Installed"),
              patch("hcm.desktop_client.display_problem", return_value=None),
              server.LocalServer(self.home, state, "WSL2 fixture", desktop=self.root / "desktop",
                                 desktop_tls=context) as app):
            app.adoption_pending = False
            listener = threading.Thread(target=app.serve_forever)
            listener.start()
            try:
                for label, inventory in shapes:
                    with self.subTest(inventory=label):
                        valid = label == "valid"
                        proof.write_text(json.dumps(inventory))
                        for args, output in ((("role", "cloud"), "Role entry\n"), (("role", "local"), "Role entry\n"),
                                             (("remove",), "Removal entry\n")):
                            result = self.run_command("Retained tools command",
                                [sys.executable, "-I", "-c", command, str(self.home), str(wrapper), *args],
                                env={"XDG_STATE_HOME": str(state.parent), "PATH": "/usr/bin:/bin"})
                            self.assertFalse(str(self.root) in result.stderr or "Traceback" in result.stderr)
                            self.assertEqual((result.returncode, result.stdout, result.stderr),
                                             (0, output, "") if valid else (1, "", self.bootstrap["REPAIR"] + "\n"))
                        app.initial_adoption()
                        self.assertEqual(app.tools_status, "ready" if valid else "unavailable")
                        for tools_status in ("unavailable", "ready"):
                            for role in ("cloud", "local"):
                                app.tools_status = tools_status
                                with patch.object(server.subprocess, "Popen") as launch:
                                    status, reply = self.request_desktop_launch(app, pin, role)
                                self.assertEqual(status, 202 if valid else 409)
                                if valid:
                                    launch.assert_called_once()
                                    self.assertEqual(reply, {"status": "launching"})
                                else:
                                    launch.assert_not_called()
                                    self.assertIn("review managed tools repair", reply["error"])
                                    self.assertEqual(app.tools_status, "unavailable")
                                app.desktop_processes.clear()
                        self.assertTrue(os.path.samestat(before, pointer.stat()))
                        self.assertEqual(list(active.parent.iterdir()), [active])
                        self.assertFalse(list(state.glob("*.json")))
                        self.assertFalse((self.home / ".local/bin").exists())
            finally:
                app.shutdown()
                listener.join()

    def request_desktop_launch(self, app, pin, role):
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        tls.check_hostname = False
        tls.verify_mode = ssl.CERT_NONE
        body = json.dumps({"environment": role})
        request = (f"POST /api/managed/desktop HTTP/1.0\r\nHost: {app.authority}\r\n"
                   f"Origin: hcm://desktop\r\nX-HCM-Token: {app.token}\r\n"
                   f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n{body}")
        started = time.monotonic()
        try:
            with socket.create_connection(app.server_address, timeout=5) as connection, tls.wrap_socket(connection) as peer:
                self.assertEqual(hashlib.sha256(peer.getpeercert(binary_form=True)).hexdigest(), pin)
                peer.sendall(request.encode("ascii"))
                with peer.makefile("rb") as response:
                    status = int(response.readline().split()[1])
                    while response.readline() not in (b"\r\n", b""):
                        pass
                    return status, json.load(response)
        except TimeoutError:
            self.fail(f"Desktop launch timed out after {time.monotonic() - started:.1f}s (limit 5s per socket operation)")

    def removal_prompt(self, state, pending_recovery, inputs):
        receipt = state / "inspect-recovery"
        script = ("from pathlib import Path; from sys import argv; "
                  "from test_managed_tools import run_removal_prompt; "
                  "raise SystemExit(run_removal_prompt(Path(argv[1]), argv[2] == '1'))")
        terminal, child_terminal = pty.openpty()
        prompt = b"Continue with this reviewed action? [y/N] "
        output = bytearray()
        submitted = 0
        earlier = None
        started = time.monotonic()
        try:
            try:
                child = subprocess.Popen([sys.executable, "-c", script, str(state), str(int(pending_recovery))],
                    stdin=child_terminal, stdout=child_terminal, stderr=child_terminal, start_new_session=True,
                    env={**os.environ, "PYTHONPATH": os.pathsep.join((str(ROOT / "tests"), str(ROOT)))})
            finally:
                os.close(child_terminal)
            with child:
                try:
                    while True:
                        remaining = started + 10 - time.monotonic()
                        if remaining <= 0 or not select.select([terminal], [], [], remaining)[0]:
                            self.fail(f"Removal prompt timed out after {time.monotonic() - started:.1f}s (limit 10s)")
                        try:
                            chunk = os.read(terminal, 4096)
                        except OSError as error:
                            if error.errno != errno.EIO:
                                raise
                            break
                        if not chunk:
                            break
                        output.extend(chunk)
                        if output.endswith(prompt):
                            self.assertLess(submitted, len(inputs))
                            if submitted == 1:
                                earlier = receipt.read_bytes()
                            os.write(terminal, inputs[submitted])
                            submitted += 1
                    status = child.wait(timeout=max(0, started + 10 - time.monotonic()))
                except subprocess.TimeoutExpired:
                    child.kill()
                    self.fail(f"Removal command timed out after {time.monotonic() - started:.1f}s (limit 10s)")
                except BaseException:
                    child.kill()
                    raise
        finally:
            os.close(terminal)
        self.assertEqual(submitted, len(inputs))
        self.assertEqual(status, 0)
        self.assertFalse(str(self.root).encode() in output or b"Traceback" in output)
        if earlier is not None:
            self.assertEqual(receipt.read_bytes(), earlier)
        return output

    def test_independent_removal_prompt_handles_eof_and_ctrl_c_as_cancellation(self):
        for phase, prefix, operation in (("inspect", [], None), ("remove", [], "remove-managed"),
                                         ("resume", [b"y\n"], "resume-removal")):
            for label, answer in (("no", b"n\n"), ("EOF", b"\x04"), ("Ctrl-C", b"\x03"), ("yes", b"y\n")):
                # The affirmative inspection control continues to the resume prompt.
                if phase == "inspect" and label == "yes":
                    continue
                with self.subTest(phase=phase, answer=label):
                    state = self.state / f"{phase}-{label}"
                    state.mkdir(mode=0o700)
                    output = self.removal_prompt(state, phase != "remove", [*prefix, answer])
                    expected = {"inspect-recovery"} if prefix else set()
                    if label == "yes":
                        expected.add(operation)
                    self.assertEqual(output.count(b"Cancelled."), int(label != "yes"))
                    self.assertEqual({path.name for path in state.iterdir() if not path.name.endswith(".lock")}, expected)

    def test_terminal_runner_refuses_before_import_and_preserves_pending_review(self):
        _, wrapper, active, _, proof, manifest = self.retained_tools()
        module = active / "hcm/privilege.py"
        original = module.read_bytes()
        plan = {"operation": "inspect-recovery"}
        code = managed_tools_cli.privilege.code_for(plan)
        pending = self.state / f"privilege-{code}.json"
        record = {"status": "pending", "plan": plan}
        managed_tools_cli.privilege.write_record(pending, record)
        previous = pending.read_bytes()

        def run(entry, runner=managed_tools_cli.RUNNER, legacy="0", *args):
            return self.run_command("Independent terminal runner",
                [sys.executable, "-I", "-c", runner, str(entry), str(active), str(self.state), code, legacy, *args])

        def refuse(result):
            self.assertFalse(str(self.root) in result.stderr or "Traceback" in result.stderr)
            self.assertEqual((result.returncode, result.stdout), (1, ""))
            self.assertTrue(result.stderr.startswith(self.bootstrap["REPAIR"]))
            self.assertEqual(list(self.state.iterdir()), [pending])
            self.assertEqual(pending.read_bytes(), previous)

        allowed = run(wrapper)
        self.assertEqual((allowed.returncode, allowed.stdout, allowed.stderr), (0, "Runner entry\n", ""))
        refuse(run(wrapper.with_name("missing-verifier")))
        for files in ([], None, {}):
            with self.subTest(files=files):
                proof.write_text(json.dumps(dict(manifest, files=files)))
                refuse(run(wrapper))
        proof.write_text(json.dumps(manifest))
        # Select the real WSL guard check with a disposable account location.
        legacy = ("import os, pwd, sys, types\n"
                  "account = sys.argv.pop()\n"
                  "pwd.getpwuid = lambda _: types.SimpleNamespace(pw_dir=account)\n"
                  "os.uname = lambda: types.SimpleNamespace(release='fixture-WSL2')\n"
                  + managed_tools_cli.RUNNER)
        guarded = run(wrapper, legacy, "1", str(self.home))
        refuse(guarded)
        self.assertIn("existing HCM package guard", guarded.stderr)
        module.unlink()
        refuse(run(wrapper))
        module.write_bytes(original + b"print('Rejected module loaded')\n")

        def terminal(arguments, *, check, start_new_session):
            self.assertTrue(start_new_session)
            self.assertFalse(check)
            refuse(self.run_command("Launched terminal runner", [sys.executable, *arguments[5:]]))

        with (patch.dict(os.environ, DISPLAY=":fixture"), patch.object(managed_tools_cli, "sudo_terminal"),
              patch.object(managed_tools_cli, "subprocess", SimpleNamespace(run=terminal)),
              self.assertRaisesRegex(ValueError, "Run the command again to review recovery")):
            managed_tools_cli.execute(self.state, active, wrapper, plan, legacy_extraction=False)
        self.assertEqual(json.loads(pending.read_bytes()), record)

    def test_standalone_preflight_leaves_no_pending_record(self):
        for display in ("", ":99"):
            with patch.dict(os.environ, DISPLAY=display), patch.object(
                    managed_tools_cli, "sudo_terminal", side_effect=ValueError("missing terminal")):
                with self.assertRaises(ValueError):
                    managed_tools_cli.execute(self.state, self.source, self.root, {}, legacy_extraction=False)
                self.assertFalse(list(self.state.iterdir()))

    def test_offline_staging_and_tamper(self):
        stage = runpy.run_path(str(ROOT / "tools/build-deb.py"))["stage_backend"]
        root = self.root / "stage"
        stage(root)
        backend = root / "backend"
        tool = runpy.run_path(str(backend / "packaging/hcm-managed-tools"))
        source = backend / "managed-tools"
        version, files = tool["verified_tree"](source, self.owner)
        raw = (backend / "packaging/managed-tools-sha256.json").read_bytes()
        manifest = json.loads(raw)
        self.assertEqual(manifest, tool["CANDIDATE"])
        verify = tool["authenticate"]
        self.assertEqual(verify(raw, version, manifest["revision"])["files"], files)
        for release, revision in (("9.8.7", None), (version, "0"*40)):
            with self.assertRaises(ValueError):
                verify(raw, release, revision)
        for field, value in (("project", "another/project"), ("service", "f"*64), ("revision", "unknown")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                verify(json.dumps(dict(manifest, **{field: value})).encode(), version)
        with self.assertRaises(ValueError):
            verify(b"[]", version)
        target = source / "hcm/privilege.py"
        original = target.read_bytes()

        def changed():
            target.write_bytes(b"changed")
            # Rewriting the inventory file beside the verifier authorises nothing.
            manifest["files"]["hcm/privilege.py"] = hashlib.sha256(b"changed").hexdigest()
            (backend / "packaging/managed-tools-sha256.json").write_text(json.dumps(manifest))

        for name, damage in (("changed", changed), ("missing", target.unlink),
                             ("extra", (source / "hcm/extra.py").touch), ("writable", lambda: target.chmod(0o666))):
            with self.subTest(name=name):
                damage()
                with self.assertRaises((OSError, ValueError)):
                    tool["verified_tree"](source, self.owner)
                target.write_bytes(original)
                target.chmod(0o644)
                (source / "hcm/extra.py").unlink(missing_ok=True)
                tool["verified_tree"](source, self.owner)
        with self.assertRaises(ValueError):
            tool["verified_tree"](source, self.owner + 1)
        # The unbuilt source verifier has no inventory and trusts nothing.
        with self.assertRaises(ValueError):
            runpy.run_path(str(ROOT / "packaging/hcm-managed-tools"))["official_manifest"](version)

    def test_command_refusals_give_advice_without_a_traceback_or_private_path(self):
        runpy.run_path(str(ROOT / "tools/build-deb.py"))["stage_backend"](self.root / "stage")
        backend = self.root / "stage/backend"
        state = self.root / "xdg/hermes-config-manager"
        state.mkdir(mode=0o700, parents=True)
        # Run the whole command. Only the account's home directory is replaced.
        command = ("import pwd, runpy, sys, types; home = sys.argv[1]; del sys.argv[:2]; "
                   "pwd.getpwuid = lambda _: types.SimpleNamespace(pw_dir=home); "
                   "runpy.run_path(sys.argv[0], run_name='__main__')")

        def refuse(*arguments):
            result = subprocess.run(
                [sys.executable, "-I", "-c", command, str(self.home),
                 str(backend / "packaging/hcm-managed-tools"), *arguments],
                env={"XDG_STATE_HOME": str(state.parent), "PATH": "/usr/bin:/bin"}, stdin=subprocess.DEVNULL,
                capture_output=True, text=True)
            self.assertEqual((result.returncode, result.stdout), (1, ""))
            self.assertNotIn(str(self.root), result.stderr)
            return result.stderr

        session = self.bootstrap["session_lock"]
        with session(state, self.owner):
            self.assertEqual(refuse("remove"), "Use Quit in HCM and wait for other managed maintenance before using this command.\n")
        for role in ("local", "cloud"):
            with session(state, self.owner, f"desktop-{role}.lock"):
                self.assertEqual(refuse("role", role), "The selected Desktop is open or starting. Use its existing window.\n")
            self.assertEqual(refuse("role", role), self.bootstrap["REPAIR"] + "\n")
        (backend / "managed-tools/hcm/privilege.py").write_bytes(b"changed")
        self.assertEqual(refuse("remove"), self.bootstrap["REPAIR"] + "\n")
        self.assertFalse(list(state.glob("*.json")))

    def test_earlier_version_verifies_from_the_inventory_kept_beside_the_verifier(self):
        stage = runpy.run_path(str(ROOT / "tools/build-deb.py"))["stage_backend"]
        stage(self.root / "stage")
        guard = self.root / "guard"
        guard.mkdir(mode=0o700)
        entry = guard / "hcm-managed-tools"
        entry.write_bytes((self.root / "stage/backend/packaging/hcm-managed-tools").read_bytes())
        tool = runpy.run_path(str(entry))
        proof = guard / "managed-tools-v1.2.3.json"
        with self.assertRaises(FileNotFoundError):
            tool["verified_tree"](self.source, self.owner)
        kept = dict(tool["CANDIDATE"], version="1.2.3", files=self.evidence,
                    service=self.evidence["hcm/managed_service.py"])
        proof.write_text(json.dumps(kept))
        proof.chmod(0o600)
        self.assertEqual(tool["verified_tree"](self.source, self.owner)[0], "1.2.3")
        proof.write_text(json.dumps(dict(kept, version="1.2.4")))
        with self.assertRaises(ValueError):
            tool["verified_tree"](self.source, self.owner)

    def test_candidate_comparison_rejects_a_changed_payload(self):
        compare = runpy.run_path(str(ROOT / "tests/candidate-inventory.py"))["compare"]
        expected = {"managed-tools/hcm/privilege.py": b"reviewed", "packaging/hcm-managed-tools": b"verifier"}
        for name, files in (("same", expected), ("changed", dict(expected, **{"packaging/hcm-managed-tools": b"verifies"})),
                            ("extra", dict(expected, **{"managed-tools/extra": b""})),
                            ("missing", {"packaging/hcm-managed-tools": b"verifier"})):
            with self.subTest(name=name), io.BytesIO() as raw:
                with tarfile.open(fileobj=raw, mode="w") as archive:
                    for path, data in files.items():
                        member = tarfile.TarInfo(path)
                        member.size = len(data)
                        archive.addfile(member, io.BytesIO(data))
                raw.seek(0)
                with tarfile.open(fileobj=raw) as archive:
                    if name == "same":
                        compare(archive, expected)
                    else:
                        with self.assertRaises(ValueError):
                            compare(archive, expected)

    def test_private_adoption_and_folder_guidance(self):
        backend = self.staged_backend()
        version = (backend / "VERSION").read_text().strip()
        app = SimpleNamespace(desktop_tls=True, app_version=version, platform="Native Ubuntu",
                              lock=nullcontext(), native_stopping=False, vendor_job=None, popup=None)
        with (patch.object(server, "__file__", str(backend / "hcm/server.py")),
              patch.dict(os.environ, XDG_DATA_HOME=""),
              patch.object(server.inventory, "managed_installation", return_value="Installed"),
              patch.object(managed_tools_cli, "verify_installed_service")):
            for mask, folder in ((0o002, ""), (0o022, ""), (0o077, ""), (0o002, "bin"),
                                 (0o002, "share"), (0o002, "share/applications")):
                home = self.root / f"account-{mask}-{folder.replace('/', '-')}"
                home.mkdir(mode=0o700)
                app.workspace = SimpleNamespace(home=home, state=self.state)
                entries = home / ".local/share/applications"
                command = home / ".local/bin/hermes-managed-remove"
                if folder:
                    unsafe = home / ".local" / folder
                    unsafe.mkdir(parents=True)
                    unsafe.chmod(0o775)
                    server.LocalServer.initial_adoption(app)
                    self.assertIn("chmod go-w ~/.local/" + folder, app.tools_status)
                    self.assertNotIn(str(home), app.tools_status)
                    self.assertEqual(unsafe.stat().st_mode & 0o777, 0o775)
                    self.assertFalse(list(entries.glob("*.desktop")))
                    unsafe.chmod(0o755)
                previous = os.umask(mask)
                try:
                    for repair in (False, False, True):
                        server.adopt_managed_tools(app, repair=repair)
                        self.assertEqual(app.tools_status, "ready")
                        self.assertTrue(os.access(command, os.X_OK))
                        self.assertEqual(len(list(entries.glob("*.desktop"))), 2)
                        release = home / ".local/share/hermes-managed-tools/releases" / version
                        for member in release.rglob("*"):
                            self.assertEqual(member.stat().st_mode & 0o077, 0)
                finally:
                    os.umask(previous)

    def test_interrupt_before_dispatch_and_between_steps(self):
        review = ({"reference": "a" * 64, "running": []}, None)
        for phase in ("status", "recheck", "between"):
            calls = {"status": [KeyboardInterrupt], "recheck": [review, KeyboardInterrupt],
                     "between": [FileNotFoundError]}[phase]
            plans = ["inspect", KeyboardInterrupt] if phase == "between" else ["remove"]
            inspection = {"status": "verified", "recovery": {"state": "removing", "mode": "keep"}}
            with (patch.object(managed_tools_cli, "service_review", side_effect=calls),
                  patch.object(managed_tools_cli, "confirmed", return_value=True),
                  patch.object(managed_tools_cli.privilege, "managed_plan", side_effect=plans),
                  patch.object(managed_tools_cli, "execute", return_value=inspection) as dispatch,
                  redirect_stdout(io.StringIO()) as output):
                self.assertEqual(managed_tools_cli.remove(self.state, self.source, self.root), 0)
                self.assertEqual(output.getvalue(), "Cancelled.\n")
                self.assertEqual(dispatch.call_count, int(phase == "between"))

    def test_parent_interrupt_waits_for_one_terminal_and_keeps_evidence(self):
        terminal = self.root / "terminal"
        terminal.write_text("""#!/usr/bin/python3
import json, os, signal, sys, time
from pathlib import Path
state, code = Path(sys.argv[-3]), sys.argv[-2]
record = state / f"privilege-{code}.json"
(state / "started").touch(exist_ok=False)
os.kill(os.getppid(), signal.SIGINT)
time.sleep(0.1)
(state / f"claim-{code}").touch()
os.kill(os.getppid(), signal.SIGINT)
if json.loads(record.read_text())["plan"]["complete"]:
    record.write_text(json.dumps({"status": "verified"}))
""")
        terminal.chmod(0o700)
        script = """import sys, os
from pathlib import Path
from hcm import managed_tools_cli as cli
cli.sudo_terminal = lambda **kwargs: sys.argv[1]
os.environ['DISPLAY'] = ':fixture'
try:
    result = cli.execute(Path(sys.argv[2]), '', '', {'complete': sys.argv[3] == 'yes'}, legacy_extraction=False)
except ValueError as error:
    print(error)
    sys.exit(1)
print(result['status'])
"""
        for complete in ("yes", "no"):
            state = self.state / complete
            state.mkdir(mode=0o700)
            result = self.run_command("Interrupt during removal", [sys.executable, "-c", script,
                                                                    str(terminal), str(state), complete])
            self.assertEqual(result.returncode, int(complete == "no"))
            self.assertIn("verified" if complete == "yes" else "review recovery", result.stdout)
            self.assertEqual(result.stderr.count("Waiting for xterm"), 2)
            self.assertNotIn("Traceback", result.stderr)
            self.assertNotIn(str(state), result.stderr)
            self.assertEqual(len(list(state.glob("claim-*"))), 1)
            if complete == "no":
                record, = state.glob("privilege-*")
                self.assertEqual(json.loads(record.read_text()), {"status": "pending", "plan": {"complete": False}})

    def test_open_role_keeps_intact_tools_ready(self):
        stage = runpy.run_path(str(ROOT / "tools/build-deb.py"))["stage_backend"]
        stage(self.root / "stage")
        backend = self.root / "stage/backend"
        version = (backend / "VERSION").read_text().strip()
        app = SimpleNamespace(workspace=SimpleNamespace(home=self.home, state=self.state), desktop_tls=object(),
                              app_version=version, platform="Native Ubuntu", tools_status=None,
                              lock=nullcontext(), native_stopping=False, vendor_job=None, popup=None)
        start = lambda: (server.LocalServer.initial_adoption(app), app.tools_status)[1]
        entries = self.home / ".local/share/applications"
        with patch.object(server, "__file__", str(backend / "hcm/server.py")), patch.dict(
                os.environ, {"XDG_DATA_HOME": ""}), patch("hcm.server.inventory.managed_installation", return_value="Installed"):
            for role in ("local", "cloud"):
                with desktop_lock(self.state, role):
                    self.assertEqual(start(), "unavailable")
            # A first start that stops after publication has no launch entries yet.
            with patch("hcm.desktop_client.register_managed_entries", side_effect=OSError("interrupted")):
                self.assertEqual(start(), "unavailable")
            for role in ("local", "cloud"):
                with desktop_lock(self.state, role):
                    self.assertEqual(start(), "ready")
                    for reviewed in ("repair", "maintenance"):
                        with patch("hcm.managed_tools_cli.verify_installed_service"), self.assertRaises(DesktopBusy):
                            server.adopt_managed_tools(app, **{reviewed: True})
            self.assertFalse(entries.exists())
            self.assertEqual(start(), "ready")
            self.assertEqual(len(list(entries.iterdir())), 2)
            active = self.home / ".local/share/hermes-managed-tools/releases" / version
            (active / "hcm/privilege.py").write_bytes(b"damaged")
            with desktop_lock(self.state, "cloud"):
                self.assertEqual(start(), "unavailable")

    def test_reviewed_repair_keeps_damaged_release_until_replacement_verifies(self):
        publish = lambda **kw: self.publish(self.source, self.home, self.owner,
                                            lambda: locked_packages(self.state), self.activate, **kw)
        tools = publish()
        module = tools / "hcm/privilege.py"
        module.write_bytes(b"damaged")
        with self.assertRaises(ValueError):
            publish()
        self.assertEqual(module.read_bytes(), b"damaged")
        other = tools / "owner-notes"
        other.write_bytes(b"keep")
        pointer = tools.parent.parent / "current"
        before = pointer.stat()
        with patch("shutil.copyfileobj", side_effect=OSError("staging interrupted")), self.assertRaises(OSError):
            publish(repair=True)
        self.assertTrue(os.path.samestat(before, pointer.stat()))
        self.assertEqual(module.read_bytes(), b"damaged")
        self.assertEqual(other.read_bytes(), b"keep")
        publish(repair=True)
        self.assertEqual(module.read_bytes(), b"fixture")
        preserved, = tools.parent.glob(".preserved-*")
        self.assertEqual((preserved / "owner-notes").read_bytes(), b"keep")
        self.assertEqual((preserved / "hcm/privilege.py").read_bytes(), b"damaged")

    def activate(self, tools):
        self.assertEqual(self.bootstrap["active_tree"](self.home, self.owner), tools)
        for role in ("cloud", "local"):
            entry = menu_entry(Path("/var/lib/hcm-package/hcm-desktop-role"), role, tools=tools)
            self.assertIn(f'Exec="/var/lib/hcm-package/hcm-desktop-role" {role}', entry)
            self.assertIn(str(tools / "hcm/icons"), entry)

    def test_publication_requires_both_roles_and_survives_source_removal(self):
        for role in ("local", "cloud"):
            with self.subTest(role=role), desktop_lock(self.state, role), self.assertRaises(PermissionError):
                self.publish(self.source, self.home, self.owner, lambda: locked_packages(self.state), self.activate)
            self.assertFalse((self.home / ".local").exists())
        tools = self.publish(self.source, self.home, self.owner, lambda: locked_packages(self.state), self.activate)
        self.source.rename(self.root / "removed-source")
        self.assertEqual(self.bootstrap["verified_tree"](tools, self.owner)[0], "1.2.3")
        self.activate(tools)

    def test_user_writable_manifest_or_changed_modules_do_not_authorize_use(self):
        tools = self.publish(self.source, self.home, self.owner, nullcontext, self.activate)
        (tools / "hcm/managed_service.py").write_bytes(b"changed")
        (tools / "checksums.json").write_text(json.dumps(self.evidence))
        with self.assertRaises(ValueError):
            self.bootstrap["verified_tree"](tools, self.owner)
        (tools / "checksums.json").unlink()
        with self.assertRaises(ValueError):
            self.bootstrap["verified_tree"](tools, self.owner)

    def test_managed_entries_preserve_an_unrelated_target_with_a_copied_marker(self):
        tools = self.publish(self.source, self.home, self.owner, nullcontext, self.activate)
        directory = self.home / ".local/share/applications"
        directory.mkdir()
        foreign = directory / "hcm-hermes-cloud.desktop"
        original = menu_entry(self.home / "unrelated-desktop", "cloud")
        foreign.write_text(original)
        legacy = directory / "hcm-hermes-local.desktop"
        legacy.write_text(menu_entry(self.home / ".local/share/hermes-config-manager/hermes-config-manager", "local"))
        with patch.dict(os.environ, {"XDG_DATA_HOME": ""}):
            register_managed_entries(self.home, tools)
        self.assertEqual(foreign.read_text(), original)
        self.assertIn('hcm-desktop-role" local', legacy.read_text())

    def test_legacy_extraction_refuses_to_bypass_a_present_or_redirected_guard(self):
        check = self.bootstrap["verify_no_package_guard"]
        guard = self.home / ".local/state/hcm-package"
        with patch("os.uname") as machine:
            machine.return_value.release = "fixture-standard-WSL2"
            # A legacy account may store HCM state in a custom XDG directory.
            check(self.home, self.owner)
            guard.parent.mkdir(parents=True, mode=0o700)
            check(self.home, self.owner)
            guard.mkdir(mode=0o700)
            with self.assertRaises(ValueError):
                check(self.home, self.owner)
            guard.rmdir()
            guard.symlink_to(self.home / "missing-guard")
            with self.assertRaises(ValueError):
                check(self.home, self.owner)


    def test_standalone_removal_rechecks_review_and_only_requests_keep(self):
        reference = "f" * 64
        reviewed = {"reference": reference, "running": []}
        bootstrap = self.root / "bootstrap"
        for changed in (False, True):
            visible = io.StringIO()
            later = {**reviewed, "reference": "e" * 64} if changed else reviewed
            with (self.subTest(changed=changed), redirect_stdout(visible),
                  patch.object(managed_tools_cli, "service_review", side_effect=[(reviewed, None), (later, None)]),
                  patch.object(managed_tools_cli, "confirmed", return_value=True),
                  patch.object(managed_tools_cli.privilege, "managed_plan", return_value={"mode": "keep"}) as plan,
                  patch.object(managed_tools_cli, "execute", return_value={"status": "verified"}) as execute):
                self.assertEqual(managed_tools_cli.remove(self.state, self.source, bootstrap), int(changed))
                self.assertEqual(plan.call_args.args[2:], ("remove-managed", reference))
                self.assertEqual(plan.call_args.kwargs, {"mode": "keep"})
                if changed:
                    execute.assert_not_called()
                    self.assertIn("changed", visible.getvalue())
                else:
                    execute.assert_called_once_with(self.state, self.source, bootstrap, {"mode": "keep"},
                                                    legacy_extraction=False)

    def test_standalone_recovery_reviews_again_or_reports_completed_keep_removal(self):
        reference = "c" * 64
        bootstrap = self.root / "bootstrap"
        for completed in (False, True):
            visible = io.StringIO()
            recovery = {"state": "removed" if completed else "removing", "mode": "keep", "reference": reference}
            with (self.subTest(completed=completed), redirect_stdout(visible),
                  patch.object(managed_tools_cli, "service_review", side_effect=FileNotFoundError),
                  patch.object(managed_tools_cli, "confirmed", return_value=True) as confirm,
                  patch.object(managed_tools_cli, "desktop_removal_target", return_value=None),
                  patch.object(managed_tools_cli.privilege, "managed_plan", side_effect=lambda *a, **k: a[2:]) as plan,
                  patch.object(managed_tools_cli, "execute", side_effect=[
                      {"status": "verified", "recovery": recovery}, {"status": "verified"}]) as execute):
                self.assertEqual(managed_tools_cli.remove(self.state, self.source, bootstrap, legacy_extraction=True), 0)
                self.assertEqual(plan.call_args_list[0].args[2:], ("inspect-recovery",))
                self.assertEqual(execute.call_args_list[0].args[3], ("inspect-recovery",))
                self.assertTrue(all(call.kwargs["legacy_extraction"] for call in execute.call_args_list))
                self.assertEqual(confirm.call_count, 1 if completed else 2)
                if completed:
                    self.assertEqual(execute.call_count, 1)
                    self.assertIn("removal is complete", visible.getvalue())
                else:
                    self.assertEqual(execute.call_args.args[3], ("resume-removal", reference))
                    self.assertEqual(plan.call_args.kwargs, {"mode": "keep"})
