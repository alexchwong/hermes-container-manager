"""Uninstall, reinstall and update recovery against a disposable installed service.

Every scenario uses synthetic data, real Docker volumes and the packaged entry point.
"""
from browser_fixture import goto_browser
import virtual_display

import argparse
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import shutil
import subprocess
import sys
import time
import zipfile

PROTECTED = Path("/var/lib/hermes-config-manager")
CODE = Path("/usr/local/lib/hermes-config-manager")
UNIT = Path("/etc/systemd/system/hermes-config-manager.service")
SERVICE = UNIT.name
PYTHON = "/usr/bin/python3"

# Exit before the Nth durable write or storage switch, as a power loss would.
CRASH = """
import os, sys
sys.path.insert(0, sys.argv[1])
from hcm import managed_backup, managed_guard, managed_service
from pathlib import Path
if sys.argv[2] == "activation":
    managed_service.start_after_review = lambda: os._exit(73)
else:
    limit, count = int(sys.argv[2]), 0
    def interrupt(module, name):
        original = getattr(module, name)
        def replacement(*args, **kwargs):
            global count
            count += 1
            if count == limit:
                os._exit(73)
            return original(*args, **kwargs)
        setattr(module, name, replacement)
    interrupt(managed_guard, "durable_record")
    managed_backup.durable_record = managed_guard.durable_record
    interrupt(managed_backup, "exchange_generation")
    for name in ("move_record", "exchange", "sync_state"):
        interrupt(managed_service, name)
managed_service.maintain(sys.argv[3], update=sys.argv[4]) if len(sys.argv) > 4 and sys.argv[4] != "keep" \\
    else managed_service.uninstall(sys.argv[3], sys.argv[4])
"""
CUT_PREPARATION = """
import os, runpy, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]).parent.parent))
from hcm import managed_runtime
prepare = managed_runtime.ManagedDocker.prepare
def cut(*args, **kwargs):
    prepare(*args, **kwargs)
    os._exit(73)
managed_runtime.ManagedDocker.prepare = cut
sys.argv.pop(0)
runpy.run_path(sys.argv[0], run_name="__main__")
"""

RESTORE_FOLDER = """
import io, json, secrets, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from hcm.managed_files import FileClient
client = FileClient(Path(sys.argv[2]))
session = secrets.token_urlsafe(32)
request = {"action": "restore", "target": sys.argv[4]}
for step in range(2):
    body = json.dumps(request).encode()
    with client.request("POST", "/folder?store=" + sys.argv[3] + "&path=retired", session,
                        body=io.BytesIO(body), length=len(body)) as response:
        assert response.status == 200, (step, response.status)
        result = json.load(response)
    if step == 0:
        request["approval"] = result["approval"]
    else:
        assert result["completed"]
"""


def seed_schedule(runtime, image):
    # Generate the real database using the reviewed image, without a source mount or account.
    code = """
import sys
from pathlib import Path
sys.path.insert(0, "/opt/hermes")
from cron.jobs import create_job, JOBS_FILE
home = Path("/opt/data")
(home / "scripts").mkdir(exist_ok=True)
(home / "scripts/imported.py").touch()
job = create_job(prompt="", schedule="every 1m", script="imported.py", no_agent=True, deliver="local")
assert job["enabled"] and JOBS_FILE == home / "cron/jobs.json"
print("DATABASE" + JOBS_FILE.read_bytes().hex())
"""
    data = runtime.run_engine("run", "--rm", "--pull", "never", "--network", "none", "--read-only",
                              "--user", "10000:10000", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                              "--tmpfs", "/opt/data:uid=10000,gid=10000,mode=0700", "--tmpfs", "/tmp",
                              "--env", "HOME=/opt/data", "--entrypoint", "/opt/hermes/.venv/bin/python",
                              image, "-I", "-c", code, timeout=60)
    row, = [line for line in data.decode().splitlines() if line.startswith("DATABASE")]
    return bytes.fromhex(row[8:])


def independent_source(parent, archive, owner, key, image):
    """Produce only a portable ZIP, with neither Docker volumes nor installed owner metadata."""
    from contextlib import ExitStack
    from hcm import backup_envelope, managed_backup, managed_folders, managed_guard, managed_runtime, store_files

    def reference(*parts):
        return managed_guard.reference(parts)

    stores, profiles, assignments = {}, {}, {}
    roots = {source: parent / source for source in managed_backup.PORTABLE_SOURCES}
    for path in roots.values():
        path.mkdir(mode=0o700)
    database = seed_schedule(managed_runtime, image)
    with ExitStack() as stack:
        for store, role in managed_folders.ROLES.items():
            home, folder = roots[role + "-home"], roots[store]
            (home / "clean-marker").write_text(role)
            for folder_name in ("cron", "scripts", "skills/transfer", "plugins/transfer", "hooks/transfer"):
                (home / folder_name).mkdir(parents=True)
            (home / "cron/jobs.json").write_bytes(database)
            for name in ("imported", "control"):
                (home / "scripts" / (name + ".py")).write_text(
                    f"from pathlib import Path\nPath('/opt/data/ran-{name}').touch()\n")
            (home / "skills/transfer/SKILL.md").write_text("# Synthetic transfer")
            for control in ("hooks", "plugins"):
                (home / control / "transfer/probe.txt").write_text(role)
            (home / "auth.json").write_text("synthetic-secret")
            (folder / "default").mkdir(mode=0o700)
            (folder / "default/clean-marker").write_text(store)
            (folder / "retired").mkdir(mode=0o700)
            (folder / "retired/only-copy").write_text(store)
            for tree in (home, folder):
                for child in [tree, *tree.rglob("*")]:
                    os.chown(child, *managed_runtime.AGENT)
            private = parent / (store + "-private")
            private.mkdir(mode=0o700)
            files, stage = [stack.enter_context(managed_runtime.descriptor(path, managed_runtime.DIRECTORY))
                            for path in (folder, private)]
            stores[store] = store_files.StoreFiles(files, stage)
            path = folder / "retired"
            item = {"path": "retired", "sourceRef": reference("source", "retired", store_files.signature(path.stat()))}
            managed_folders.save_zip(stores[store], item, reference)
            shutil.rmtree(path)
            profiles[role] = {"default": managed_backup.identity(home)}
            assignments[role + "/default"] = {"profile": profiles[role]["default"],
                                               "folder": managed_backup.identity(folder / "default")}
        summary = {"format": backup_envelope.FORMAT, "id": secrets.token_hex(16), "created": int(time.time()),
                   "owner": owner, "versions": {"hcm": None, "agent": None, "desktop": None}, "keyId": key["id"]}
        with archive.open("xb") as output, (parent / "payload.zip").open("x+b") as payload:
            manifest, _ = managed_backup.portable_zip(payload, roots, profiles, stores, assignments, parent,
                                                       classify=lambda paths: managed_runtime.private_path_batch(paths, image=image),
                                                       runtime=image, summary=summary)
            backup_envelope.pack(output, payload, manifest["about"], key, parent)


# Interrupt the child after the third actual rename, before checkpointing it.
# Only the disposable harness injects this. No production fault switch or modified installed files.
CUT_SWITCH = """
import os, runpy, subprocess, sys
child = """
CUT_SWITCH += repr("""
import os, runpy, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]).parent.parent))
from hcm import managed_backup
exchange = managed_backup.exchange_generation
count = 0
def stop(*args, **kwargs):
    global count
    exchange(*args, **kwargs)
    count += 1
    if count == 3:
        os._exit(73)
managed_backup.exchange_generation = stop
sys.argv.pop(0)
runpy.run_path(sys.argv[0], run_name="__main__")
""")
CUT_SWITCH += """
run = subprocess.run
def handoff(args, *rest, **kwargs):
    if isinstance(args, list) and args[3:4] == ["portable-handoff"]:
        try:
            run([*args[:2], "-c", child, *args[2:]], *rest, **kwargs)
        except subprocess.CalledProcessError as error:
            if error.returncode == 73:
                os._exit(73)
            raise
        raise AssertionError("Did not interrupt a real exchange")
    return run(args, *rest, **kwargs)
subprocess.run = handoff
sys.argv.pop(0)
runpy.run_path(sys.argv[0], run_name="__main__")
"""
# Replace one protected step with a failure, then run the reviewed operation.
FAIL = """
import sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from hcm import managed_backup, managed_runtime, managed_service, protected_engine
if sys.argv[2] in ("unlink", "unlinked"):
    remove = managed_backup.remove_archive
    def refuse(*args, **kwargs):
        if sys.argv[2] == "unlinked":
            remove(*args, **kwargs)
        raise OSError(5, "synthetic unlink failure")
    managed_backup.remove_archive = refuse
    run = lambda: managed_service.maintain(sys.argv[3], update=sys.argv[4])
elif sys.argv[2] == "restore":
    def refuse(*args, **kwargs):
        # The new package must already be in place when the restore starts.
        installed = (managed_service.CODE / "hcm/managed_guard.py").read_bytes()
        assert installed == (Path(sys.argv[1]) / "hcm/managed_guard.py").read_bytes()
        raise OSError(5, "synthetic restore failure")
    managed_backup.restore_homes = refuse
    run = lambda: managed_service.maintain(sys.argv[3], update=sys.argv[4])
elif sys.argv[2] == "backup":
    def refuse(*args, **kwargs):
        raise OSError(28, "synthetic full disk")
    managed_backup.create_portable = refuse
    import time
    run = lambda: managed_service.portable_backup(reference=sys.argv[3], stop_binding=sys.argv[4],
                                                   review_until=int(time.monotonic()) + 300)
else:
    advance = managed_service.advance
    def refuse(record, name, done, action):
        if name == "service":
            raise OSError(5, "synthetic protected service removal failure")
        return advance(record, name, done, action)
    managed_service.advance = refuse
    run = lambda: managed_service.uninstall(sys.argv[3], sys.argv[4])
try:
    run()
except protected_engine.EngineRefused as error:
    print(error.code)
except OSError as error:
    if sys.argv[2] != "backup" or error.errno != 28:
        raise
    print("disk-full")
"""
STATUS = """
import json, secrets, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from hcm.managed_files import FileClient
with FileClient(Path(sys.argv[2])).request("GET", "/status?store=library&path=", secrets.token_urlsafe(32)) as response:
    print(json.dumps(json.load(response)))
"""
VERIFY_GATE = """
import socket, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from hcm.managed_desktop import LOCAL_PROTOCOL, SOCKET, line, reply
from hcm.managed_files import owner_token
key = owner_token(Path(sys.argv[2]))
for operation in ("open", "test-local", "restart"):
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(10)
        connection.connect(str(SOCKET))
        reply(connection, {"role": "local", "operation": operation, "key": key,
                           "actionReference": "0" * 64, "localProtocol": LOCAL_PROTOCOL})
        result = line(connection)
        assert "service update" in result.get("error", ""), (operation, result)
"""

AGENT_FIXTURE = """
import json, os, sys
from pathlib import Path
mode = sys.argv.pop(1)
entry = Path(sys.argv.pop(1))
sys.path.insert(0, str(entry.parent.parent))
from hcm import agent_release, managed_guard, managed_service
if mode == "agent-offline":
    os.unshare(os.CLONE_NEWNET)
elif mode == "agent-historical":
    receipt = json.loads(sys.argv[sys.argv.index("--agent") + 1])
    github = agent_release.github
    agent_release.github = lambda path: github("/releases/tags/v" + receipt["version"] if path == "/releases/latest" else path)
else:
    checkpoint = managed_service.agent_switch_checkpoint
    def interrupt(record, phase):
        checkpoint(record, phase)
        if phase == "committed" and mode == "agent-after":
            os._exit(73)
    managed_service.agent_switch_checkpoint = interrupt
    replace = managed_service.replace_private
    def interrupt_pair(path, data, permissions, *args):
        if path == managed_service.CONFIG and mode == "agent-before":
            os._exit(73)
        replace(path, data, permissions, *args)
        if path == managed_service.CONFIG and mode == "agent-between":
            os._exit(73)
    managed_service.replace_private = interrupt_pair
    durable = managed_guard.durable_record
    def interrupt_boundary(path, record):
        durable(path, record)
        if path == managed_service.STATE / "boundary.json" and mode == "agent-boundary":
            os._exit(73)
    managed_guard.durable_record = interrupt_boundary
sys.argv[0] = str(entry)
managed_service.main()
"""


class Lifecycle:
    def __init__(self, owner, package):
        assert os.geteuid() == 0
        self.owner = pwd.getpwnam(owner)
        self.package = package
        self.state = Path(self.owner.pw_dir) / ".local/state/hermes-config-manager"
        self.env = {**os.environ, "SUDO_UID": str(self.owner.pw_uid)}
        self.volumes = Path(self.docker("info", "--format", "{{.DockerRootDir}}").strip()) / "volumes"
        sys.path.insert(0, str(package))
        from hcm import managed_backup, managed_guard, managed_runtime, managed_service
        self.backup, self.guard, self.runtime, self.service = managed_backup, managed_guard, managed_runtime, managed_service

    def docker(self, *args):
        return subprocess.run(["docker", *args], check=True, text=True, capture_output=True).stdout

    # Additional observation for the separate disposable isolation exercise.
    trace = ""

    def call(self, *args, package=None, failure=None):
        entry = (package or self.package) / "hcm/managed_service.py"
        prefix = ["-c", self.trace] if self.trace else []
        result = subprocess.run([PYTHON, "-I", *prefix, str(entry), *map(str, args)], env=self.env, text=True,
                                capture_output=True, timeout=1200)
        if failure:
            assert result.returncode and f"HCM-FAILURE:{failure}\n" in result.stderr, (args[0], failure, result.returncode, result.stderr)
        else:
            assert result.returncode == 0, (args[0], result.returncode, result.stderr)
        return result.stdout

    def crash(self, event, reference, target, package):
        result = subprocess.run([PYTHON, "-I", "-c", CRASH, str(package), str(event), reference, target],
                                env=self.env, text=True, capture_output=True, timeout=1200)
        assert result.returncode in (0, 73), result.stderr
        return result.returncode == 73

    def status(self, *, require_assignments=True):
        for _ in range(60):
            result = subprocess.run(["runuser", "-u", self.owner.pw_name, "--", PYTHON, "-I", "-c", STATUS,
                                     str(self.package), str(self.state)], text=True, capture_output=True, timeout=60)
            if result.returncode == 0:
                value = json.loads(result.stdout)
                assigned = not require_assignments or all(
                    set(row["profiles"]) == set(row.get("assigned", [])) for row in value["environments"])
                if value.get("reference") and assigned:
                    return value
            subprocess.run(["sleep", "1"], check=True)
        raise AssertionError("The service did not report verified, assigned profiles.")

    def records(self):
        return json.loads(self.call("inspect-recovery"))

    def delete_storage(self, scope, backup=None):
        inspected = json.loads(self.call("inspect-storage"))
        reference = inspected["deletionReferences"][scope]
        if backup is not None:
            reference = reference[backup]
        args = ("--backup", backup) if backup is not None else ()
        return self.call(scope, "--reference", reference, *args)

    def ensure_backup_key(self):
        code = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from hcm.backup_envelope import ensure_key
state = Path(sys.argv[2])
state.mkdir(mode=0o700, parents=True, exist_ok=True)
ensure_key(Path.home())
"""
        subprocess.run(["runuser", "-u", self.owner.pw_name, "--", PYTHON, "-I", "-c", code,
                        self.package, self.state], check=True, timeout=30)
        return self.backup.owner_backup_key(self.owner.pw_uid)

    def create_portable(self, *, transfer=None, failure=None):
        self.ensure_backup_key()
        if self.service.RETAINED.exists():
            args = ["--reference", self.records()["reference"]]
        else:
            status = self.status()
            args = ["--reference", status["uninstall"]["reference"], "--stop-binding", status["backupStop"]["binding"]]
        expiry = ["--review-until", int(time.monotonic()) + 600]
        if transfer is None:
            result = self.call("portable-create", *args, *expiry, failure=failure)
            return json.loads(result) if failure is None else None
        self.approve_private(["portable-create-export", *args, *expiry], [], output=transfer)

    def restore_portable(self, archive, *, cut=False, failure=None):
        with archive.open("rb") as source:
            digest = self.backup.file_digest(source.fileno())
            summary = self.service.backup_envelope.read_summary(source)
        args = ["portable-restore", self.state, "--archive-digest", digest,
                "--summary-reference", self.guard.reference(summary), "--key-selection", secrets.token_hex(16)]
        records = self.records()
        if records.get("resume") == "portable-restore":
            args += ["--reference", records["reference"]]
        elif records["state"] == "absent":
            args += ["--agent", json.dumps(self.service.agent_release.discover())]
        else:
            if self.service.RETAINED.exists():
                runtime = self.service.runtime_for(self.service.owner_configuration())
                reference = self.service.retained_restore_review(runtime, self.volumes.parent,
                                                                 self.service.retention_record())
            else:
                code = """
import json, secrets, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from hcm.managed_files import FileClient
with FileClient(Path(sys.argv[2])).request("GET", "/restore-review?store=safe&path=", secrets.token_urlsafe(32)) as reply:
    assert reply.status == 200, reply.status
    print(json.load(reply)["reference"])
"""
                reference = subprocess.check_output(["runuser", "-u", self.owner.pw_name, "--", PYTHON,
                                                     "-I", "-c", code, self.package, self.state],
                                                    text=True, timeout=120).strip()
            args += ["--destination-reference", reference]
        self.approve_private(args, [], archive, cut=cut, failure=failure)

    def recover_portable(self):
        self.call("portable-recover", self.state, "--reference", self.records()["reference"])

    def active(self):
        return subprocess.run(["systemctl", "is-active", "--quiet", SERVICE]).returncode == 0

    def home(self, name):
        return self.volumes / f"hcm-{name}-home/_data"

    def homes(self):
        return [self.backup.home_digest(self.home(name)) for name in ("cloud", "local")]

    def documents(self):
        result = {}
        for volume in ("hcm-cloud-library", "hcm-local-safe"):
            root = self.volumes / volume / "_data/files"
            result[volume] = root.stat().st_ino
            for path in sorted(root.rglob("*")):
                if path.is_file():
                    result[str(path)] = path.read_bytes()
        return result

    def seed(self):
        agent = self.runtime.AGENT
        for name in ("cloud", "local"):
            root = self.home(name)
            (root / "profiles/writer").mkdir(parents=True, exist_ok=True)
            (root / ".env").write_text(f"SYNTHETIC_KEY={name}\n")
            (root / "profiles/writer/.note").write_text("hidden " + name)
            (root / "outside-link").unlink(missing_ok=True)
            (root / "outside-link").symlink_to("/etc/passwd")
            (root / "same").unlink(missing_ok=True)
            os.link(root / ".env", root / "same")
            for path in (root / "profiles", root / "profiles/writer", root / ".env", root / "profiles/writer/.note", root / "outside-link"):
                os.chown(path, *agent, follow_symlinks=False)
            for path in (root / "profiles", root / "profiles/writer"):
                path.chmod(0o700)
            os.utime(root / ".env", ns=(1, 1_577_934_245_123_456_789))

    def backups(self):
        folder = PROTECTED / "backups"
        return {path.name for path in folder.iterdir()} if folder.exists() else set()

    def leftovers(self):
        for volume in ("hcm-cloud-home", "hcm-local-home", "hcm-library-copy"):
            for mark, copied in (("a", True), ("b", False)):
                wrapper = self.volumes / volume / (".hcm-" + mark * 32)
                wrapper.mkdir(mode=0o700, exist_ok=True)
                if copied and not (wrapper / "generation").exists():
                    subprocess.run(["cp", "-a", self.volumes / volume / "_data", wrapper / "generation"], check=True)

    def removed(self):
        names = self.docker("volume", "ls", "--format", "{{.Name}}").split()
        for volume in ("hcm-cloud-home", "hcm-local-home", "hcm-library-copy"):
            assert volume not in names and not (self.volumes / volume).exists(), volume
        containers = self.docker("container", "ls", "--all", "--format", "{{.Names}}").split()
        assert not [name for name in containers if name.startswith("hcm-")], containers
        assert not UNIT.exists() and not (CODE / "hcm/managed_service.py").exists()

    @staticmethod
    def event_time():
        from datetime import datetime, timezone
        return datetime.now(timezone.utc).isoformat()

    def check_image_transfers(self, since, route, *, allowed=0):
        events = self.docker("events", "--since", since, "--until", self.event_time(),
                             "--filter", "type=image", "--format", "{{.Action}}").splitlines()
        pulls = events.count("pull")
        assert pulls <= allowed and not {"delete", "untag"}.intersection(events), (route, events)
        print(f"PASS {route}: {pulls} Agent image pulls", flush=True)

    def reinstall(self, choice):
        since = self.event_time()
        self.call("reinstall", self.state, "--choice", choice, "--reference", self.records()["reference"])
        self.check_image_transfers(since, "reinstall " + (choice if choice in {"fresh", "reuse"} else "saved ZIP"))
        status = self.status()
        assert not status["folderIssue"]
        assert all(row["dispatch"] == [] and not row["running"] for row in status["environments"])
        return status

    def installed(self, package):
        return all((CODE / "hcm" / (name + ".py")).read_bytes() == (package / "hcm" / (name + ".py")).read_bytes()
                   for name in self.service.MODULES)

    def update_target(self):
        target = self.other if self.installed(self.package) else self.package
        return target, *self.update_review(target)

    def update_review(self, target):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); from hcm import managed_guard as g, managed_service as s; "
                "boundary = g.private_record(s.STATE / 'boundary.json'); "
                "runs = s.environment_run_reference(s.runtime_for(s.owner_configuration()), boundary); "
                "print(g.reference(s.digests(s.payload())), s.service_update_reference(boundary, runs))")
        digest, reference = subprocess.run([PYTHON, "-I", "-c", code, str(target)], check=True, text=True,
                                           capture_output=True).stdout.split()
        return digest, reference

    def policies(self):
        return {str(path.relative_to(PROTECTED)): path.read_bytes()
                for path in sorted((PROTECTED / "policy").rglob("*")) if path.is_file()}

    def no_update_remains(self):
        assert not [path for path in (PROTECTED / "backups").iterdir() if path.name.startswith(("update-2", ".partial-"))]
        assert not list(PROTECTED.glob("update-*.json")) and not (PROTECTED / "pending-policy.json").exists()
        assert not list(CODE.glob(".service-*"))

    def injected(self, kind, *args, package=None):
        result = subprocess.run([PYTHON, "-I", "-c", FAIL, str(package or CODE), kind, *args],
                                env=self.env, text=True, capture_output=True, timeout=1200)
        assert result.returncode == 0, result.stderr
        return result.stdout.split()[-1]

    def refused(self, reference, label, env=None, compare=True):
        """A refused uninstall removes nothing, whatever stopped it."""
        homes = self.homes() if compare else None
        result = subprocess.run([PYTHON, "-I", str(CODE / "hcm/managed_service.py"), "remove-managed", reference,
                                 "--mode", "keep"], env=env or self.env, text=True, capture_output=True, timeout=1200)
        assert result.returncode, (label, "was accepted")
        assert (not compare or self.homes() == homes) and not (PROTECTED / "retained.json").exists(), label
        code = [line.split(":", 1)[1] for line in result.stderr.splitlines() if line.startswith("HCM-FAILURE:")]
        print("  refused " + label + ": " + (code[0] if code else "no failure code"), flush=True)

    def restart(self):
        subprocess.run(["systemctl", "reset-failed", SERVICE], check=False)
        subprocess.run(["systemctl", "restart", SERVICE], check=True, timeout=190)

    def refusals(self):
        """C2-C5: owner, incident, pending work, mounts, swapped roots and open files."""
        self.seed()
        reference = self.status()["uninstall"]["reference"]
        other = pwd.getpwnam("nobody")
        self.refused(reference, "another owner", env={**self.env, "SUDO_UID": str(other.pw_uid)})
        assert self.active()
        for name, label in (("incident.json", "an incident"), ("pending-policy.json", "unrelated pending work")):
            record = PROTECTED / name
            assert not record.exists()
            record.write_text("{}\n")
            record.chmod(0o600)
            try:
                self.refused(reference, label)
            finally:
                record.unlink()
        self.restart()

        reference = self.status()["uninstall"]["reference"]
        outside = Path("/var/tmp/hcm-nested-source")
        outside.mkdir(exist_ok=True)
        (outside / "keep").write_text("keep")
        nested = self.home("cloud") / "nested"
        nested.mkdir(exist_ok=True)
        os.chown(nested, *self.runtime.AGENT)
        homes = self.homes()
        # The running service treats this as an incident, so test the uninstall's own check.
        subprocess.run(["systemctl", "stop", SERVICE], check=True)
        subprocess.run(["mount", "--bind", str(outside), str(nested)], check=True)
        try:
            self.refused(reference, "a nested mount", compare=False)
        finally:
            subprocess.run(["umount", str(nested)], check=True)
        assert self.homes() == homes
        nested.rmdir()
        assert (outside / "keep").read_text() == "keep"
        self.restart()

        reference = self.status()["uninstall"]["reference"]
        root = self.home("local")
        subprocess.run(["systemctl", "stop", SERVICE], check=True)
        aside = root.with_name("_data-aside")
        root.rename(aside)
        root.mkdir(mode=0o700)
        try:
            result = subprocess.run([PYTHON, "-I", str(CODE / "hcm/managed_service.py"), "remove-managed", reference,
                                     "--mode", "keep"], env=self.env, text=True, capture_output=True, timeout=1200)
            assert result.returncode and aside.is_dir() and not (PROTECTED / "retained.json").exists()
        finally:
            root.rmdir()
            aside.rename(root)
        self.restart()

        reference = self.status()["uninstall"]["reference"]
        with (self.home("local") / ".env").open():
            self.refused(reference, "an open file")
        self.restart()
        self.status()
        print("PASS refused uninstalls kept both homes", flush=True)

    def adopted(self, guides):
        """Create named profiles and require each to use its own store folder."""
        for name in ("cloud", "local"):
            for path in (self.home(name) / "profiles", self.home(name) / "profiles/writer"):
                path.mkdir(mode=0o700, exist_ok=True)
                os.chown(path, *self.runtime.AGENT)
        for _ in range(60):
            status = self.status()
            if all({"default", "writer"} <= set(row["assigned"]) for row in status["environments"]):
                break
            time.sleep(1)
        assert not status["folderIssue"]
        assert all({"default", "writer"} <= set(row["assigned"]) and row["dispatch"] == []
                   for row in status["environments"]), status
        assert all(guide.read_text() == "kept " + str(guide) for guide in guides)
        copy = list((self.volumes / "hcm-library-copy/_data").rglob("kept.md"))
        assert copy and all("hcm-cloud-library" in path.read_text() for path in copy), copy

    def seed_documents(self):
        self.seed()
        status = self.status()
        assert all({"default", "writer"} <= set(row["assigned"]) for row in status["environments"]), status
        guides = []
        for volume in ("hcm-cloud-library", "hcm-local-safe"):
            for profile in ("default", "writer"):
                guide = self.volumes / volume / "_data/files" / profile / "kept.md"
                guide.write_text("kept " + str(guide))
                os.chown(guide, *self.runtime.AGENT)
                guides.append(guide)
        assert all(guide.read_text() == "kept " + str(guide) for guide in guides)
        return guides

    def profiles(self):
        """Default and named profiles retain their assigned folders through reuse."""
        guides = self.seed_documents()
        self.call("remove-managed", self.status()["uninstall"]["reference"], "--mode", "keep", package=CODE)
        self.reinstall("reuse")
        self.adopted(guides)
        print("PASS retained profiles reused their assigned folders with dispatch off", flush=True)

    def incomplete_removal(self):
        """The browser resumes an exact kept-data removal after an interrupted package step."""
        from playwright.sync_api import expect

        self.seed()
        before = self.homes(), self.documents(), self.backups()
        reference = self.status()["uninstall"]["reference"]
        assert self.injected("leftover", reference, "keep") == "removal-incomplete"
        found = self.records()
        assert found["state"] == "legacy-removing" and found["remaining"], found
        self.call("resume-removal", "0" * 64, "--mode", "keep", failure="recovery-changed")
        with self.approved_page() as page:
            page.get_by_role("button", name="Review recovery", exact=True).first.click()
            page.get_by_role("button", name="Resume removal", exact=True).click()
            expect(page.get_by_role("heading", name="Managed Hermes is uninstalled")).to_be_visible(timeout=180000)
        self.reinstall("reuse")
        assert (self.homes(), self.documents(), self.backups()) == before

    def failed_backup(self):
        """A portable backup that cannot be published keeps the installation intact."""
        self.seed()
        self.ensure_backup_key()
        status = self.status()
        before = self.homes(), self.backups()
        assert self.injected("backup", status["uninstall"]["reference"], status["backupStop"]["binding"]) == "disk-full"
        assert (self.homes(), self.backups()) == before and not (PROTECTED / "retained.json").exists()
        self.status()

    @contextmanager
    def approved_page(self):
        """Exercise the normal browser, sudo and xterm with a disposable owner."""
        import signal
        import threading

        from playwright.sync_api import sync_playwright

        name = self.owner.pw_name
        assert name == "hcm-browser-owner" and self.package.parent == Path("/var/tmp/hcm-installed-browser")
        password = secrets.token_urlsafe(24)
        subprocess.run(["chpasswd"], input=f"{name}:{password}\n", text=True, check=True)
        subprocess.run(["usermod", "-aG", "sudo", name], check=True)
        owner = ["runuser", "-u", name, "--"]
        address, failures = [], []
        ready, finished = threading.Event(), threading.Event()

        def publish(output):
            for line in output:
                if not address and re.fullmatch(r"http://127\.0\.0\.1:[0-9]+/#[A-Za-z0-9_-]{43}", line.strip()):
                    address.append(line.strip())
                    ready.set()

        def prompts():
            """Find the reviewed sudo prompts that wait in this owner's administrator terminals."""
            for path in Path("/proc").glob("[0-9]*/cmdline"):
                try:
                    command = path.read_bytes().split(b"\0")[:-1]
                    real = int(re.search(r"^Uid:\s+([0-9]+)", (path.parent / "status").read_text(), re.M)[1])
                except (OSError, TypeError):
                    continue
                if command[:2] == [b"/usr/bin/sudo", b"-p"] and command[-1] == b"-v" and real == self.owner.pw_uid:
                    yield path.parent.name

        def accept_passwords(display):
            seen = set()
            xdotool = [*owner, "env", "DISPLAY=" + display, "xdotool"]

            def type_into(*arguments, **options):
                return subprocess.run([*xdotool, *arguments], capture_output=True, text=True, timeout=10, **options)

            while not finished.wait(0.2):
                for process in set(prompts()) - seen:
                    try:
                        # Let sudo turn off echo before typing into its window.
                        time.sleep(1)
                        window, = type_into("search", "--onlyvisible", "--name", "^Hermes Container Manager$").stdout.split()
                        type_into("windowfocus", window, check=True)
                        type_into("type", "--clearmodifiers", "--file", "-", input=password, check=True)
                        type_into("key", "Return", check=True)
                        seen.add(process)
                    except (ValueError, subprocess.SubprocessError) as error:
                        # The command line holds no password. Keep its output out of the log.
                        failures.append(type(error).__name__)
                        if len(failures) > 20:
                            return

        screen, display = virtual_display.start(owner)
        # WSLg can leave Xvfb with only an abstract X11 socket. Keep it for
        # xterm, and give the packaged manager the real Wayland socket.
        wayland = (["WAYLAND_DISPLAY=wayland-0", "XDG_RUNTIME_DIR=/mnt/wslg/runtime-dir"]
                   if os.environ.get("HCM_TEST_DESKTOP_WSLG") == "1" else [])
        launcher = None
        try:
            launcher = subprocess.Popen([*owner, "env", "HCM_UI=manager", "DISPLAY=" + display, *wayland, "/usr/bin/python3",
                                         str(self.package.parent / "browser_fixture.py"), str(self.package)],
                                        stdout=subprocess.PIPE, text=True, start_new_session=True)
            threading.Thread(target=publish, args=(launcher.stdout,), daemon=True).start()
            terminals = threading.Thread(target=accept_passwords, args=(display,), daemon=True)
            terminals.start()
            assert ready.wait(30), "The packaged app did not publish a private loopback URL"
            with sync_playwright() as playwright, playwright.chromium.launch(executable_path=shutil.which("chromium")) as browser:
                page = browser.new_page()
                page.set_default_timeout(60000)
                page.route("**/api/versions/check", lambda route: route.abort())
                with page.expect_response("**/api/overview"):
                    goto_browser(page, address[0])
                page.locator("#setup-progress[hidden]").wait_for(state="attached")
                yield page
        finally:
            finished.set()
            if failures:
                print("Administrator terminal typing was retried:", ", ".join(failures), file=sys.stderr, flush=True)
            for process in (launcher, screen):
                if process is not None:
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    process.wait(20)
            subprocess.run(["gpasswd", "-d", name, "sudo"], check=True, stdout=subprocess.DEVNULL)
            subprocess.run(["passwd", "-l", name], check=True, stdout=subprocess.DEVNULL)

    def browser_uninstall(self, page):
        from playwright.sync_api import expect

        page.locator("#managed-advanced summary").click()
        page.get_by_role("button", name="Uninstall Managed Hermes", exact=True).click()
        expect(page.get_by_role("heading", name="Managed Hermes is uninstalled")).to_be_visible(timeout=180000)
        assert not self.active()

    def interface(self):
        """Uninstall and reuse the retained volumes through the packaged main page."""
        from playwright.sync_api import expect

        self.status()
        homes, kept = self.homes(), self.backups()
        with self.approved_page() as page:
            def button(name):
                return page.get_by_role("button", name=name, exact=True)

            self.browser_uninstall(page)
            assert self.backups() == kept and self.homes() == homes
            button("Reinstall Hermes").click()
            outcome = page.locator("#outcome").get_by_text(re.compile("Reinstalled"))
            review = button("Review reinstall")
            expect(outcome.or_(review)).to_be_visible(timeout=180000)
            if review.is_visible():
                review.click()
            expect(outcome).to_be_visible(timeout=180000)
        assert self.active() and self.backups() == kept and self.homes() == homes
        print("PASS browser uninstall and reinstall kept both homes and the existing backups", flush=True)

    def browser_install(self):
        from playwright.sync_api import expect

        assert not PROTECTED.exists() and not CODE.exists()
        with self.approved_page() as page:
            page.get_by_role("button", name="Install Managed Hermes", exact=True).click()
            expect(page.locator("#outcome")).to_contain_text("Setup complete", timeout=720000)
        assert self.active() and self.records()["state"] == "installed"
        assert not any(row["running"] for row in self.status()["environments"])

    def browser_backup(self):
        from playwright.sync_api import expect

        before = self.backups()
        with self.approved_page() as page:
            page.get_by_role("button", name="Storage & Backups", exact=True).click()
            if not self.active():
                page.get_by_role("button", name="Check storage", exact=True).click()
                expect(page.locator("#outcome")).to_contain_text("Online estimate only", timeout=300000)
                page.get_by_role("button", name="Review recovery", exact=True).first.click()
                expect(page.locator("#outcome")).to_contain_text("Recovery records checked", timeout=300000)
            page.get_by_role("button", name="Create backup", exact=True).click()
            expect(page.locator("#outcome")).to_contain_text("Portable ZIP verified", timeout=300000)
            expect(page.get_by_text("Saved backup", exact=True).first).to_be_visible()
        assert self.backups() > before

    def refresh_retained_review(self, page, *, required=False):
        from playwright.sync_api import expect

        if required or (self.state / "managed-retained.json").exists():
            # Direct lifecycle commands do not update the browser's retained-data hint.
            page.get_by_role("button", name="Review recovery", exact=True).first.click()
            expect(page.locator("#outcome")).to_contain_text("Recovery records checked", timeout=300000)

    def browser_close_running_hermes(self):
        from installed_model_route import activate_role
        from playwright.sync_api import expect

        activate_role(self.owner, "cloud")
        assert any(row["running"] for row in self.status()["environments"])
        with self.approved_page() as page:
            review = page.get_by_role("button", name="Review closing Hermes", exact=True)
            dialog = page.locator("dialog[open]")
            confirm = dialog.get_by_role("button", name="Close Hermes", exact=True).and_(
                dialog.locator("button:enabled"))
            changed = page.locator("#outcome, dialog[open] [role=alert]").filter(
                has_text="Evidence changed or expired. Cancel, check again and open a fresh review.").first
            for attempt in range(3):
                if attempt:
                    page.reload(wait_until="domcontentloaded")
                page.get_by_role("button", name="Storage & Backups", exact=True).click()
                self.refresh_retained_review(page)
                review.click()
                started = time.monotonic()
                try:
                    expect(confirm.or_(changed).first).to_be_visible(timeout=60000)
                except AssertionError as error:
                    raise AssertionError(f"Close Hermes review unavailable after "
                                         f"{time.monotonic() - started:.1f}s (limit 60s)") from error
                if not changed.is_visible():
                    confirm.click()
                    break
                if dialog.is_visible():
                    dialog.get_by_role("button", name="Cancel", exact=True).click()
                print(f"Close Hermes review changed before approval (attempt {attempt + 1}).", flush=True)
            else:
                raise AssertionError("Cloud did not provide a current Close Hermes review in three attempts.")
            expect(page.locator("#outcome")).to_contain_text("Cloud Hermes stopped.", timeout=90000)
        assert not any(row["running"] for row in self.status()["environments"])

    def interrupted_restore_preserves_docker_file(self):
        record = self.guard.private_record(PROTECTED / self.service.DATA_JOURNAL)
        image = record["before"]["image"]
        volume = self.runtime.VOLUMES["cloud-home"]
        name = "hcm-restore-interruption-probe"
        path = self.home("cloud") / name
        assert not path.exists()
        previous = self.records()["reference"]
        self.docker("run", "--rm", "--pull=never", "--network=none", "--user", "10000:10000",
                    "--mount", f"type=volume,source={volume},target=/fixture",
                    "--entrypoint", "/bin/sh", image, "-c",
                    "printf '%s' 'docker restore probe' > /fixture/hcm-restore-interruption-probe")
        assert path.read_text() == "docker restore probe"
        seen = self.records()
        assert seen["reference"] != previous
        assert any(issue["area"] == "cloud-home" and issue["file"] == name for issue in seen["restoreIssues"]), seen
        self.call("portable-recover", self.state, "--reference", previous, failure="recovery-changed")
        self.call("portable-recover", self.state, "--reference", seen["reference"], failure="restore-files-changed")
        assert path.read_text() == "docker restore probe" and not self.active()
        path.unlink()

    @staticmethod
    def storage_plan(page, button, operation, identifier):
        from playwright.sync_api import TimeoutError as BrowserTimeout

        # The result notice precedes the final status refresh. A plan needs fresh evidence.
        stage = "status refresh"
        destination = []
        started = time.monotonic()
        try:
            page.locator("#setup-progress[hidden]").wait_for(state="attached", timeout=60000)
            stage = "plan response"
            started = time.monotonic()
            page.on("response", lambda reply: destination.append(reply.status)
                    if reply.url.endswith("/api/backup/restore-review") else None)
            with page.expect_response("**/api/managed/plan", timeout=60000) as plan:
                button.click(timeout=60000)
            assert plan.value.ok, (operation, plan.value.status)
            body = plan.value.request.post_data_json
            assert body["operation"] == operation and body.get("backup") == identifier
            if operation.startswith("delete-"):
                stage = "warning"
                started = time.monotonic()
                confirm = page.locator("dialog[open]").get_by_role("button", name="Permanently delete", exact=True)
                confirm.wait_for(state="visible", timeout=60000)
                return confirm
        except BrowserTimeout:
            elapsed = time.monotonic() - started
            raise AssertionError(f"{operation} {stage} timed out (limit 60s, elapsed {elapsed:.1f}s, "
                                 f"destination review HTTP {destination})") from None

    def browser_restore(self, identifier, *, replacing):
        from playwright.sync_api import expect

        with self.approved_page() as page:
            page.get_by_role("button", name="Storage & Backups", exact=True).click()
            self.refresh_retained_review(page, required=not replacing)
            page.get_by_role("button", name="Check storage", exact=True).click()
            expect(page.locator("#outcome")).to_contain_text("Online estimate only", timeout=300000)
            article = page.locator("article").filter(has=page.get_by_role("heading", name=re.compile(identifier[:8])))
            label = "Replace current data from backup" if replacing else "Restore"
            self.storage_plan(page, article.get_by_role("button", name=label, exact=True),
                              "portable-restore", identifier)
            if replacing:
                page.locator("dialog[open] [data-confirm]").click()
            expect(page.locator("#outcome")).to_contain_text("Restore returned", timeout=300000)

    def browser_delete(self, label, identifier=None):
        from playwright.sync_api import expect

        with self.approved_page() as page:
            page.get_by_role("button", name="Storage & Backups", exact=True).click()
            page.get_by_role("button", name="Check storage", exact=True).click()
            expect(page.locator("#outcome")).to_contain_text("Online estimate only", timeout=300000)
            if not self.active():
                # Match the retained-data hint to a current protected inspection.
                page.get_by_role("button", name="Review recovery", exact=True).first.click()
                expect(page.locator("#outcome")).to_contain_text("Recovery records checked", timeout=300000)
            if identifier:
                selected = page.locator("article").filter(has=page.get_by_role("heading", name=re.compile(identifier[:8])))
            else:
                selected = page.locator("#storage-danger")
                selected.locator("summary").click()
            before = self.backups()
            operation = {"Delete": "delete-backup", "Delete all backups": "delete-backups",
                         "Delete retained data": "delete-retained", "Delete all managed data": "delete-all"}[label]
            confirm = self.storage_plan(page, selected.get_by_role("button", name=label, exact=True),
                                        operation, identifier)
            assert self.backups() == before
            confirm.click()
            message = ("The reviewed deletion finished." if identifier or label == "Delete all backups"
                       else "Deletion and setup readiness verified.")
            expect(page.locator("#outcome")).to_contain_text(message, timeout=300000)

    def removal(self):
        """Interrupt kept-data removal without dropping files or allowing an unreviewed retry."""
        self.seed()
        sampled = "microsoft" in os.uname().release.lower()
        for event in (2, 4, 9, 14, 19) if sampled else range(1, 25):
            reference = self.status()["uninstall"]["reference"]
            before = self.homes(), self.documents(), self.backups()
            interrupted = self.crash(event, reference, "keep", CODE)
            if not (PROTECTED / "retained.json").exists():
                assert interrupted
                self.restart()
            else:
                found = self.records()
                if found["phase"] == "prepare":
                    self.call("resume-removal", found["reference"], "--mode", "keep", failure="removal-unstarted")
                    self.restart()
                else:
                    if found["state"] == "legacy-removing":
                        assert interrupted
                        self.call("resume-removal", "0" * 64, "--mode", "keep", failure="recovery-changed")
                        self.call("resume-removal", found["reference"], "--mode", "keep")
                    self.reinstall("reuse")
            assert (self.homes(), self.documents(), self.backups()) == before
            if not interrupted:
                break
        print("PASS interrupted kept-data removal used only its current review and preserved all bytes", flush=True)

    def archive(self, **changes):
        roots = {name + "-home": self.home(name) for name in ("cloud", "local")}
        binding = self.service.archive_binding(self.service.owner_configuration())
        target = self.backup.reserve_archive(PROTECTED, "uninstall")
        return self.backup.create_archive(PROTECTED, target, roots, {**binding, **changes})

    def approve_private(self, args, answers, source=None, *, cut=False, output=None, fixture=None, failure=None):
        """Drive only a disposable synthetic operation. Keep the private disclosure out of logs."""
        import errno
        import pty
        import select
        import signal
        pid, fd = pty.fork()
        if not pid:
            if source:
                os.dup2(os.open(source, os.O_RDONLY), 0)
            if output:
                os.dup2(output.fileno(), 1)
            probe = CUT_PREPARATION if cut == "prepare" else CUT_SWITCH
            if cut == "prepared":
                probe = probe.replace('if isinstance(args, list) and args[3:4] == ["portable-handoff"]:',
                                      'if isinstance(args, list) and args[3:4] == ["portable-handoff"]:\n        os._exit(73)')
            if cut == "staging":
                probe = probe.replace("managed_backup.exchange_generation = stop",
                                      "managed_backup.stage_portable = lambda *args: os._exit(73)")
            prefix = []
            if fixture or isinstance(cut, str) and cut.startswith("agent-"):
                prefix = ["-c", AGENT_FIXTURE, fixture or cut]
            elif cut:
                prefix = ["-c", probe]
            if self.trace:
                prefix = ["-c", self.trace, *prefix]
            os.execve(PYTHON, [PYTHON, "-I", *prefix, str(self.package / "hcm/managed_service.py"), *map(str, args)], self.env)
        buffer = b""
        started = time.monotonic()
        limit = 1200
        deadline = started + limit
        try:
            while time.monotonic() < deadline:
                if not select.select([fd], [], [], 2)[0]:
                    continue
                try:
                    data = os.read(fd, 8192)
                except OSError as error:
                    if error.errno != errno.EIO:
                        raise
                    break
                if not data:
                    break
                buffer = (buffer + data)[-16384:]
                if b"Review: 1) Every path" in buffer:
                    os.write(fd, b"2\n")
                    buffer = b""
                elif b"Choose an action [Enter cancels]:" in buffer:
                    if not answers:
                        raise AssertionError((args[0], "Unexpected private confirmation"))
                    os.write(fd, b"2\n" if answers.pop(0) == "CONTROLS" else b"1\n")
                    buffer = b""
            else:
                raise TimeoutError(f"Private terminal {args[0]} timed out after "
                                   f"{time.monotonic() - started:.1f}s (limit {limit}s)")
            _, code = os.waitpid(pid, 0)
            pid = None
            # Emit only the public failure code, never the terminal or private review.
            result = os.waitstatus_to_exitcode(code)
            if failure:
                assert result == 1 and not answers and b"HCM-FAILURE:" + failure.encode() + b"\r\n" in buffer, (args[0], failure, result)
            elif result != (73 if cut else 0) or answers:
                failures = re.findall(rb"(?m)^HCM-FAILURE:([a-z-]{1,48})\r?$", buffer)
                if b"agent-unavailable" in failures:
                    for line in buffer.splitlines():
                        if re.fullmatch(
                            rb"Agent verification \((release|tag|registry manifest|registry authentication)\): "
                            rb"(HTTP [0-9]{3}|transport error|response too large|5s socket timeout after [0-9.]+s)", line,
                        ):
                            print(line.decode("ascii"), flush=True)
                journal = PROTECTED / self.service.DATA_JOURNAL
                phase = self.guard.private_record(journal).get("phase") if journal.exists() else None
                raise AssertionError((args[0], result, len(answers), failures, phase))
        finally:
            os.close(fd)
            if pid and not os.waitpid(pid, os.WNOHANG)[0]:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)

    def previous_release(self, latest):
        from unittest.mock import patch
        from hcm import agent_release

        def recent_releases():
            for page in range(1, 11):
                path = f"{agent_release.API}/releases?per_page=10&page={page}"
                releases = json.loads(agent_release.request(agent_release.GITHUB, path)[0])
                yield from releases
                if len(releases) < 10:
                    break

        previous = None
        for candidate in recent_releases():
            name = candidate["tag_name"]
            if (candidate["draft"] or candidate["prerelease"]
                    or not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", name)
                    or tuple(map(int, name[1:].split("."))) >= tuple(map(int, latest["version"].split(".")))):
                continue
            github = agent_release.github
            with patch.object(agent_release, "github", side_effect=lambda path: github(
                    "/releases/tags/" + name if path == "/releases/latest" else path)):
                try:
                    previous = agent_release.discover()
                    break
                except ValueError:
                    continue
        assert previous is not None, "A genuine earlier official Agent receipt is required"
        return previous

    def agent_versions(self, exercise=None, previous=None, latest=None):
        from datetime import datetime, timezone
        if exercise is None:
            latest = self.service.agent_release.discover()
            previous = self.previous_release(latest)
        driver = self.docker("info", "--format", "{{.Driver}} {{json .DriverStatus}}").strip()
        store = "containerd" if "io.containerd.snapshotter.v1" in driver else "classic"
        if os.environ.get("HCM_TEST_IMAGE_STORE"):
            assert store == os.environ["HCM_TEST_IMAGE_STORE"], (store, driver)
        print("Agent switch test image store", store, driver, flush=True)

        if exercise:
            for receipt in (previous, latest):
                print("Verified Agent", receipt["version"], receipt["commit"], receipt["indexDigest"],
                      receipt["image"], receipt["configDigest"], flush=True)

        config = PROTECTED / "owner.json"
        boundary = PROTECTED / "boundary.json"

        def args(operation, target=None):
            switches = self.status()["agentSwitch"]
            command = [operation, "--reference", switches["reference"], "--review-until", int(time.monotonic()) + 600]
            return command + (["--agent", json.dumps(target)] if target else [])

        def switch_with_recovery(operation, before_commit, target=None):
            reviewed_owner = config.read_bytes()
            reviewed_boundary = self.guard.private_record(boundary)
            pulls = []
            for cut in (*before_commit, "agent-after"):
                since = datetime.now(timezone.utc).isoformat()
                self.approve_private(args(operation, target), [], cut=cut)
                if exercise:
                    cold = bool(target and target["image"] not in exercise.refs)
                    if target:
                        exercise.remember(target["image"])
                    exercise.boundary(operation + " " + cut, interrupted=True, pulls=int(cold))
                journal = self.guard.private_record(PROTECTED / self.service.DATA_JOURNAL)
                assert set(journal["volumeDigests"]) == set(self.runtime.VOLUMES)
                assert "snapshot" not in journal and not (PROTECTED / "maintenance-copies").exists()
                interrupted = self.records()
                assert interrupted["resume"] == "agent-recover", interrupted
                assert interrupted["phase"] == ("committed" if cut == "agent-after" else "switching")
                assert not self.active()
                recovery = ["agent-recover", "--reference", interrupted["reference"]]
                if cut == "agent-between":
                    self.approve_private(recovery, [], cut="agent-between")
                    assert self.records() == interrupted and not self.active()
                    if exercise:
                        exercise.boundary("interrupted recovery", interrupted=True)
                self.approve_private(recovery, [])
                assert self.active() and self.records()["state"] == "installed"
                assert not (PROTECTED / "maintenance-copies").exists()
                assert all(not row["running"] for row in self.status()["environments"])
                if cut != "agent-after":
                    assert config.read_bytes() == reviewed_owner
                    assert self.guard.private_record(boundary) == reviewed_boundary
                events = self.docker("events", "--since", since, "--until", datetime.now(timezone.utc).isoformat(),
                                     "--filter", "type=image", "--format", "{{.Action}}").splitlines()
                assert not {"delete", "untag"}.intersection(events), events
                pulls.append(events.count("pull"))
                if exercise:
                    exercise.boundary(operation + " recovered " + cut)
            assert sum(pulls if target is None else pulls[1:]) == 0, (operation, pulls)
            return sum(pulls)

        initial = self.guard.private_record(config)["agent"]
        assert initial == previous, "Begin with the verified earlier Agent"
        original_documents = self.documents()
        if exercise:
            exercise.refusals(args("agent-upgrade", latest))
        saved = self.create_portable()["id"]
        archive, _ = self.backup.portable_record(PROTECTED, saved)
        prior_owner = config.read_bytes()
        prior_boundary = self.guard.private_record(boundary)
        prior_reference = previous["image"]
        prior_image = self.docker("image", "inspect", "--format", "{{.Id}}", prior_reference)
        cuts = ("agent-before", "agent-between", "agent-boundary")
        upgrade_pulls = switch_with_recovery("agent-upgrade", cuts, latest)
        assert upgrade_pulls == 1, upgrade_pulls
        assert self.guard.private_record(config)["agent"] == latest
        expected_id = latest["image"].split("@", 1)[1] if store == "containerd" else latest["configDigest"]
        assert self.guard.private_record(boundary)["image"] == expected_id
        marker = self.home("local") / "after-agent-upgrade"
        marker.write_text("synthetic newer work")
        os.chown(marker, *self.runtime.AGENT)
        rollback_pulls = switch_with_recovery("agent-rollback", ("agent-before", "agent-between", "agent-boundary"))
        self.status()
        assert config.read_bytes() == prior_owner
        assert marker.read_text() == "synthetic newer work"
        assert not list((PROTECTED / "maintenance-copies").glob("*"))
        assert self.documents() == original_documents
        assert self.docker("image", "inspect", "--format", "{{.Id}}", prior_reference) == prior_image
        assert self.docker("image", "inspect", "--format", "{{.Id}}", latest["image"]).strip() == expected_id
        for role, identity in self.guard.private_record(boundary)["roles"].items():
            installed = json.loads(self.docker("container", "inspect", identity))[0]
            mounts = installed["Mounts"]
            assert all(not row["Destination"].endswith("/docker.sock") for row in mounts)
            assert not installed["HostConfig"]["Privileged"]
            if role == "cloud":
                assert not any(row.get("Name") == self.runtime.VOLUMES["safe"] for row in mounts)
            else:
                assert installed["HostConfig"]["NetworkMode"] == "none"
                assert any(row.get("Name") == self.runtime.VOLUMES["copy"] and not row["RW"] for row in mounts)
        print("PASS official Agent switch recovery and rollback",
              latest["platform"], prior_reference, prior_boundary["image"], latest["image"], expected_id,
              "upgrade pulls", upgrade_pulls, "rollback pulls", rollback_pulls, flush=True)
        if exercise:
            exercise.newer_work(marker, archive)
        else:
            marker.unlink()

        # Return to the same verified newer Agent saved by the completed upgrade.
        # The installed target and reuse are observable without another vendor lookup.
        switch = self.status()["agentSwitch"]
        assert switch["previousVersion"] == latest["version"] and switch["previousRelation"] == "newer"
        self.approve_private(args("agent-rollback"), [])
        assert self.guard.private_record(config)["agent"] == latest
        if exercise:
            exercise.boundary("return to newer Agent")
        before_purge = config.read_bytes()
        since = datetime.now(timezone.utc).isoformat()
        self.call("remove-managed", self.status()["uninstall"]["reference"], "--mode", "keep", package=CODE)
        if exercise:
            exercise.absent("uninstall before purge")
        self.delete_storage("delete-retained")
        assert self.records()["detailState"] == "backups-only"
        if exercise:
            exercise.absent("purge")
        self.reinstall("fresh")
        if exercise:
            exercise.seed_safe()
            exercise.boundary("reinstall after purge")
        assert config.read_bytes() == before_purge
        assert self.guard.private_record(boundary)["image"] == expected_id
        self.check_image_transfers(since, "purge and fresh reinstall retained the upgraded Agent")

    def clean_restore(self):
        import tempfile
        assert not PROTECTED.exists() and not CODE.exists()
        from image_storage import preflight
        source_image = preflight()
        key = self.ensure_backup_key()
        with tempfile.TemporaryDirectory() as destination:
            archive = Path(destination) / "transfer.zip"

            def source_image_present():
                return subprocess.run(["docker", "image", "inspect", source_image],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0

            fixture_owned = not source_image_present()
            # Produce a genuine historical schedule using the independent source image.
            # Leave any image that was present at provisioning in the store.
            if fixture_owned:
                self.docker("image", "pull", source_image)
            try:
                with tempfile.TemporaryDirectory() as source:
                    independent_source(Path(source), archive, self.owner.pw_name, key, source_image)
                assert not Path(source).exists()
            finally:
                if fixture_owned:
                    self.docker("image", "rm", source_image)
            if fixture_owned:
                assert not source_image_present(), "The destination must classify with its reviewed Agent"
            with archive.open("rb") as data:
                digest = self.backup.file_digest(data.fileno())
            since = self.event_time()
            self.restore_portable(archive, cut="prepare")
            self.check_image_transfers(since, "prepare clean portable restore", allowed=1)
            assert not self.active() and self.records()["phase"] == "preparing"
            self.call("install", self.state, failure="setup-maintenance")
            since = self.event_time()
            self.restore_portable(archive)
            self.check_image_transfers(since, "resume clean portable restore")
            status = self.status()
            config = self.service.owner_configuration()
            assert config["agent"] == self.service.agent_release.identity(config["agent"])
            assert self.guard.private_record(PROTECTED / "boundary.json")["image"] in self.service.agent_release.image_ids(config["agent"])
            assert not any(item["running"] for item in status["environments"])
            for store, role in self.service.managed_folders.ROLES.items():
                home = self.home(role)
                assert (home / "clean-marker").read_text() == role and not (home / "auth.json").exists()
                root = self.volumes / self.runtime.VOLUMES[store] / "_data"
                assert (root / "files/default/clean-marker").read_text() == store
                item, = (root / ".staging").glob("folder-retired-*.zip")
                subprocess.run(["runuser", "-u", self.owner.pw_name, "--", PYTHON, "-I", "-c", RESTORE_FOLDER,
                                self.package, self.state, store, item.name], check=True, timeout=60)
                assert (root / "files/retired/only-copy").read_text() == store
            with archive.open("rb") as data:
                assert self.backup.file_digest(data.fileno()) == digest
            assert self.records()["state"] == "installed" and not self.backups()

    def dispatch_round_trip(self):
        # Existing installation, original owner and a distinct Cloud profile.
        folder = self.home("cloud") / "profiles/reviewer"
        for path in (folder.parent, folder):
            path.mkdir(mode=0o700, exist_ok=True)
            os.chown(path, *self.runtime.AGENT)
        policies = self.service.policy_paths()
        expected = {role: [] for role in policies}
        for role, selected in (("cloud", ["reviewer"]), ("local", ["default"]), ("cloud", []),
                               ("local", []), ("cloud", ["reviewer"])):
            rows = {row["environment"]: row for row in self.status()["environments"]}
            unchanged = {key: path.read_bytes() for key, path in policies.items() if key != role}
            old = json.loads(policies[role].read_bytes())
            reference = rows[role]["dispatchReference"]
            self.call("dispatch", reference, "--environment", role, "--profiles", json.dumps(selected), package=CODE)
            old["kanban"]["dispatch_profiles"] = selected
            assert old == json.loads(policies[role].read_bytes())
            assert all(policies[key].read_bytes() == content for key, content in unchanged.items())
            expected[role] = selected
            for row in self.status()["environments"]:
                key = row["environment"]
                assert row["dispatch"] == expected[key] and not row["running"]
                assert row["profiles"] == rows[key]["profiles"]
            if role == "cloud" and selected:
                stale = subprocess.run([PYTHON, "-I", CODE / "hcm/managed_service.py", "dispatch", reference,
                                        "--environment", role, "--profiles", "[]"], env=self.env,
                                       capture_output=True, timeout=90)
                assert stale.returncode and self.active()
                assert old == json.loads(policies[role].read_bytes())
        print("PASS independent default and named dispatch, both Off, stale refusal and idle gateways", flush=True)

    def retained_round_trip(self, *, portable=False):
        if portable:
            config = self.home("cloud") / "config.yaml"
            assert not os.path.lexists(config), "Unexpected Cloud settings after clean restore"
            self.dispatch_round_trip()
        status = self.status()
        assert not any(item["running"] for item in status["environments"])
        before = self.backups()
        roots = [self.volumes / volume / "_data" for volume in self.runtime.VOLUMES.values()]
        identities = [self.backup.identity(path) for path in roots]
        if portable:
            for role in ("cloud", "local"):
                path = self.home(role) / "transfer-marker"
                path.write_text(role)
                os.chown(path, *self.runtime.AGENT)
        if not portable:
            self.call("remove-managed", "0" * 64, "--mode", "keep", package=CODE, failure="removal-changed")
            assert self.backups() == before and self.active()
            assert [self.backup.identity(path) for path in roots] == identities
        fresh = self.status()
        if not portable:
            assert fresh["uninstall"]["reference"] == status["uninstall"]["reference"]
            assert fresh["reference"] == status["reference"]
        self.call("remove-managed", fresh["uninstall"]["reference"], "--mode", "keep", package=CODE)
        record = self.records()
        assert record["state"] == "legacy-removed" and record["mode"] == "keep"
        assert self.backups() == before and not self.active()
        assert [self.backup.identity(path) for path in roots] == identities
        report = json.loads(self.call("inspect-storage"))
        assert report["detailState"] == "retained" and report["logicalBytes"] > 0
        if portable:
            cache = self.home("cloud") / "home"
            cache.mkdir(mode=0o700)
            os.chown(cache, *self.runtime.AGENT)
            for index in range(6000):
                child = cache / ("x" * 64 + str(index))
                child.touch()
                os.chown(child, *self.runtime.AGENT)
            self.browser_backup()
            item, = self.records()["portable"]
            archive, receipt = self.backup.portable_record(PROTECTED, item["id"])
            assert archive.stat().st_size == receipt["size"]
            assert receipt["summary"]["excluded"] >= 1
            shutil.rmtree(cache)
            import tempfile
            import hashlib
            with tempfile.TemporaryFile() as transfer:
                self.approve_private(["portable-export", "--backup", item["id"], "--reference", receipt["digest"]],
                                     [], output=transfer)
                transfer.seek(0)
                digest = transfer.readline().strip().decode()
                encrypted = transfer.read()
                assert hashlib.sha256(encrypted).hexdigest() == digest == receipt["digest"]
                key = self.backup.owner_backup_key(self.owner.pw_uid)
                with self.service.backup_envelope.unpack(io.BytesIO(encrypted), PROTECTED, key) as (payload, summary):
                    assert summary == receipt["summary"]
                    with zipfile.ZipFile(payload) as exported:
                        manifest = json.loads(exported.read("manifest.json"))
                        for role in ("cloud", "local"):
                            for group in ("hooks", "plugins"):
                                area = f"{role}-home"
                                path = f"{group}/transfer/probe.txt"
                                trees = {**manifest["trees"], **manifest.get("inactive", {})}
                                matches = [f"{prefix}/{index:08d}" for prefix, tree in trees.items()
                                           if prefix.split("/")[-1] == area
                                           for index, entry in enumerate(tree) if entry["path"] == path]
                                assert matches and all(exported.read(member) == role.encode() for member in matches)
        self.reinstall("reuse")
        assert [self.backup.identity(path) for path in roots] == identities
        if portable:
            for role in ("cloud", "local"):
                (self.home(role) / "transfer-marker").write_text("newer")
            assert not os.path.lexists(config), "Unexpected Cloud settings before first start after reinstall"
            for phase in ("prepared", "staging"):
                self.browser_close_running_hermes()
                prior = self.policies()
                self.restore_portable(archive, cut=phase)
                assert not self.active() and self.records()["phase"] == phase
                self.interrupted_restore_preserves_docker_file()
                self.recover_portable()
                assert self.active() and [self.backup.identity(path) for path in roots] == identities
                assert self.policies() == prior, f"{phase} recovery changed the protected policies"
                assert not any(item["running"] for item in self.status()["environments"])
            self.browser_close_running_hermes()
            prior = self.policies()
            self.restore_portable(archive, cut=True)
            journal = self.guard.private_record(PROTECTED / self.service.DATA_JOURNAL)
            assert journal["phase"] == "switching" and len(journal["exchanged"]) == 2
            assert sum(self.backup.identity(path) != old for path, old in zip(roots, identities, strict=True)) == 3
            assert self.records()["resume"] == "portable-recover" and not self.active()
            assert subprocess.run(["systemctl", "start", SERVICE], timeout=190).returncode != 0
            assert not self.active()
            self.interrupted_restore_preserves_docker_file()
            used_reference = self.records()["reference"]
            self.recover_portable()
            assert [self.backup.identity(path) for path in roots] == identities, "Switching rollback changed volume identities"
            assert self.policies() == prior, "Switching rollback changed the protected policies"
            assert all((self.home(role) / "transfer-marker").read_text() == "newer" for role in ("cloud", "local"))
            assert all(not item["running"] for item in self.status()["environments"])
            # A second recovery request must not repeat the switch or stop the healthy service.
            replay = subprocess.run([PYTHON, "-I", str(self.package / "hcm/managed_service.py"),
                                     "portable-recover", str(self.state), "--reference", used_reference], env=self.env,
                                    capture_output=True, timeout=30)
            assert replay.returncode != 0 and self.active() and self.records()["state"] == "installed"
            assert not any(list(path.parent.glob(".hcm-*")) for path in roots)
            self.browser_restore(item["id"], replacing=True)
            assert not (PROTECTED / self.service.DATA_JOURNAL).exists()
            assert all(self.backup.identity(path) != old for path, old in zip(roots, identities, strict=True))
            current = self.status()
            assert all(not item["running"] and not item["dispatch"] for item in current["environments"])
            cloud = next(item for item in current["environments"] if item["environment"] == "cloud")
            assert cloud["providerState"] == "absent" and cloud["actionReference"], cloud.get("launchReason")
            assert not next(item for item in current["environments"] if item["environment"] == "local")["actionReference"]
            inspected = json.loads(self.call("inspect-cloud"))
            assert {entry["profile"] for entry in inspected} == set(
                next(row for row in current["environments"] if row["environment"] == "cloud")["profiles"])
            assert all(set(entry) == {"profile", "raw", "selected", "state"}
                       and entry["state"] not in {"saved", "invalid"} for entry in inspected)
            for role in ("cloud", "local"):
                marker = self.home(role) / "transfer-marker"
                assert marker.read_text() == role
                marker.unlink()
            from installed_model_route import activate_role, exercise, restored_schedule
            identities = self.guard.private_record(PROTECTED / "boundary.json")["roles"]
            activate_role(self.owner, "cloud")
            try:
                restored_schedule(self.owner, "cloud", identities["cloud"])
            finally:
                activate_role(self.owner, "cloud", endpoint="stop")
            exercise(self.owner, identities["local"], "lmstudio", "--restored-schedule")
            assert not any(item["running"] for item in self.status()["environments"])
            for role in ("cloud", "local"):
                assert not (self.home(role) / "ran-imported").exists()
            self.delete_storage("delete-backup", item["id"])
            # Use incompressible fixture data once, after the interruption matrix.
            large = self.home("cloud") / "hcm-portable-round-trip.bin"
            with large.open("xb") as seed:
                for _ in range(257):
                    seed.write(os.urandom(1024**2))
            os.chown(large, *self.runtime.AGENT)
            with large.open("rb") as seed:
                original = hashlib.file_digest(seed, "sha256").hexdigest()
            with tempfile.TemporaryDirectory(prefix="hcm-portable-round-trip-") as directory, tempfile.TemporaryFile() as transfer:
                self.create_portable(transfer=transfer)
                transfer.seek(0)
                exported = json.loads(transfer.readline())
                digest = transfer.readline().strip().decode()
                assert digest == exported["digest"]
                external = Path(directory) / "portable.zip"
                with external.open("xb") as output:
                    shutil.copyfileobj(transfer, output, 1024**2)
                assert external.stat().st_size == exported["size"] > 256 * 1024**2
                with external.open("rb") as exported_file:
                    assert hashlib.file_digest(exported_file, "sha256").hexdigest() == digest
                assert self.active() and not any(row["running"] for row in self.status()["environments"])
                repeated, = self.records()["portable"]
                assert repeated["id"] == exported["id"]
                second, receipt = self.backup.portable_record(PROTECTED, repeated["id"])
                assert all(receipt[key] == exported[key] for key in ("id", "name", "size", "digest"))
                with second.open("rb") as saved:
                    assert hashlib.file_digest(saved, "sha256").hexdigest() == digest
                large.unlink()
                self.restore_portable(external)
            with large.open("rb") as restored:
                assert hashlib.file_digest(restored, "sha256").hexdigest() == original
            large.unlink()
            print("PASS portability restored the exact fixture bytes from the exported ZIP above 256 MiB", flush=True)
            for role in ("cloud", "local"):
                assert not (self.home(role) / "ran-imported").exists()
            self.delete_storage("delete-backup", repeated["id"])
        assert self.backups() == before
        if portable:
            self.check_recovery_install(reviewer=True)

    def check_recovery_install(self, *, reviewer=False):
        """Require the exact profiles seeded in the selected recovery fixture."""
        assert self.installed(self.package)
        status = self.status()
        assert re.fullmatch(r"[0-9a-f]{64}", status["uninstall"]["reference"])
        rows = status["environments"]
        assert sorted(row["environment"] for row in rows) == ["cloud", "local"]
        for row in rows:
            assert row["running"] is False
            expected = ["default", "reviewer"] if reviewer and row["environment"] == "cloud" else ["default"]
            assert row["profiles"] == row["assigned"] == expected

    def backups_only_setup(self):
        self.check_recovery_install()
        before = self.backups()
        assert not before
        paths = [self.volumes / volume / "_data" for volume in self.runtime.VOLUMES.values()]
        for role in ("cloud", "local"):
            marker = self.home(role) / "portable-marker"
            marker.write_text(role)
            os.chown(marker, *self.runtime.AGENT)
        identifier = self.create_portable()["id"]
        self.call("remove-managed", self.status()["uninstall"]["reference"], "--mode", "keep", package=CODE)
        saved = self.backups()
        self.delete_storage("delete-retained")
        record = self.records()
        assert record["detailState"] == "backups-only" and record["state"] == "review-required"
        assert self.backups() == saved and not any(path.exists() for path in paths)
        report = json.loads(self.call("inspect-storage"))
        assert report["detailState"] == "backups-only" and not report["locations"]
        self.browser_restore(identifier, replacing=False)
        assert self.backups() == saved and all(path.exists() for path in paths)
        assert not any(item["running"] for item in self.status()["environments"])
        for role in ("cloud", "local"):
            marker = self.home(role) / "portable-marker"
            assert marker.read_text() == role
            marker.unlink()
        self.browser_delete("Delete", identifier)
        assert self.backups() == before

    def purge_survivors(self):
        """Start and end with empty permanent inventory on this isolated fixture."""
        import tempfile
        assert not self.backups()
        paths = [self.volumes / volume / "_data" for volume in self.runtime.VOLUMES.values()]
        markers = [self.volumes / self.runtime.VOLUMES[key] / "_data/files/default/survivor"
                   for key in ("library", "safe")]

        def expect_markers():
            assert [path.read_text() for path in markers] == ["0", "1"]
            assert not any(row["running"] for row in self.status()["environments"])

        def purge(scope):
            # Include owner-side Desktop cleanup before reviewing permanent deletion.
            with self.approved_page() as page:
                self.browser_uninstall(page)
            import socket
            home = self.home("cloud")
            link = home / "outside-link"
            link.symlink_to(external)
            os.lchown(link, *self.runtime.AGENT)
            stale = home / "gateway.sock"
            if not os.path.lexists(stale):
                with socket.socket(socket.AF_UNIX) as sock:
                    sock.bind(str(stale))
                os.chown(stale, *self.runtime.AGENT)
            assert stale.is_socket()
            self.browser_delete("Delete retained data" if scope == "delete-retained" else "Delete all managed data")
            assert external.is_file()
            assert all(not path.exists() for path in paths)
            assert self.records()["detailState"] == "backups-only"

        for index, path in enumerate(markers):
            path.write_text(str(index))
            os.chown(path, *self.runtime.AGENT)
        self.create_portable()
        item, = self.records()["portable"]
        archive, receipt = self.backup.portable_record(PROTECTED, item["id"])
        with tempfile.TemporaryDirectory() as directory:
            external = Path(directory) / "external.zip"
            shutil.copyfile(archive, external)
            saved = self.backups()
            purge("delete-retained")
            assert self.backups() == saved
            self.approve_private(["reinstall", self.state, "--choice", "fresh", "--reference",
                                  self.records()["reference"]], [])
            assert self.backups() == saved and not any(path.exists() for path in markers)
            self.restore_portable(archive)
            expect_markers()
            purge("delete-retained")
            since = self.event_time()
            self.restore_portable(external)
            self.check_image_transfers(since, "restore portable ZIP with a retained identity")
            expect_markers()
            self.archive()
            self.browser_delete("Delete all backups")
            assert not self.backups()
            expect_markers()
            self.archive()
            purge("delete-all")
            assert not self.backups()
            with external.open("rb") as source:
                assert self.backup.file_digest(source.fileno()) == receipt["digest"]
            self.approve_private(["reinstall", self.state, "--choice", "fresh", "--reference",
                                  self.records()["reference"]], [])
            assert not any(path.exists() for path in markers)
            self.status()

    def prepare_recovery(self):
        # Recovery no longer inherits documents and backups from profiles().
        guides = self.seed_documents()
        prior = self.archive()
        archive, record, _ = self.backup.archive_paths(PROTECTED, prior)
        return {path: path.read_bytes() for path in [*guides, archive, record]}

    def restoration(self):
        """Select an exact protected portable ZIP from the main page."""
        # Keep the unsafe links for the refusal check, then remove only our fixtures.
        before = self.homes(), self.backups()
        self.create_portable(failure="portable-creation")
        assert (self.homes(), self.backups()) == before and self.active()
        for role in ("cloud", "local"):
            home = self.home(role)
            external, alias = home / "outside-link", home / "same"
            assert external.readlink() == Path("/etc/passwd")
            assert alias.is_file() and not alias.is_symlink() and alias.samefile(home / ".env")
            external.unlink()
            alias.unlink()
        marker = self.home("cloud") / "reviewed-version"
        marker.write_text("before")
        os.chown(marker, *self.runtime.AGENT)
        saved = self.create_portable()["id"]
        marker.write_text("after")
        other = self.create_portable()["id"]
        self.browser_restore(saved, replacing=True)
        assert marker.read_text() == "before"
        assert not any(row["running"] for row in self.status()["environments"])
        self.browser_delete("Delete", saved)
        self.browser_delete("Delete", other)

    def mixed_version_update(self, baseline):
        """Interrupt activation and restore the actual older package and unit."""
        assert self.installed(baseline) and not self.installed(self.package)
        self.seed()
        # The older status API does not report bindings. Let startup assign the seeded profiles.
        self.restart()
        original = self.status(require_assignments=False)
        assert not original["folderIssue"]
        profiles = {row["environment"]: set(row["profiles"]) for row in original["environments"]}
        assert profiles == {"cloud": {"default", "writer"}, "local": {"default", "writer"}}, profiles
        bindings = self.guard.private_record(PROTECTED / "profile-folders.json")
        assert all(f"{role}/{name}" in bindings for role, names in profiles.items() for name in names)
        homes, documents, policies, backups = self.homes(), self.documents(), self.policies(), self.backups()
        boundary = self.guard.private_record(PROTECTED / "boundary.json")
        files = [Path(name) for name in boundary["files"]]
        unit = UNIT.read_bytes()
        digest, reference = self.update_review(self.package)
        assert self.crash("activation", reference, digest, self.package)
        assert self.installed(self.package) and not self.active()
        found = self.records()
        assert found["state"] == "update" and found["saved"], found
        subprocess.run(["systemctl", "start", SERVICE], check=True, timeout=190)
        activated = self.status(require_assignments=False)
        assert activated["updateVerification"]
        assigned = {row["environment"]: set(row["assigned"]) for row in activated["environments"]}
        assert assigned == profiles, assigned
        subprocess.run(["runuser", "-u", self.owner.pw_name, "--", PYTHON, "-I", "-c", VERIFY_GATE,
                        str(self.package), str(self.state)], check=True, timeout=60)
        assert self.homes() == homes
        self.call("recover-update", found["reference"])
        assert self.installed(baseline) and self.active()
        assert self.guard.fingerprint(files) == boundary["files"] and UNIT.read_bytes() == unit
        assert self.homes() == homes and self.documents() == documents and self.policies() == policies
        restored = self.status(require_assignments=False)
        assert not restored["folderIssue"] and self.backups() == backups
        assert [row["profiles"] for row in restored["environments"]] == [row["profiles"] for row in original["environments"]]
        self.no_update_remains()
        print("PASS activation gated Local tests and restarts, and rollback restored the older service, unit and data", flush=True)

        digest, reference = self.update_review(self.package)
        self.call("update", reference, "--digest", digest)
        assert self.installed(self.package) and self.active() and self.homes() == homes
        assert self.documents() == documents, "documents"
        assert self.policies() == policies, "policies"
        assert self.backups() == backups, "backups"
        self.no_update_remains()
        print("PASS same-format service update preserved both homes, documents, policies and backups", flush=True)

    def updates(self):
        """R7-R8: automatic restore, rollback, retained recovery data and cleanup."""
        # A second compatible build makes every service update a real package change.
        self.other = self.package.with_name(self.package.name + "-other")
        shutil.rmtree(self.other, ignore_errors=True)
        shutil.copytree(self.package, self.other)
        with (self.other / "hcm/managed_guard.py").open("a") as module:
            module.write("\n# disposable alternative build\n")
        self.seed()
        self.status()
        homes, documents = self.homes(), self.documents()
        similar = PROTECTED / "backups/update-similar.zip"
        similar.write_text("unrelated")
        kept = self.backups()
        inode = self.home("cloud").stat().st_ino
        policies = self.policies()
        target, digest, reference = self.update_target()
        self.call("update", reference, "--digest", digest, package=target)
        assert self.installed(target) and self.homes() == homes and self.documents() == documents
        assert self.policies() == policies
        assert self.home("cloud").stat().st_ino != inode
        assert self.backups() == kept
        self.no_update_remains()
        assert not self.status()["folderIssue"]
        print("PASS service update restored both homes on the new version without a full snapshot", flush=True)

        for event in (3, 6, 9, 12, 14, 16):
            previous = self.package if self.installed(self.package) else self.other
            target, digest, reference = self.update_target()
            assert self.crash(event, reference, digest, target), event
            found = self.records()
            assert found["state"] == "update", (event, found["state"])
            if (PROTECTED / "pending-policy.json").exists():
                assert subprocess.run(["systemctl", "start", SERVICE], capture_output=True).returncode
            self.call("recover-update", "0" * 64, failure="recovery-changed")
            if event == 12:
                name = next(path for path in (PROTECTED / "backups").glob("update-2*.zip"))
                original = name.read_bytes()
                with name.open("r+b") as stream:
                    stream.write(b"damaged")

                def evidence():
                    journal = PROTECTED / "pending-policy.json"
                    record = self.guard.private_record(journal)
                    staged = CODE / record["package"]
                    files = [path for path in staged.iterdir() if path.suffix == ".py"]
                    assert files and not self.active()
                    return (journal.read_bytes(), name.read_bytes(), name.with_suffix(".zip.json").read_bytes(),
                            self.guard.fingerprint(files), self.homes(), self.documents(), self.policies())

                damaged = evidence()
                self.call("inspect-recovery", failure="update-drift")
                assert evidence() == damaged
                self.call("recover-update", found["reference"], "--choice", "rollback", failure="update-drift")
                assert evidence() == damaged
                with name.open("r+b") as stream:
                    stream.write(original)
            self.call("recover-update", self.records()["reference"])
            assert self.installed(previous) and self.active(), event
            assert self.homes() == homes and self.documents() == documents
            self.no_update_remains()
        print("PASS interrupted updates restored the previous version and data, and kept evidence on failure", flush=True)

        target, digest, reference = self.update_target()
        assert self.injected("unlink", reference, digest, package=target) == "update-cleanup"
        restored = self.home("cloud").stat().st_ino
        assert self.active() and self.installed(target) and list((PROTECTED / "backups").glob("update-2*.zip"))
        found = self.records()
        assert found["state"] == "cleanup", found
        self.call("recover-update", found["reference"])
        assert self.home("cloud").stat().st_ino == restored, "cleanup retry repeated the restore"
        assert self.homes() == homes and self.backups() == kept
        self.no_update_remains()
        print("PASS a failed ZIP delete was retried as cleanup only", flush=True)

        target, digest, reference = self.update_target()
        assert self.injected("unlinked", reference, digest, package=target) == "update-cleanup"
        assert not list((PROTECTED / "backups").glob("update-2*.zip"))
        self.call("recover-update", self.records()["reference"])
        self.no_update_remains()
        assert self.homes() == homes and self.backups() == kept
        print("PASS cleanup verified an already deleted ZIP as absent", flush=True)

        previous = self.package if self.installed(self.package) else self.other
        target, digest, reference = self.update_target()
        assert self.injected("restore", reference, digest, package=target) == "update-interrupted"
        assert not self.active() and list((PROTECTED / "backups").glob("update-2*.zip"))
        self.call("recover-update", self.records()["reference"])
        assert self.installed(previous) and self.homes() == homes and self.backups() == kept
        self.no_update_remains()
        print("PASS a failed restore kept the recovery data and returned to the previous version", flush=True)

        # The last rollback leaves the alternate build installed.
        assert self.installed(self.other)
        digest, reference = self.update_review(self.package)
        self.call("update", reference, "--digest", digest, package=self.package)
        assert self.installed(self.package) and self.active()
        assert self.homes() == homes and self.documents() == documents
        assert self.policies() == policies and self.backups() == kept
        self.no_update_remains()
        similar.unlink()


def timed(label, check, *args):
    print(f"::group::{label}", flush=True)
    start = time.monotonic()
    try:
        return check(*args)
    finally:
        print(f"::endgroup::\n{label}: {time.monotonic() - start:.1f}s", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", action="store_true", required=True)
    parser.add_argument("owner")
    parser.add_argument("package", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--baseline", type=Path)
    mode.add_argument("--upgrade-maintenance", action="store_true")
    mode.add_argument("--service-maintenance", action="store_true")
    mode.add_argument("--restore-reinstall", action="store_true")
    mode.add_argument("--deletion-recovery", action="store_true")
    mode.add_argument("--failure-recovery", action="store_true")
    mode.add_argument("--clean", action="store_true")
    mode.add_argument("--browser-install", action="store_true")
    mode.add_argument("--keep", action="store_true")
    mode.add_argument("--file-transition", action="store_true")
    arguments = parser.parse_args()
    lifecycle = Lifecycle(arguments.owner, arguments.package.resolve(strict=True))
    if arguments.browser_install:
        timed("Install through the packaged main page", lifecycle.browser_install)
    elif arguments.clean:
        timed("Resume a clean restore from an independent source", lifecycle.clean_restore)
    elif arguments.file_transition:
        timed("Uninstall and reinstall through the main page", lifecycle.interface)
    elif arguments.keep:
        timed("Keep and reattach the same five volumes", lifecycle.retained_round_trip)
    elif arguments.baseline:
        timed("Interrupt, roll back and complete upgrade", lifecycle.mixed_version_update,
              arguments.baseline.resolve(strict=True))
    elif arguments.upgrade_maintenance or arguments.service_maintenance:
        timed("Verify browser uninstall and retained reinstall", lifecycle.interface)
        timed("Verify uninstall refusals", lifecycle.refusals)
        timed("Verify profile preservation", lifecycle.profiles)
        if arguments.upgrade_maintenance:  # Manual combined run. CI shares the lifecycle-switch job.
            timed("Verify Agent switching, interruption and rollback", lifecycle.agent_versions)
    elif arguments.restore_reinstall or arguments.failure_recovery:
        timed("Keep, restore portable data and delete the reviewed ZIP", lambda: lifecycle.retained_round_trip(portable=True))
    if arguments.deletion_recovery or arguments.failure_recovery:
        timed("Restore a portable ZIP after retained storage deletion", lifecycle.backups_only_setup)
        timed("Recover portable backups and verify both bulk deletions", lifecycle.purge_survivors)
        preserved = timed("Seed profiles, both stores and a prior backup", lifecycle.prepare_recovery)
        for label, check in (("Verify incomplete removal", lifecycle.incomplete_removal),
                             ("Verify failed backup", lifecycle.failed_backup),
                             ("Interrupt uninstall and reinstall", lifecycle.removal),
                             ("Restore a selected archive", lifecycle.restoration),
                             ("Interrupt updates, roll back and clean up", lifecycle.updates)):
            timed(label, check)
            for path, data in preserved.items():
                assert path.read_bytes() == data, path
    assert lifecycle.installed(lifecycle.package)
