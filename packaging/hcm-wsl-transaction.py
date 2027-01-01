"""Ordinary-owner WSL deployment worker, bundled with the stable Linux guard."""
import hashlib
import io
import json
import pwd
import re
import shutil
import tarfile
from contextlib import ExitStack


MAX_ARCHIVE = 64 * 1024**2
MARKER = TRANSACTION
RECEIPT = "wsl-pair.json"
REMOVAL = "wsl-pair-removal.json"
REPAIR = "Restore access to the owning Ubuntu WSL2 distribution and use the matching verified Windows installer."


class WorkerRefused(GuardRefused):
    def __init__(self, message, reason):
        super().__init__(message)
        self.reason = reason


def respond(status, **fields):
    print(json.dumps({"status": status, **fields}), flush=True)


def request():
    raw = sys.stdin.buffer.readline(8193)
    if not raw.endswith(b"\n") or len(raw) > 8192:
        raise GuardRefused(REPAIR)
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise GuardRefused(REPAIR)
    return value


def read_private(root, name):
    with directory_handle(root, os.getuid()) as parent:
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                    or stat.S_IMODE(info.st_mode) != 0o600 or not 0 < info.st_size <= 65536):
                raise GuardRefused(REPAIR)
            return json.loads(stream.read(65537))


def write_private(root, name, value):
    with directory_handle(root, os.getuid()) as parent:
        with tempfile.NamedTemporaryFile(dir=root, prefix=".pair-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(json.dumps(value, sort_keys=True).encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.replace(temporary.name, name, src_dir_fd=parent, dst_dir_fd=parent)
            os.fsync(parent)
        finally:
            temporary.unlink(missing_ok=True)


def create_parents(home, path):
    parent = home
    for name in path.relative_to(home).parts:
        with directory_handle(parent, os.getuid()) as descriptor:
            try:
                os.mkdir(name, mode=0o700, dir_fd=descriptor)
            except FileExistsError:
                pass
        parent /= name


def hold_existing_locks(state, held):
    if not os.path.lexists(state):
        return
    parent = held.enter_context(directory_handle(state, os.getuid()))
    for name in ("session.lock", "desktop-local.lock", "desktop-cloud.lock"):
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        except FileNotFoundError:
            continue
        held.callback(os.close, fd)
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise GuardRefused(REPAIR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise GuardBusy("Close the HCM launcher and both Hermes Desktop roles, then retry.") from None


def verify_backend(path, receipt):
    with directory_handle(path, os.getuid()):
        pass
    manifest = path / "backend-files.json"
    if manifest.is_symlink() or not manifest.is_file():
        raise GuardRefused(REPAIR)
    raw = manifest.read_bytes()
    if len(raw) > 262144 or hashlib.sha256(raw).hexdigest() != receipt["manifest"]:
        raise GuardRefused(REPAIR)
    files = json.loads(raw)
    observed = set()
    for parent, dirs, names in os.walk(path, followlinks=False):
        directory = Path(parent)
        if any((directory / name).is_symlink() for name in dirs):
            raise GuardRefused(REPAIR)
        for name in names:
            member = directory / name
            info = member.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_mode & 0o022:
                raise GuardRefused(REPAIR)
            observed.add(member.relative_to(path).as_posix())
    if observed != files.keys() | {"backend-files.json"}:
        raise GuardRefused(REPAIR)
    for name, digest in files.items():
        with (path / name).open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != digest:
                raise GuardRefused(REPAIR)
    if (path / "VERSION").read_text(encoding="ascii").strip() != receipt["version"]:
        raise GuardRefused(REPAIR)


def receive_backend(destination, size, checksum, receipt):
    if (type(size) is not int or not 0 < size <= MAX_ARCHIVE or not isinstance(checksum, str)
            or not re.fullmatch(r"[a-f0-9]{64}", checksum)):
        raise GuardRefused(REPAIR)
    archive = sys.stdin.buffer.read(size)
    if len(archive) != size or hashlib.sha256(archive).hexdigest() != checksum:
        raise GuardRefused(REPAIR)
    destination.mkdir(mode=0o700)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as bundle:
        for entry in bundle:
            path = Path(entry.name)
            if (path.is_absolute() or ".." in path.parts or not entry.isfile() or entry.mode not in (0o644, 0o755)):
                raise GuardRefused(REPAIR)
            target = destination / path
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with bundle.extractfile(entry) as source, target.open("xb") as output:
                shutil.copyfileobj(source, output)
                output.flush()
                os.fsync(output.fileno())
            target.chmod(entry.mode)
    verify_backend(destination, receipt)
    for directory, _, _ in os.walk(destination, topdown=False):
        with directory_handle(Path(directory), os.getuid()) as descriptor:
            os.fsync(descriptor)


def worker():
    owner = os.getuid()
    if not owner:
        raise WorkerRefused(REPAIR, "worker-owner")
    if "wsl2" not in os.uname().release.lower():
        raise WorkerRefused(REPAIR, "worker-platform")
    system = dict(line.rstrip().split("=", 1) for line in Path("/etc/os-release").read_text().splitlines() if "=" in line)
    command = request()
    operation, serial = command.get("operation"), command.get("serial")
    if operation not in {"install", "repair", "remove", "inspect"}:
        raise GuardRefused(REPAIR)
    version = system.get("VERSION_ID", "").strip('"')
    if (system.get("ID", "").strip('"') != "ubuntu" or
            operation != "remove" and (not re.fullmatch(r"[0-9]{2}\.[0-9]{2}", version)
                                       or tuple(map(int, version.split("."))) < (24, 4))):
        raise WorkerRefused("Choose Ubuntu 24.04 or later on WSL2.", "worker-platform")
    home = Path(pwd.getpwuid(owner).pw_dir)
    state = home / ".local/state"
    guard = state / "hcm-package"
    legacy = state / "hermes-config-manager"
    parent = home / ".local/share/hermes-container-manager"
    backend = parent / "backend"
    if operation != "remove" and not os.access("/usr/bin/openssl", os.X_OK):
        raise WorkerRefused("Install OpenSSL in the selected Ubuntu distribution before deploying HCM.", "worker-openssl")
    intended = command.get("intended")
    if operation != "remove" and (not isinstance(intended, dict) or set(intended) != {"version", "manifest"}
            or not re.fullmatch(r"[a-f0-9]{64}", intended["manifest"])
            or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-dev)?", intended["version"])):
        raise GuardRefused(REPAIR)
    if operation == "inspect":
        with package_guard(guard, owner, maintenance=False), ExitStack() as locks:
            hold_existing_locks(legacy, locks)
            if (owner != command.get("owner") or not intended or read_private(guard, RECEIPT) != intended
                    or os.path.lexists(guard / MARKER)):
                raise GuardRefused(REPAIR)
            verify_backend(backend, intended)
            for name in ("hcm-package-guard", "hcm-desktop-role", "hcm-managed-tools"):
                if (guard / name).read_bytes() != (backend / "packaging" / name).read_bytes():
                    raise GuardRefused(REPAIR)
            respond("verified")
        return
    if not isinstance(serial, str) or not re.fullmatch(r"[a-f0-9]{32}", serial):
        raise GuardRefused(REPAIR)
    transition = {"operation": operation, "serial": serial, "intended": intended}
    with ExitStack() as locks:
        known = os.path.lexists(guard)
        if known:
            locks.enter_context(package_guard(guard, owner, maintenance=True))
            previous = read_private(guard, RECEIPT)
            pending = read_private(guard, MARKER)
            if pending is not None and pending.get("transition") != transition:
                raise GuardRefused(REPAIR)
            if pending is not None:
                previous = pending["previous"]
            elif previous is None and operation == "remove":
                completed = read_private(guard, REMOVAL)
                if completed is not None and completed.get("transition") == transition:
                    pending = completed
                    previous = pending["previous"]
        else:
            previous = None
            pending = None
        hold_existing_locks(legacy, locks)
        prior = parent / f".previous-{serial}"
        staged = parent / f".incoming-{serial}"
        applied = pending is not None and pending.get("phase") == "applied"
        if applied:
            if operation == "remove":
                if os.path.lexists(backend):
                    raise GuardRefused(REPAIR)
            else:
                verify_backend(backend, intended)
        elif previous:
            if pending and os.path.lexists(prior):
                verify_backend(prior, previous)
                if os.path.lexists(backend):
                    verify_backend(backend, intended)
            else:
                verify_backend(backend, previous)
        elif os.path.lexists(backend):
            if not pending:
                raise GuardRefused(REPAIR)
            verify_backend(backend, intended)
        if command.get("finalizeOnly"):
            # The old first install had deployed everything before the host
            # registration failed. Never stage or execute its payload again.
            if (operation != "install" or not known or read_private(guard, RECEIPT) != intended
                    or (pending and (not applied or previous is not None))
                    or os.path.lexists(prior) or os.path.lexists(staged)):
                raise GuardRefused(REPAIR)
            verify_backend(backend, intended)
            respond("deployed", owner=owner, receipt=intended)
            if request() != {"phase": "release"}:
                return
            if pending:
                with directory_handle(guard, owner) as directory:
                    os.unlink(MARKER, dir_fd=directory)
                    os.fsync(directory)
            respond("complete")
            sys.stdin.buffer.read(1)
            return
        respond("ready", owner=owner, receipt=previous)
        if request() != {"phase": "arm"}:
            return
        if not known:
            create_parents(home, state)
            provision_guard(guard, owner)
            locks.enter_context(package_guard(guard, owner, maintenance=True))
        marker = {"transition": transition, "previous": previous, "phase": "applied" if applied else "armed"}
        write_private(guard, MARKER, marker)
        respond("armed")
        apply = request()
        if apply.get("phase") != "apply":
            return
        if operation != "remove" and applied:
            archive = sys.stdin.buffer.read(apply["size"])
            if len(archive) != apply["size"] or hashlib.sha256(archive).hexdigest() != apply["sha256"]:
                raise GuardRefused(REPAIR)
        elif operation != "remove":
            create_parents(home, parent)
            if not os.path.lexists(staged):
                with tempfile.TemporaryDirectory(dir=parent, prefix=".deploy-") as workspace:
                    candidate = Path(workspace) / "backend"
                    receive_backend(candidate, apply.get("size"), apply.get("sha256"), intended)
                    os.rename(candidate, staged)
                    with directory_handle(parent, owner) as directory:
                        os.fsync(directory)
            else:
                archive = sys.stdin.buffer.read(apply["size"])
                if hashlib.sha256(archive).hexdigest() != apply.get("sha256"):
                    raise GuardRefused(REPAIR)
                verify_backend(staged, intended)
            if not os.path.lexists(prior) and os.path.lexists(backend):
                os.rename(backend, prior)
            if not os.path.lexists(backend):
                os.rename(staged, backend)
            verify_backend(backend, intended)
            fixed = {name: name for name in ("hcm-package-guard", "hcm-desktop-role", "hcm-managed-tools")}
            fixed[f"managed-tools-v{intended['version']}.json"] = "managed-tools-sha256.json"
            for name, source in fixed.items():
                with tempfile.NamedTemporaryFile(dir=guard, prefix=".tool-", delete=False) as output:
                    private = Path(output.name)
                    os.fchmod(output.fileno(), 0o600 if name.endswith(".json") else 0o700)
                    output.write((backend / "packaging" / source).read_bytes())
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(private, guard / name)
            with directory_handle(parent, owner) as directory:
                os.fsync(directory)
            write_private(guard, RECEIPT, intended)
        elif os.path.lexists(backend):
            os.rename(backend, prior)
            with directory_handle(parent, owner) as directory:
                os.fsync(directory)
        marker["phase"] = "applied"
        write_private(guard, MARKER, marker)
        respond("applied")
        if request() != {"phase": "finish"}:
            return
        if os.path.lexists(prior):
            if previous:
                verify_backend(prior, previous)
            shutil.rmtree(prior)
        if os.path.lexists(staged):
            verify_backend(staged, intended)
            shutil.rmtree(staged)
        respond("finalized")
        if request() != {"phase": "release"}:
            return
        with directory_handle(guard, owner) as directory:
            if operation == "remove":
                write_private(guard, REMOVAL, marker)
                try:
                    os.unlink(RECEIPT, dir_fd=directory)
                except FileNotFoundError:
                    pass
            os.unlink(MARKER, dir_fd=directory)
            os.fsync(directory)
        respond("complete")
        sys.stdin.buffer.read(1)


if __name__ == "__main__":
    try:
        worker()
    except WorkerRefused as error:
        respond("refused", reason=error.reason)
        sys.exit(1)
    except GuardBusy:
        respond("refused", reason="worker-busy")
        sys.exit(1)
    except (GuardRefused, OSError, ValueError, TypeError, KeyError, tarfile.TarError):
        respond("refused", reason="worker-validation")
        sys.exit(1)
