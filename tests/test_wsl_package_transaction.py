import base64
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path, PureWindowsPath
import runpy
import selectors
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipIf(os.getuid() == 0, "The WSL package worker runs as the original ordinary owner")
class WslPackageTransactionTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ROOT)))
        self.guard = self.home / ".local/state/hcm-package"
        self.backend = self.home / ".local/share/hermes-container-manager/backend"
        self.os_release = self.home / "fixture-release"
        self.os_release.write_text('ID=ubuntu\nVERSION_ID="24.04"\n')
        guard = (ROOT / "packaging/hcm-package-guard").read_text().split("\ndef main():", 1)[0]
        worker = (ROOT / "packaging/hcm-wsl-transaction.py").read_text()
        body, entry = worker.split('if __name__ == "__main__":', 1)
        script = """
from pathlib import Path as ActualPath
from types import SimpleNamespace
import os
import pwd
import sys
os.uname = lambda: SimpleNamespace(release="fixture-microsoft-standard-WSL2")
pwd.getpwuid = lambda uid: SimpleNamespace(pw_dir=sys.argv[1])
def fixture_path(value, *parts):
    return ActualPath(sys.argv[2] if value == "/etc/os-release" else value, *parts)
scope = {"__name__": "fixture"}
exec(compile(%r, "wsl-package-worker", "exec"), scope)
scope["Path"] = fixture_path
scope["__name__"] = "__main__"
exec(%r, scope)
""" % (guard + "\n" + body, 'if __name__ == "__main__":' + entry)
        program = ('import base64,sys;exec(compile(base64.b64decode('
                   'sys.stdin.buffer.readline(65537).rstrip(b"\\n"),validate=True),"hcm-wsl-worker","exec"))')
        self.argv = [sys.executable, "-I", "-B", "-c", program, str(self.home), str(self.os_release)]
        self.bootstrap = base64.b64encode(script.encode()) + b"\n"
        self.worker_source = script
        self.intended, self.archive = self.package()

    @staticmethod
    def package(build="first", backend=None):
        files = {"packaging/managed-tools-sha256.json": b"fixture", "VERSION": b"1.2.3\n",
                 "hcm/desktop_session.py": f"# {build} native fixture\n".encode()}
        for name in ("hcm-package-guard", "hcm-desktop-role", "hcm-managed-tools"):
            files[f"packaging/{name}"] = b"# guarded fixture\n"
        if backend:
            files = {path.relative_to(backend).as_posix(): path.read_bytes()
                     for path in sorted(backend.rglob("*"), key=PureWindowsPath) if path.is_file()}
        manifest = json.dumps({name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()}).encode()
        files["backend-files.json"] = manifest
        intended = {"version": files["VERSION"].decode().strip(), "manifest": hashlib.sha256(manifest).hexdigest()}
        with io.BytesIO() as buffer:
            with tarfile.open(fileobj=buffer, mode="w") as archive:
                for name, raw in files.items():
                    entry = tarfile.TarInfo(name)
                    entry.size = len(raw)
                    entry.mode = 0o644
                    archive.addfile(entry, io.BytesIO(raw))
            return intended, buffer.getvalue()

    def transaction(self, operation, serial, *, interrupt=False, previous=None, bad_archive=False, busy=False, umask=-1):
        archive = self.archive if operation != "remove" else b""
        if bad_archive:
            # Checksummed archive missing entries after the first valid member.
            archive = archive[:1024] + bytes(1024)
        with subprocess.Popen(self.argv, umask=umask, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
            def frame(value, extra=b""):
                child.stdin.write(json.dumps(value).encode() + b"\n" + extra)
                child.stdin.flush()
                with selectors.DefaultSelector() as selector:
                    selector.register(child.stdout, selectors.EVENT_READ)
                    self.assertTrue(selector.select(5), f"WSL package phase {value.get('phase')!r} timed out (limit 5s).")
                line = child.stdout.readline()
                if not line:
                    self.fail(child.stderr.read().decode("utf-8", errors="replace"))
                return json.loads(line)

            try:
                child.stdin.write(self.bootstrap)
                ready = frame({"operation": operation, "serial": serial,
                               "intended": None if operation == "remove" else self.intended})
                if busy:
                    self.assertEqual(ready, {"status": "refused", "reason": "worker-busy"})
                    return
                self.assertEqual(ready["status"], "ready")
                self.assertEqual(ready["receipt"], previous)
                self.assertEqual(frame({"phase": "arm"})["status"], "armed")
                apply = {"phase": "apply", "size": len(archive), "sha256": hashlib.sha256(archive).hexdigest()}
                if bad_archive:
                    self.assertEqual(frame(apply, archive)["status"], "refused")
                    return
                self.assertEqual(frame(apply, archive)["status"], "applied")
                self.assertEqual(frame({"phase": "finish"})["status"], "finalized")
                self.assertTrue((self.guard / "package-transaction.json").exists())
                if not interrupt:
                    self.assertEqual(frame({"phase": "release"})["status"], "complete")
                    self.assertFalse((self.guard / "package-transaction.json").exists())
            finally:
                child.stdin.close()
                self.assertEqual(child.wait(timeout=5), 1 if interrupt or bad_archive or busy else 0,
                                 child.stderr.read().decode("utf-8", errors="replace"))

    def windows_package(self, build):
        """Stage one installer payload around the shipped controller."""
        stage = self.home / build
        for name in ("controller", "desktop", "host"):
            (stage / name).mkdir(parents=True)
        for name in ("windows-installer.cjs", "windows-install-selection.cjs"):
            shutil.copy(ROOT / "packaging" / name, stage / "controller")
        shutil.copy(ROOT / "desktop/wsl-registration.cjs", stage / "desktop")
        host = {"VERSION": b"1.2.3\n", "app.bin": build.encode()}
        for name, raw in host.items():
            (stage / "host" / name).write_bytes(raw)
        manifest = json.dumps({name: hashlib.sha256(raw).hexdigest() for name, raw in host.items()}).encode()
        (stage / "host/host-files.json").write_bytes(manifest)
        intended, archive = self.package(build)
        (stage / "backend.tar").write_bytes(archive)
        (stage / "wsl-worker.py").write_text(self.worker_source)
        (stage / "uninstall.exe").write_bytes(b"removal entry " + build.encode())
        (stage / "pair.json").write_text(json.dumps({"host": hashlib.sha256(manifest).hexdigest(), "linux": intended,
                                                     "archive": hashlib.sha256(archive).hexdigest()}))
        return stage

    def test_retried_windows_removal_moves_the_program_folder(self):
        """Run the shipped controller and worker. Simulate the Windows host and registry."""
        sid, registration = "S-1-5-21-1", "11111111-1111-4111-8111-111111111111"
        system = self.home / "windows/System32"
        shell = system / "WindowsPowerShell/v1.0/powershell.exe"
        shell.parent.mkdir(parents=True)
        listing = json.dumps({"schema": 1, "sid": sid, "registrations": [{"id": registration, "name": "Ubuntu", "version": 2}]})
        shell.write_text(f"#!{sys.executable}\nimport base64, sys\n"
                         f"if 'Lxss' in base64.b64decode(sys.argv[-1]).decode('utf-16le'): print({listing!r})\n")
        # Lose the worker's answer at one phase, as an interruption would.
        (system / "wsl.exe").write_text(f"#!{sys.executable}\n" + """import json, os, subprocess, sys
child = subprocess.Popen([sys.executable, *sys.argv[5:], %r, %r], stdout=subprocess.PIPE)
for line in child.stdout:
    if json.loads(line)["status"] == os.environ.get("HCM_LOSE"):
        child.kill()
        sys.exit(9)
    sys.stdout.buffer.write(line)
    sys.stdout.flush()
""" % (str(self.home), str(self.os_release)))
        preload = self.home / "preload.cjs"
        preload.write_text("""const Module = require('node:module'), load = Module._load;
Object.defineProperty(process, 'platform', {value: 'win32'});
Module._load = function (name, ...rest) {
    if (name === 'original-fs') return require('node:fs');
    if (name === 'electron') return {app: {whenReady: () => Promise.resolve(), exit: code => process.exit(code)},
        dialog: {showMessageBox: async () => ({response: 0}), showErrorBox: (_, text) => console.error(text)}};
    return load.call(this, name, ...rest);
};""")
        for file in (shell, system / "wsl.exe"):
            file.chmod(0o755)
        packages = {build: self.windows_package(build) for build in ("first", "second")}
        runs = iter(range(100))

        def run(build, operation, expected, lose=""):
            # Every real start extracts a fresh payload.
            stage = shutil.copytree(packages[build], self.home / f"run-{next(runs)}")
            env = dict(os.environ, LOCALAPPDATA=str(local), SystemRoot=str(system.parent), HCM_INSTALLER_WINDOWS_SID=sid,
                       HCM_INSTALLER_PACKAGE_STATE=str(state), HCM_INSTALLER_OPERATION=operation, HCM_LOSE=lose)
            result = subprocess.run(["node", "-r", str(preload), str(stage / "controller/windows-installer.cjs")],
                                    env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, expected, (build, operation, lose, result.stderr))

        for lose, moved in (("armed", False), ("applied", False), ("finalized", True)):
            for retry in ("remove", "repair"):
                with self.subTest(lose=lose, retry=retry):
                    local = self.home / f"local-{lose}-{retry}"
                    state = local / "hermes-container-manager/package-state"
                    state.mkdir(parents=True)
                    programs = local / "Programs/Hermes Container Manager"
                    run("first", "install", 0)
                    run("first", "remove", 1, lose)
                    self.assertEqual(programs.exists(), not moved)
                    self.assertTrue((state / "package-transaction.json").exists())
                    run("first", retry, 0)
                    self.assertFalse(programs.exists() or self.backend.exists())
                    self.assertFalse(list(programs.parent.glob(".hcm-previous-*")))
                    self.assertFalse((state / "package-transaction.json").exists())
                    self.assertFalse((state / "installed-pair.json").exists())
                    run("second", "install", 0)
                    self.assertEqual((programs / "app.bin").read_bytes(), b"second")
                    # An interrupted install still recognises its applied files.
                    run("first", "install", 1, "finalized")
                    run("first", "install", 0)
                    self.assertEqual((programs / "app.bin").read_bytes(), b"first")
                    run("first", "remove", 0)

    def probe(self, command, *phases):
        messages = b"".join(json.dumps(value).encode() + b"\n" for value in (command, *phases))
        result = subprocess.run(self.argv, input=self.bootstrap + messages, capture_output=True, timeout=10)
        return [json.loads(line)["status"] for line in result.stdout.splitlines()]

    def test_windows_order_nested_backend_with_group_write_umask(self):
        stage = self.home / "stage"
        runpy.run_path(str(ROOT / "tools/build-deb.py"))["stage_backend"](stage)
        self.intended, self.archive = self.package(backend=stage / "backend")
        self.transaction("install", "a"*32, umask=0o002)
        self.transaction("repair", "b"*32, previous=self.intended, umask=0o002)
        for member in self.backend.rglob("*"):
            self.assertFalse(member.stat().st_mode & 0o022)

    def test_applied_first_install_requires_verified_pair_before_finalization_and_switch(self):
        serial = "1"*32
        self.transaction("install", serial, interrupt=True)
        inspect = dict(operation="inspect", intended=self.intended, owner=os.getuid())
        self.assertEqual(self.probe(inspect), ["refused"])
        finish = dict(operation="install", serial=serial, intended=self.intended, finalizeOnly=True)
        self.assertEqual(self.probe(dict(finish, serial="2"*32)), ["refused"])
        self.assertEqual(self.probe(finish, {"phase":"release"}), ["deployed", "complete"])
        self.assertEqual(self.probe(inspect), ["verified"])
        self.assertEqual(self.probe(dict(inspect, owner=os.getuid()+1)), ["refused"])
        (self.backend / "VERSION").write_text("changed")
        self.assertEqual(self.probe(inspect), ["refused"])
        self.assertEqual(self.probe(finish), ["refused"])

    def test_switch_refuses_a_busy_destination_before_releasing_the_source(self):
        self.transaction("install", "5"*32)
        inspect = dict(operation="inspect", intended=self.intended, owner=os.getuid())
        state = self.guard.parent / "hermes-config-manager"
        state.mkdir(mode=0o700, exist_ok=True)
        for name in ("session.lock", "desktop-cloud.lock", "desktop-local.lock"):
            with self.subTest(name=name), (state / name).open("xb") as lock:
                os.fchmod(lock.fileno(), 0o600)
                fcntl.flock(lock, fcntl.LOCK_EX)
                self.assertEqual(self.probe(inspect), ["refused"])
            self.assertEqual(self.probe(inspect), ["verified"])

    def test_deployed_registration_after_distribution_upgrade(self):
        self.transaction("install", "3"*32)
        original = (self.guard / "wsl-pair.json").read_bytes()
        self.os_release.write_text('ID=debian\nVERSION_ID="26.04"\n')
        for operation in ("install", "repair", "remove"):
            command = dict(operation=operation, serial="4"*32, intended=self.intended)
            self.assertEqual(self.probe(command), ["refused"])
            self.assertEqual((self.guard / "wsl-pair.json").read_bytes(), original)
        self.os_release.write_text('ID=ubuntu\nVERSION_ID="26.04"\n')
        self.transaction("repair", "4"*32, previous=self.intended)
        inspect = dict(operation="inspect", intended=self.intended, owner=os.getuid())
        self.assertEqual(self.probe(inspect), ["verified"])
        foreign = dict(self.intended, manifest="f"*64)
        self.assertEqual(self.probe(dict(inspect, intended=foreign)), ["refused"])
        self.assertEqual(self.probe(dict(inspect, owner=os.getuid()+1)), ["refused"])
        self.assertEqual((self.guard / "wsl-pair.json").read_bytes(), original)
        self.transaction("remove", "5"*32, previous=self.intended)
        self.assertFalse(self.backend.exists())
        self.assertTrue((self.guard / "managed-tools-v1.2.3.json").is_file())

    def test_release_floor_and_existing_removal(self):
        for version in ("22.04", "24.04", "26.04", "bad"):
            self.os_release.write_text(f'ID=ubuntu\nVERSION_ID="{version}"\n')
            for operation in ("install", "repair", "remove"):
                with self.subTest(version=version, operation=operation):
                    message = {"operation": operation, "serial": "a" * 32, "intended": self.intended}
                    reply = subprocess.run(self.argv, input=self.bootstrap + json.dumps(message).encode() + b"\n",
                                           capture_output=True, timeout=10)
                    response = json.loads(reply.stdout.splitlines()[0])
                    supported = version in {"24.04", "26.04"} or operation == "remove"
                    self.assertEqual(response["status"], "ready" if supported else "refused")
                    if not supported:
                        self.assertEqual(response["reason"], "worker-platform")

    def test_interrupted_pair_reuses_the_exact_marker_and_removal_retains_the_guard(self):
        serial = "a" * 32
        self.transaction("install", serial, interrupt=True)
        self.assertTrue((self.guard / "package-transaction.json").exists())
        self.transaction("install", serial)
        self.assertEqual((self.backend / "VERSION").read_text(), "1.2.3\n")
        self.transaction("remove", "b" * 32, previous=self.intended)
        self.assertFalse(self.backend.exists())
        self.assertFalse((self.guard / "wsl-pair.json").exists())
        # The host may still hold its durable marker after the Linux release.
        self.transaction("remove", "b" * 32, previous=self.intended)
        self.assertFalse(self.backend.exists())
        self.assertTrue((self.guard / "package.lock").is_file())
        self.assertTrue((self.guard / "hcm-managed-tools").is_file())

    def test_refused_staged_payload_can_be_retried_with_the_verified_archive(self):
        serial = "c" * 32
        self.transaction("install", serial, bad_archive=True)
        self.assertFalse(self.backend.exists())
        self.assertFalse((self.backend.parent / f".incoming-{serial}").exists())
        self.transaction("install", serial)
        self.assertEqual((self.backend / "VERSION").read_text(), "1.2.3\n")

    def test_registered_backend_refuses_maintenance_until_each_holder_releases(self):
        self.transaction("install", "d" * 32)
        legacy = self.guard.parent / "hermes-config-manager"
        legacy.mkdir(mode=0o700)
        version = self.backend / "VERSION"
        identity = version.stat()
        for name in ("session.lock", "desktop-local.lock", "desktop-cloud.lock"):
            path = legacy / name
            path.touch(mode=0o600)
            with self.subTest(name=name), path.open("rb") as holder:
                fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.transaction("repair", "e" * 32, busy=True)
                self.assertTrue(os.path.samestat(version.stat(), identity))
                self.assertFalse((self.guard / "package-transaction.json").exists())
        self.transaction("repair", "e" * 32, previous=self.intended)
        self.assertEqual(version.read_text(), "1.2.3\n")
