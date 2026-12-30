"""Observe the extracted installation independently on a fresh, disposable systemd host."""
import argparse
import http.client
import io
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import tarfile
import tempfile
import zipfile

from installed_lifecycle import CODE, PROTECTED, PYTHON, SERVICE, Lifecycle

# Count requests too, including unsuccessful attempts that emit no daemon event.
# Never record argv, environment, terminal output or private records.
TRACE = """
import os, runpy, sys
def observe(event, args):
    if event != 'subprocess.Popen' or os.path.basename(args[0]) != 'docker':
        return
    cmd = args[1][1:]
    if cmd[:1] == ['--host']:
        cmd = cmd[2:]
    kind = 'other'
    if cmd[:1] == ['rmi'] or cmd[:2] in (['image', 'rm'], ['image', 'remove'], ['image', 'prune'], ['system', 'prune']):
        kind = 'remove'
    elif cmd[:2] == ['image', 'pull'] or cmd[:1] == ['pull']:
        kind = 'pull'
    with open(os.environ['HCM_OBSERVATIONS'], 'a') as log:
        print(kind, file=log)
sys.addaudithook(observe)
sys.argv.pop(0)
if sys.argv[0] == '-c':
    program = sys.argv.pop(1)
    exec(program)
else:
    runpy.run_path(sys.argv[0], run_name='__main__')
"""

# Route a documentation address only to a local synthetic peer. Also listen on
# its private address. No provider, DNS or internet dependency for these checks.
PEER = """
import socket
with socket.socket() as server:
    server.bind(('', 0))
    server.listen()
    print(server.getsockname()[1], flush=True)
    while True:
        client, _ = server.accept()
        with client:
            client.sendall(b'fixture')
"""
PUBLIC, PRIVATE = "203.0.113.2", "198.18.7.2"

PROBE = """
import errno, os, socket, sys, time
from pathlib import Path
role, public, private, port, gateway, local_port, nonce = sys.argv[1:]
assert os.getuid() == 10000 and os.getgid() == 10000
assert not any(os.path.lexists(p) for p in ('/run/docker.sock','/var/run/docker.sock','/run/containerd/containerd.sock'))
assert 'DOCKER_HOST' not in os.environ
for address, number in ((public, port), (private, port), (gateway, local_port)):
    allowed = role == 'cloud' and address == public
    try:
        connection = socket.create_connection((address, int(number)), timeout=1)
    except OSError:
        assert not allowed, 'Cloud lost its allowed route'
    else:
        with connection:
            assert allowed, 'Unexpected network access'
            assert connection.makefile('rb').read(7) == b'fixture'
safe = Path('/safe/files/disposable-private')
published = Path('/copy/current/disposable-public')
if role in ('cloud', 'copier'):
    assert not Path('/safe').exists()
    try:
        safe.read_bytes()
    except FileNotFoundError:
        pass
    else:
        raise AssertionError('Safe was readable')
if role == 'cloud':
    assert not Path('/copy').exists()
    if nonce:
        Path('/library/files/disposable-public').write_text(nonce)
elif role == 'local':
    assert not Path('/library').exists()
    if nonce:
        assert safe.read_text() == 'local only'
        for attempt in range(120):
            if published.is_file() and published.read_text() == nonce:
                break
            time.sleep(.25)
        assert published.read_text() == nonce
        try:
            published.write_text('reverse')
        except OSError as error:
            assert error.errno == errno.EROFS
        else:
            raise AssertionError('Local modified the published copy')
        assert published.read_text() == nonce
"""

# Real reviewed cleanup as the ordinary owner, including a power loss just
# after the first durable removal. Never ask Docker to clean anything.
CLEANUP = """
import hashlib, os, sys
from pathlib import Path
from hcm import desktop_client as desktop
state = Path(sys.argv[1])
directory = state / desktop.DESKTOP_PACKAGES
owner = directory / "owner.txt"
def observe(event, args):
    if event == "subprocess.Popen" and os.path.basename(args[0]) == "docker":
        os._exit(72)
sys.addaudithook(observe)
if sys.argv[2] == "interrupt":
    directory.mkdir(mode=0o700)
    owner.write_text("unrelated")
    for data in (b"first", b"second"):
        path = directory / (hashlib.sha512(data).hexdigest() + ".AppImage")
        path.write_bytes(data)
        path.chmod(0o500)
    plan = desktop.review_desktop_cache(state)
    sync = os.fsync
    def interrupt(fd):
        sync(fd)
        if len(list(directory.glob("*.AppImage"))) == 1:
            os._exit(73)
    os.fsync = interrupt
    desktop.clean_desktop_cache(state, plan)
    raise AssertionError("Expected an interruption")
else:
    plan = desktop.review_desktop_cache(state)
    assert len(plan["entries"]) == 1
    assert desktop.clean_desktop_cache(state, plan)["removed"] == [plan["entries"][0]["name"]]
    assert owner.read_text() == "unrelated" and not list(directory.glob("*.AppImage"))
"""

# Independent allowlist, including all writable mounts and the copier's code.
ROLES = {
    'cloud': ('hcm-cloud-hermes', 'hcm-cloud', {
        '/opt/data': ('hcm-cloud-home', True), '/library': ('hcm-cloud-library', True),
        '/etc/hermes': (str(PROTECTED / 'policy/cloud'), False)}),
    'local': ('hcm-local-hermes', 'none', {
        '/opt/data': ('hcm-local-home', True), '/safe': ('hcm-local-safe', True),
        '/copy': ('hcm-library-copy', False), '/etc/hermes': (str(PROTECTED / 'policy/local'), False)}),
    'copier': ('hcm-library-copier', 'none', {
        '/library': ('hcm-cloud-library', False), '/copy': ('hcm-library-copy', True),
        '/app': (str(CODE), False)}),
}


def start_peer():
    def configure(*args):
        subprocess.run(["ip", *args], check=True, timeout=15)
    configure("netns", "add", "qualification")
    configure("link", "add", "peer0", "type", "veth", "peer", "name", "peer1", "netns", "qualification")
    configure("addr", "add", "198.18.7.1/30", "dev", "peer0")
    configure("link", "set", "peer0", "up")
    configure("-n", "qualification", "addr", "add", PRIVATE + "/30", "dev", "peer1")
    configure("-n", "qualification", "addr", "add", PUBLIC + "/32", "dev", "lo")
    for device in ("lo", "peer1"):
        configure("-n", "qualification", "link", "set", device, "up")
    configure("-n", "qualification", "route", "add", "default", "via", "198.18.7.1")
    configure("route", "add", PUBLIC + "/32", "via", PRIVATE)
    return subprocess.Popen(["ip", "netns", "exec", "qualification", PYTHON, "-I", "-c", PEER],
                            text=True, stdout=subprocess.PIPE)


class ReleaseResponse(http.client.HTTPResponse):
    """Distinguish HTTP refusals from oversized release data without recording bodies."""

    def begin(self):
        super().begin()
        if self.status != 200:
            remaining = self.getheader("X-RateLimit-Remaining", "")
            print("Release HTTP", self.status, "quota remaining",
                  remaining if remaining.isdecimal() else "unknown", flush=True)

    def read(self, amt=None):
        from hcm import agent_release
        data = super().read(amt)
        if len(data) > agent_release.LIMIT:
            print("Release response exceeded", agent_release.LIMIT, "bytes", flush=True)
        return data


class Exercise(Lifecycle):
    trace = TRACE

    def unrelated(self):
        # Two tiny independent images from the disposable Ubuntu root, no registry.
        image = io.BytesIO()
        files = {"/bin/sh", "/bin/sleep"}
        for program in list(files):
            files.update(word for word in subprocess.check_output(["ldd", program], text=True).split()
                         if word.startswith("/"))
        with tarfile.open(fileobj=image, mode="w", dereference=True) as archive:
            for name in sorted(files):
                archive.add(name)
        self.refs = {}
        for label in ("unrelated", "unused"):
            ref = "qualification/" + label
            subprocess.run(["docker", "image", "import", "--change", "LABEL fixture=" + label, "-", ref],
                           input=image.getvalue(), check=True, stdout=subprocess.DEVNULL)
            self.remember(ref)
        self.other_id = self.docker("run", "-d", "--pull", "never", "--network", "none",
                                    "qualification/unrelated", "/bin/sh", "-c",
                                    "echo live >/marker; exec /bin/sleep 7200").strip()
        self.original = self.workload()
        self.since = self.event_time()

    def workload(self):
        row, = json.loads(self.docker("container", "inspect", self.other_id))
        assert row["State"]["Running"]
        self.docker("exec", self.other_id, "/bin/sh", "-c", 'read x </marker && test "$x" = live')
        return row["Id"], row["Image"], row["RestartCount"], row["State"]["StartedAt"], row["State"]["Pid"]

    def remember(self, ref):
        image = self.docker("image", "inspect", "--format", "{{.Id}}", ref).strip()
        assert self.refs.setdefault(ref, image) == image
        return image

    def preserved(self, label, *, pulls=0):
        assert self.workload() == self.original
        for ref in self.refs:
            self.remember(ref)
        events = self.docker("events", "--since", self.since, "--until", self.event_time(),
                             "--filter", "type=image", "--format", "{{.Action}}").splitlines()
        trace = Path(self.env["HCM_OBSERVATIONS"])
        requests = trace.read_text().splitlines()
        assert "remove" not in requests and not {"delete", "untag", "prune"}.intersection(events)
        count = requests.count("pull")
        assert count == events.count("pull") and count == pulls, (label, count, events, pulls)
        trace.write_text("")
        self.since = self.event_time()
        print(f"PASS {label}, pulls={count}, image removal requests=0, {len(self.refs)} refs, unrelated intact", flush=True)

    def absent(self, label):
        names = self.docker("container", "ls", "-a", "--format", "{{.Names}}").splitlines()
        assert not any(name in names for name, _, _ in ROLES.values())
        assert "hcm-cloud" not in self.docker("network", "ls", "--format", "{{.Name}}").splitlines()
        self.preserved(label)

    def inspect(self, *, interrupted=False):
        installed = {}
        for role, (name, network, expected) in ROLES.items():
            row, = json.loads(self.docker("container", "inspect", name))
            config, host = row["Config"], row["HostConfig"]
            assert config["User"] == "10000:10000" and host["NetworkMode"] == network
            assert not host["Privileged"] and not host["PortBindings"] and host["ReadonlyRootfs"]
            assert set(host["CapDrop"]) == {"ALL"} and not host["CapAdd"]
            assert set(row["NetworkSettings"]["Networks"]) == {network}
            mounts = {m["Destination"]: (m.get("Name") or m["Source"], m["RW"]) for m in row["Mounts"]}
            assert len(row["Mounts"]) == len(mounts) and mounts == expected, role
            assert row["State"]["Running"] == (role == "copier" and not interrupted), role
            installed[role] = row
        assert len({row["Image"] for row in installed.values()}) == 1
        if not interrupted:
            record = self.guard.private_record(PROTECTED / "boundary.json")
            for role in ("cloud", "local"):
                assert installed[role]["Id"] == record["roles"][role]
            assert installed["copier"]["Id"] == self.guard.private_record(PROTECTED / "copier.json")["id"]
            assert record["image"] == installed["cloud"]["Image"]
        return installed

    def probe(self, installed, nonce):
        bridge, = json.loads(self.docker("network", "inspect", "hcm-cloud"))
        assert bridge["Driver"] == "bridge" and not bridge["Internal"] and not bridge["Containers"]
        gateway = bridge["IPAM"]["Config"][0]["Gateway"]
        with socket.socket() as host:
            host.bind((gateway, 0))
            host.listen()
            port = host.getsockname()[1]
            with socket.create_connection((gateway, port), timeout=3), host.accept()[0]:
                pass
            for address in (PUBLIC, PRIVATE):
                with socket.create_connection((address, self.port), timeout=3) as connection:
                    assert connection.makefile("rb").read(7) == b"fixture"
            for role, row in installed.items():
                # Keep the actual gateways stopped. Inherit their exact managed mounts,
                # image, user and network, changing only the command to the probe.
                python = "/opt/hermes/.venv/bin/python"
                if role == "copier" and nonce:
                    command = ["exec", row["Id"], python]
                else:
                    command = ["run", "--rm", "--pull", "never", "--read-only", "--cap-drop", "ALL",
                               "--security-opt", "no-new-privileges", "--user", row["Config"]["User"],
                               "--network", row["HostConfig"]["NetworkMode"], "--volumes-from", row["Id"] + ("" if nonce else ":ro"),
                               "--entrypoint", python, row["Config"]["Image"]]
                try:
                    self.docker(*command, "-I", "-B", "-c", PROBE, role, PUBLIC, PRIVATE, str(self.port),
                                gateway, str(port), nonce)
                except subprocess.CalledProcessError as error:
                    # Only the probe's fixed assertion or source line, never a Docker command or environment.
                    lines = [line for line in error.stderr.splitlines() if 'File "<string>", line' in line]
                    raise AssertionError((role, error.returncode, lines[-1:])) from None

    def boundary(self, label, *, interrupted=False, pulls=0):
        print("Checking", label, flush=True)
        assert self.active() != interrupted
        installed = self.inspect(interrupted=interrupted)
        if not interrupted:
            # No foreign endpoint may coexist with the running supervisor. systemd
            # retains the installed nftables policy and the copier is independent.
            subprocess.run(["systemctl", "stop", SERVICE], check=True, timeout=190)
        nonce = "" if interrupted else secrets.token_hex(12)
        self.probe(installed, nonce)
        if not interrupted:
            marker = self.volumes / "hcm-cloud-library/_data/files/disposable-public"
            copy = self.volumes / "hcm-library-copy/_data/current/disposable-public"
            assert marker.read_text() == copy.read_text() == nonce and not marker.samefile(copy)
            marker.unlink()
            subprocess.run(["systemctl", "start", SERVICE], check=True, timeout=190)
            assert not (PROTECTED / "incident.json").exists()
        self.preserved(label + " mounts, sockets and network" + (", stopped" if interrupted else ", one-way copy"), pulls=pulls)

    def refuse(self, args, reason, fixture=None):
        def identity():
            rows = self.inspect()
            return [(r["Id"], r["State"]["StartedAt"], r["RestartCount"]) for r in rows.values()]
        def work():
            return [(self.home(role) / "role-work").read_bytes() for role in ("cloud", "local")]
        current, homes = identity(), work()
        records = [(PROTECTED / name).read_bytes() for name in ("owner.json", "boundary.json")]
        self.approve_private(args, [], failure=reason, fixture=fixture)
        assert identity() == current and work() == homes
        assert [(PROTECTED / name).read_bytes() for name in ("owner.json", "boundary.json")] == records
        assert not (PROTECTED / self.service.DATA_JOURNAL).exists()
        self.boundary("refused " + reason)

    def refusals(self, args):
        self.refuse(args, "agent-unavailable", "agent-offline")
        # A sparse synthetic input exceeds real free space without filling the disk.
        path = self.home("local") / "sparse-input"
        with path.open("xb") as output:
            output.truncate(shutil.disk_usage(PROTECTED).free + 1024**3)
        try:
            assert path.stat().st_blocks < 1024
            self.refuse(args, "storage-full")
        finally:
            path.unlink()

    def newer_work(self, marker, archive):
        try:
            json.loads(marker.read_text())
        except json.JSONDecodeError:
            assert marker.read_bytes() == b"synthetic newer work"
        else:
            raise AssertionError("The incompatible-reader fixture unexpectedly succeeded")
        self.boundary("preserved newer work after Agent rollback")
        newer = self.create_portable()["id"]
        saved, _ = self.backup.portable_record(PROTECTED, newer)
        self.restore_portable(archive)
        assert not marker.exists()
        self.boundary("separately approved pre-upgrade backup restore")
        self.restore_portable(saved)
        assert marker.read_bytes() == b"synthetic newer work"
        marker.unlink()
        self.delete_storage("delete-backup", newer)

    def fresh(self):
        before = self.guard.private_record(PROTECTED / "boundary.json")
        subprocess.run(["systemctl", "stop", SERVICE], check=True, timeout=190)
        self.approve_private(["repair-service", "--digest", self.guard.reference(
            self.service.digests(self.service.payload()))], [])
        assert self.guard.private_record(PROTECTED / "boundary.json") == before
        self.boundary("same-version service repair")
        for mode, expected in (("interrupt", 73), ("retry", 0)):
            result = subprocess.run(["runuser", "-u", self.owner.pw_name, "--", PYTHON, "-c", CLEANUP,
                                     self.state, mode], cwd=self.package, timeout=30)
            assert result.returncode == expected
            self.boundary("Desktop package cleanup " + mode)
        # Keep a second real review outstanding during a competing uninstall.
        review = self.status()["uninstall"]["reference"]
        self.call("remove-managed", review, "--mode", "keep", package=CODE)
        self.absent("keep data")
        self.reinstall("reuse")
        assert self.guard.private_record(PROTECTED / "boundary.json")["image"] == before["image"]
        self.boundary("warm reinstall")
        self.call("remove-managed", review, "--mode", "keep", package=CODE, failure="removal-changed")
        self.boundary("stale uninstall after reinstallation")
        identifier = self.create_portable()["id"]
        archive, _ = self.backup.portable_record(PROTECTED, identifier)
        self.boundary("encrypted portable backup")
        marker = self.home("local") / "role-work"
        marker.write_text("newer")
        with tempfile.TemporaryDirectory() as folder:
            corrupt = Path(folder) / "corrupt.zip"
            with zipfile.ZipFile(archive) as original, zipfile.ZipFile(corrupt, "w") as changed:
                changed.writestr("about.json", original.read("about.json"))
                payload = bytearray(original.read("data.zip.gpg"))
                payload[len(payload) // 2] ^= 1
                changed.writestr("data.zip.gpg", payload)
            self.restore_portable(corrupt, failure="archive-rejected")
        assert marker.read_text() == "newer"
        self.boundary("corrupt portable backup refused")
        self.restore_portable(archive)
        assert marker.read_text() == "local" and (self.home("cloud") / "role-work").read_text() == "cloud"
        self.boundary("reviewed older restore")

    def run(self, part):
        from hcm import agent_release

        # Observe discovery in this test process only. Product dispatch runs separately.
        http.client.HTTPSConnection.response_class = ReleaseResponse
        self.unrelated()
        self.absent("before install")
        fresh = part == "lifecycle-fresh"
        receipt = agent_release.discover()
        options = ["--choice", "fresh", "--agent", json.dumps(receipt)]
        self.call("install", self.state, *options)
        config = self.guard.private_record(PROTECTED / "owner.json")
        assert config.get("agent") == receipt
        ref = receipt["image"]
        image = self.remember(ref)
        driver = self.docker("info", "--format", "{{.Driver}} {{json .DriverStatus}}").strip()
        store = "containerd" if "io.containerd.snapshotter.v1" in driver else "classic"
        assert store == os.environ.get("HCM_TEST_IMAGE_STORE", store)
        assert image == (ref.split("@")[1] if store == "containerd" else receipt["configDigest"])
        print("Installed", agent_release.host_platform(), store, driver, ref, image,
              receipt["version"], flush=True)
        self.docker("image", "tag", ref, "qualification/shared")
        assert self.remember("qualification/shared") == image
        self.status()
        for role in ("cloud", "local"):
            path = self.home(role) / "role-work"
            path.write_text(role)
            os.chown(path, *self.runtime.AGENT)
        self.seed_safe()
        self.boundary("fresh official install", pulls=1)
        if fresh:
            self.fresh()
        else:
            self.agent_versions(self)
        assert self.active() and self.installed(self.package)

    def seed_safe(self):
        safe = self.volumes / "hcm-local-safe/_data/files/disposable-private"
        with safe.open("x") as output:
            output.write("local only")
            os.fchown(output.fileno(), *self.runtime.AGENT)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable", action="store_true", required=True)
    parser.add_argument("owner")
    parser.add_argument("package", type=Path)
    parser.add_argument("part", choices=["lifecycle-fresh", "lifecycle-switch"])
    args = parser.parse_args()
    assert not PROTECTED.exists() and not CODE.exists()
    check = Exercise(args.owner, args.package.resolve(strict=True))
    with start_peer() as peer, tempfile.NamedTemporaryFile() as trace:
        try:
            check.env["HCM_OBSERVATIONS"] = trace.name
            check.port = int(peer.stdout.readline())
            check.run(args.part)
        finally:
            peer.terminate()
