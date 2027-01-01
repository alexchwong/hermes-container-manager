"""Read a bounded public summary and protect portable backup bytes with GnuPG."""

from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
from zipfile import BadZipFile, ZIP_STORED, ZipFile


GPG = "/usr/bin/gpg"
GPGCONF = "/usr/bin/gpgconf"
GPG_AGENT = "/usr/bin/gpg-agent"
FORMAT = 4
SUMMARY_LIMIT = 64 * 1024
SUMMARY_NAME = "about.json"
PAYLOAD_NAME = "data.zip.gpg"
KEY_NAME = "backup-key.json"
AREAS = ("cloud-home", "local-home", "library", "safe")
ROLES = ("cloud", "local")
RETURN_CHANGES = ["schedules paused", "hooks and plugins inactive", "private settings removed"]
PROVIDERS = {"OpenRouter", "OpenAI Codex", "Ollama", "Custom provider"}


class BackupKeyError(ValueError):
    """A backup needs its original owner key."""


def unique_fields(items):
    value = dict(items)
    if len(value) != len(items):
        raise ValueError("A backup record has duplicate fields. Choose the original backup again.")
    return value


def key_path(home):
    return home / ".config/hermes-config-manager" / KEY_NAME


def summary_record(state, identifier):
    from hcm.confinement import private_text

    if not isinstance(identifier, str) or not re.fullmatch(r"[a-f0-9]{32}", identifier):
        raise ValueError("Choose a saved HCM backup.")
    path = state / "backup-summaries" / (identifier + ".json")
    try:
        record = json.loads(private_text(path, SUMMARY_LIMIT + 1024), object_pairs_hook=unique_fields)
        summary = validate_summary(record["summary"])
        if summary["id"] != identifier or not re.fullmatch(r"[a-f0-9]{64}", record["digest"]):
            raise ValueError("Unexpected backup summary record.")
        return record
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        raise ValueError("The backup summary is unavailable. Use Check storage and review the backup again.") from None


def decode_key(raw):
    if not 0 < len(raw) <= 1024:
        raise ValueError("Unrecognised backup key length.")
    value = json.loads(raw, object_pairs_hook=unique_fields)
    if (not isinstance(value, dict) or set(value) != {"format", "id", "key"}
            or type(value["format"]) is not int or value["format"] != 1
            or not isinstance(value["id"], str) or not re.fullmatch(r"[a-f0-9]{32}", value["id"])
            or not isinstance(value["key"], str) or not re.fullmatch(r"[a-f0-9]{64}", value["key"])):
        raise ValueError("Unrecognised backup key format.")
    return value


def read_key(path, owner):
    try:
        if not path.is_absolute() or ".." in path.parts:
            raise ValueError("Expected an absolute backup key path.")
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        parent = os.open(path.anchor, flags)
        try:
            for part in path.parts[1:-1]:
                child = os.open(part, flags, dir_fd=parent)
                os.close(parent)
                parent = child
            fd = os.open(path.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
        finally:
            os.close(parent)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner or info.st_nlink != 1
                    or stat.S_IMODE(info.st_mode) != 0o600):
                raise ValueError("Unexpected backup key ownership or permissions.")
            raw = source.read(1025)
            if len(raw) != info.st_size:
                raise ValueError("The backup key changed while reading.")
            return decode_key(raw)
    except FileNotFoundError:
        raise
    except (OSError, TypeError, ValueError, RecursionError):
        raise BackupKeyError("Select the original backup key file. It must be owned by you and readable only by you.") from None


def read_key_selection(state, nonce, home, owner):
    if nonce is None:
        return None
    if not re.fullmatch(r"[a-f0-9]{32}", nonce) or not state.is_relative_to(home) or state.resolve(strict=True) != state:
        raise BackupKeyError("Review the backup again from the original owner account.")
    parent = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        directory = os.fstat(parent)
        if directory.st_uid != owner or stat.S_IMODE(directory.st_mode) != 0o700:
            raise BackupKeyError("Check the ownership and permissions of HCM's private state folder.")
        try:
            fd = os.open(f"backup-key-{nonce}.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner
                    or stat.S_IMODE(info.st_mode) != 0o600 or not 0 < info.st_size <= 8192):
                raise BackupKeyError("The selected key reference changed. Review the backup again.")
            path = json.loads(source.read(info.st_size + 1))
    finally:
        os.close(parent)
    if not isinstance(path, str):
        raise BackupKeyError("The selected key reference is invalid. Review the backup again.")
    return read_key(Path(path), owner)


def ensure_key(home):
    path = key_path(home)
    owner = os.getuid()
    try:
        return read_key(path, owner)
    except FileNotFoundError:
        pass
    parent = path.parent
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if parent.resolve(strict=True) != parent or info.st_uid != owner or info.st_mode & 0o077:
            raise BackupKeyError("Verify the ownership and permissions of your private HCM configuration folder.")
        key_fd = os.open(".", os.O_TMPFILE | os.O_RDWR | os.O_CLOEXEC, 0o600, dir_fd=fd)
        with os.fdopen(key_fd, "wb") as staged:
            os.fchmod(key_fd, 0o600)
            staged.write(json.dumps({"format": 1, "id": secrets.token_hex(16), "key": secrets.token_hex(32)}).encode())
            staged.flush()
            os.fsync(key_fd)
            try:
                os.link(f"/proc/self/fd/{key_fd}", KEY_NAME, dst_dir_fd=fd, follow_symlinks=True)
            except FileExistsError:
                pass
            os.fsync(fd)
    finally:
        os.close(fd)
    return read_key(path, owner)


def validate_summary(value):
    def text(item, limit):
        return isinstance(item, str) and 0 < len(item) <= limit and item.isprintable()

    def fields(item, keys):
        return isinstance(item, dict) and item.keys() == set(keys)

    def count(item):
        return type(item) is int and 0 <= item < 2**63

    keys = ("format", "id", "created", "owner", "versions", "profiles", "areas", "excluded", "dropped",
            "returns", "signIns", "keyId")
    if (not fields(value, keys) or type(value["format"]) is not int or value["format"] != FORMAT
            or not text(value["id"], 32) or not re.fullmatch(r"[a-f0-9]{32}", value["id"])
            or not text(value["keyId"], 32) or not re.fullmatch(r"[a-f0-9]{32}", value["keyId"])
            or not count(value["created"]) or not text(value["owner"], 64)
            or not fields(value["versions"], ("hcm", "agent", "desktop"))
            or not all(item is None or text(item, 64) for item in value["versions"].values())
            or not fields(value["profiles"], ROLES) or not fields(value["areas"], AREAS)
            or not all(isinstance(names, list) and all(text(name, 128) for name in names)
                       for names in value["profiles"].values())
            or not all(count(size) for size in value["areas"].values())
            or not count(value["excluded"]) or not count(value["dropped"])
            or value["returns"] != RETURN_CHANGES or not isinstance(value["signIns"], list)
            or any(not isinstance(name, str) or name not in PROVIDERS for name in value["signIns"])):
        raise ValueError("The backup summary is unsupported or damaged. Choose the original backup again.")
    return value


def summary_bytes(value):
    encoded = json.dumps(validate_summary(value), sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode()
    if len(encoded) > SUMMARY_LIMIT:
        raise ValueError("The backup summary is too large. Review the number of profiles before retrying.")
    return encoded


@contextmanager
def open_envelope(source):
    from hcm.managed_backup import bounded_zip

    try:
        with bounded_zip(source, 2) as archive:
            entries = archive.infolist()
            if (len(entries) != 2 or {item.filename for item in entries} != {SUMMARY_NAME, PAYLOAD_NAME}
                    or any(item.filename != item.orig_filename or item.compress_type != ZIP_STORED
                           or item.flag_bits & 1 or item.file_size != item.compress_size or not item.file_size
                           or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG) for item in entries)
                    or archive.getinfo(SUMMARY_NAME).file_size > SUMMARY_LIMIT):
                raise ValueError("Choose a current HCM backup with a readable summary and encrypted contents.")
            value = json.loads(archive.read(SUMMARY_NAME), object_pairs_hook=unique_fields)
            yield archive, validate_summary(value)
    except (BadZipFile, EOFError, RecursionError, OverflowError):
        raise ValueError("The HCM backup is damaged. Choose the original backup again.") from None


def read_summary(source):
    with open_envelope(source) as (_, value):
        return value


def saved_summaries(state):
    directory = state / "backup-summaries"
    try:
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            return []
    except OSError:
        return []
    summaries = []
    for path in directory.glob("*.json"):
        try:
            summaries.append(summary_record(state, path.stem)["summary"])
        except ValueError:
            continue
    return sorted(summaries, key=lambda summary: (summary["created"], summary["id"]), reverse=True)


def require_gpg():
    if not all(os.access(binary, os.X_OK) for binary in (GPG, GPG_AGENT, GPGCONF)):
        raise ValueError("Install the Ubuntu gnupg package before backing up or restoring data.")


AGENT_BOOTSTRAP = """
import ctypes, os, signal, sys
descriptor, parent, binary, home = sys.argv[1:]
# Keep the supervised agent a child and stop it if the backup process exits abruptly.
if ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0) or os.getppid() != int(parent):
    raise SystemExit(1)
os.dup2(int(descriptor), 3, inheritable=True)
os.environ.update(LISTEN_PID=str(os.getpid()), LISTEN_FDS="1", LISTEN_FDNAMES="std")
os.execv(binary, [binary, "--homedir", home, "--no-options", "--supervised"])
"""


@contextmanager
def private_agent(home):
    # GnuPG may use a per-home directory under /run/user instead of the home itself.
    raw = subprocess.check_output([GPGCONF, "--homedir", home, "--null", "--list-dirs", "agent-socket"],
                                  stderr=subprocess.DEVNULL, timeout=10, env={"LANG": "C"})
    path = Path(os.fsdecode(raw.removesuffix(b"\0")))
    if not path.is_absolute() or path.name != "S.gpg-agent":
        raise ValueError("Check the Ubuntu gnupg installation before retrying the backup.")
    with ExitStack() as cleanup, socket.socket(socket.AF_UNIX) as listener:
        listener.bind(os.fspath(path))
        if path.parent != Path(home):
            cleanup.callback(path.parent.rmdir)
            cleanup.callback(path.unlink, missing_ok=True)
        listener.listen()
        fd = listener.fileno()
        with subprocess.Popen([sys.executable, "-I", "-c", AGENT_BOOTSTRAP, str(fd), str(os.getpid()), GPG_AGENT, home],
                              pass_fds=(fd,), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, env={"LANG": "C"}) as process:
            try:
                yield
            finally:
                if process.poll() is None:
                    process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=10)


def transform(source, destination, key, scratch, *, encrypt, max_output=0):
    require_gpg()
    with tempfile.TemporaryDirectory(dir=scratch) as home, private_agent(home):
        read_fd, write_fd = os.pipe()
        try:
            with os.fdopen(write_fd, "wb") as passphrase:
                passphrase.write(key["key"].encode("ascii") + b"\n")
            args = [GPG, "--homedir", home, "--no-options", "--batch", "--no-tty", "--no-autostart",
                    "--no-symkey-cache", "--pinentry-mode", "loopback", "--passphrase-fd", str(read_fd),
                    "--output", "-"]
            if encrypt:
                args.extend(["--cipher-algo", "AES256", "--compress-algo", "none", "--symmetric"])
            else:
                args.extend(["--max-output", str(max_output), "--decrypt"])
            source.seek(0)
            source.flush()
            os.lseek(source.fileno(), 0, os.SEEK_SET)
            result = subprocess.run(args, stdin=source, stdout=destination, stderr=subprocess.DEVNULL,
                                    pass_fds=(read_fd,), timeout=7200, env={"LANG": "C"})
            if result.returncode:
                from hcm.managed_backup import rejected

                message = "The backup contents could not be verified. Use the matching key and check available storage."
                if not encrypt:
                    raise rejected(message)
                raise ValueError(message)
            destination.seek(0)
        finally:
            os.close(read_fd)


def pack(output, plaintext, summary, key, scratch):
    with tempfile.TemporaryFile(dir=scratch) as encrypted:
        transform(plaintext, encrypted, key, scratch, encrypt=True)
        with ZipFile(output, "w", compression=ZIP_STORED) as archive:
            archive.writestr(SUMMARY_NAME, summary_bytes(summary))
            with archive.open(PAYLOAD_NAME, "w", force_zip64=True) as member:
                shutil.copyfileobj(encrypted, member, 1024 * 1024)


@contextmanager
def unpack(source, scratch, key, *, reviewed=None):
    with open_envelope(source) as (archive, summary):
        if key["id"] != summary["keyId"]:
            raise BackupKeyError("Choose the original key file for this backup.")
        if reviewed is not None and reviewed != summary:
            raise ValueError("The backup summary changed after review. Review the backup again.")
        with tempfile.TemporaryFile(dir=scratch) as encrypted, tempfile.TemporaryFile(dir=scratch) as plaintext:
            from hcm.managed_backup import require_space

            size = archive.getinfo(PAYLOAD_NAME).file_size
            require_space([(scratch, size * 2)])
            with archive.open(PAYLOAD_NAME) as member:
                shutil.copyfileobj(member, encrypted, 1024 * 1024)
            encrypted.flush()
            transform(encrypted, plaintext, key, scratch, encrypt=False, max_output=size)
            yield plaintext, summary
