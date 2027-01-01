"""Maintainer script body, bundled with the stable guard by build-deb.py."""
import hashlib
import json
import re


ROOT = Path("/usr/lib/hermes-container-manager")
STATE = Path("/var/lib/hcm-package")
REFUSAL = "pre-change-refusal.json"
FIXED = ("hcm-package-guard", "hcm-desktop-role", "hcm-managed-tools")
REPAIR = ("Finish the package transaction with sudo dpkg --configure hermes-container-manager. "
          "If the package requires reinstallation, use the matching verified Ubuntu DEB.")


def record_read(name):
    with directory_handle(STATE, 0) as parent:
        try:
            descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        except FileNotFoundError:
            return None
        with os.fdopen(descriptor, "rb") as source:
            info = os.fstat(source.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid or info.st_nlink != 1
                    or stat.S_IMODE(info.st_mode) != 0o600 or not 0 < info.st_size <= 4096):
                raise GuardRefused(REPAIR)
            result = json.loads(source.read(4097))
    if not isinstance(result, dict):
        raise GuardRefused(REPAIR)
    return result


def record_write(name, value):
    with directory_handle(STATE, 0) as parent:
        with tempfile.NamedTemporaryFile(dir=STATE, prefix=".hcm-transaction-", delete=False) as output:
            path = Path(output.name)
            output.write(json.dumps(value, sort_keys=True).encode("utf-8") + b"\n")
            output.flush()
            os.fsync(output.fileno())
        try:
            os.replace(path.name, name, src_dir_fd=parent, dst_dir_fd=parent)
            os.fsync(parent)
        finally:
            path.unlink(missing_ok=True)


def clear_transaction():
    with directory_handle(STATE, 0) as parent:
        os.unlink(TRANSACTION, dir_fd=parent)
        os.fsync(parent)


def caller():
    pid = os.getppid()
    record = Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()
    return [pid, record[19]]


def payload_bytes(path, mode):
    with directory_handle(path.parent, 0) as parent:
        descriptor = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(descriptor, "rb") as file:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_uid or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != mode:
                raise GuardRefused(REPAIR)
            return hashlib.file_digest(file, "sha256").hexdigest()


def validate_payload():
    path = ROOT / "package-files.json"
    if payload_bytes(path, 0o644) != PAYLOAD_SHA256:
        raise GuardRefused(REPAIR)
    manifest = json.loads(path.read_bytes())
    for name, record in manifest.items():
        file = Path("/") / name
        if not (file.is_relative_to(ROOT) or file in (Path("/usr/bin/hermes-container-manager"),
                                                      Path("/etc/apparmor.d/hcm-electron"))):
            continue
        try:
            matches = payload_bytes(file, record["mode"]) == record["sha256"]
        except (GuardRefused, OSError):
            matches = False
        if not matches:
            raise GuardRefused(f"Could not verify the installed HCM file {file}. " + REPAIR)


def begin(kind, prior, target, *, fallback=False):
    try:
        with package_guard(STATE, 0, maintenance=True):
            current = record_read(TRANSACTION)
            expected = {"kind": kind, "from": prior, "to": target}
            if current is not None:
                if current != expected:
                    raise GuardRefused(REPAIR)
            elif fallback:
                raise GuardRefused("The previous HCM package preflight refused this upgrade. " + REPAIR)
            else:
                record_write(TRANSACTION, expected)
    except GuardBusy:
        if record_read(TRANSACTION) is None:
            record_write(REFUSAL, {"caller": caller(), "kind": kind, "from": prior, "to": target})
        raise


def install_fixed():
    package = ROOT / "backend/packaging"
    version = (ROOT / "VERSION").read_text().strip()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-dev)?", version):
        raise GuardRefused(REPAIR)
    files = [(package / filename, filename, 0o755) for filename in FIXED]
    files.append((package / "managed-tools-sha256.json", f"managed-tools-v{version}.json", 0o644))
    with directory_handle(STATE, 0) as parent:
        for source, filename, mode in files:
            with tempfile.NamedTemporaryFile(dir=STATE, prefix=".hcm-install-", delete=False) as output:
                temporary = Path(output.name)
                os.fchmod(output.fileno(), mode)
                output.write(source.read_bytes())
                output.flush()
                os.fsync(output.fileno())
            try:
                os.replace(temporary.name, filename, src_dir_fd=parent, dst_dir_fd=parent)
            finally:
                temporary.unlink(missing_ok=True)
        os.fsync(parent)
    apparmor = Path("/usr/sbin/apparmor_parser")
    if not apparmor.is_file():
        raise GuardRefused("Install Ubuntu AppArmor and configure this package again. " + REPAIR)
    subprocess.run([str(apparmor), "-r", "/etc/apparmor.d/hcm-electron"], check=True)


def configure(action):
    current = record_read(TRANSACTION)
    if action in {"abort-upgrade", "abort-remove"} and current is None:
        refusal = record_read(REFUSAL)
        expected = "upgrade" if action == "abort-upgrade" else "remove"
        if (refusal and refusal.get("caller") == caller() and refusal.get("kind") == expected
                and refusal.get("from") == PACKAGE_VERSION):
            return
        raise GuardRefused(REPAIR)
    with package_guard(STATE, 0, maintenance=True):
        current = record_read(TRANSACTION)
        if not current or current.get("to" if action == "configure" else "from") != PACKAGE_VERSION:
            raise GuardRefused(REPAIR)
        validate_payload()
        install_fixed()
        clear_transaction()


def maintainer():
    if os.getuid() != 0 or len(sys.argv) < 2:
        return 1
    stage = Path(sys.argv[0]).name.rsplit(".", 1)[-1]
    action, *versions = sys.argv[1:]
    try:
        if stage == "preinst" and action in ("install", "upgrade"):
            provision_guard(STATE, 0)
            prior = versions[0] if versions and versions[0] else None
            begin("upgrade" if prior else "install", prior, PACKAGE_VERSION)
        elif stage == "prerm" and action == "upgrade":
            begin("upgrade", PACKAGE_VERSION, versions[0])
        elif stage == "prerm" and action == "failed-upgrade":
            begin("upgrade", versions[0], PACKAGE_VERSION, fallback=True)
        elif stage == "prerm" and action == "remove":
            print("Managed Hermes remains. To remove it separately, use ~/.local/bin/hermes-managed-remove as the original Ubuntu owner.")
            begin("remove", PACKAGE_VERSION, None)
        elif stage == "postinst" and action in ("configure", "abort-upgrade", "abort-remove"):
            configure(action)
        elif stage == "postrm" and action in ("remove", "purge"):
            with package_guard(STATE, 0, maintenance=True):
                current = record_read(TRANSACTION)
                if current is None and action == "purge":
                    return 0
                if (current != {"kind": "remove", "from": PACKAGE_VERSION, "to": None} or
                        any(os.path.lexists(path) for path in (ROOT / "electron", ROOT / "desktop/main.cjs",
                                                               Path("/usr/bin/hermes-container-manager")))):
                    raise GuardRefused(REPAIR)
                if os.path.lexists(STATE / TRANSACTION):
                    clear_transaction()
    except (GuardRefused, OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError) as error:
        print(str(error) if isinstance(error, GuardRefused) else REPAIR, file=sys.stderr)
        return 1
    return 0
