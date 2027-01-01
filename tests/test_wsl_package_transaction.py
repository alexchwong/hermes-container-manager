import base64
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import selectors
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
        files = {"packaging/managed-tools-sha256.json": b"fixture", "VERSION": b"1.2.3\n", "hcm/desktop_session.py": b"# native fixture\n"}
        for name in ("hcm-package-guard", "hcm-desktop-role", "hcm-managed-tools"):
            files[f"packaging/{name}"] = b"# guarded fixture\n"
        manifest = json.dumps({name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()}).encode()
        files["backend-files.json"] = manifest
        self.intended = {"version": "1.2.3", "manifest": hashlib.sha256(manifest).hexdigest()}
        with io.BytesIO() as buffer:
            with tarfile.open(fileobj=buffer, mode="w") as archive:
                for name, raw in files.items():
                    entry = tarfile.TarInfo(name)
                    entry.size = len(raw)
                    entry.mode = 0o644
                    archive.addfile(entry, io.BytesIO(raw))
            self.archive = buffer.getvalue()

    def transaction(self, operation, serial, *, interrupt=False, previous=None, bad_archive=False, busy=False):
        archive = self.archive if operation != "remove" else b""
        if bad_archive:
            # Checksummed archive missing entries after the first valid member.
            archive = archive[:1024] + bytes(1024)
        with subprocess.Popen(self.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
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

    def probe(self, command, *phases):
        messages = b"".join(json.dumps(value).encode() + b"\n" for value in (command, *phases))
        result = subprocess.run(self.argv, input=self.bootstrap + messages, capture_output=True, timeout=10)
        return [json.loads(line)["status"] for line in result.stdout.splitlines()]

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
