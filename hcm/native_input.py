"""Descriptor-safe inputs selected by the installed desktop host."""
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import hmac
import os
from pathlib import Path
import re
import socket
import stat
import struct
import tempfile
import time

from hcm.publication import safe_name


LIMITS = {"appimage": 2 * 1024**3, "backup-key": 1024, "portable-zip": 2**63 - 1}
SELECTION_LIFETIME = 600


def input_length(raw, consumer):
    limit = LIMITS.get(consumer)
    if limit is None or not isinstance(raw, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", raw):
        raise ValueError("The selected file length is invalid.")
    length = int(raw)
    if length > limit:
        raise ValueError("The selected file exceeds the supported size.")
    return length


def file_identity(info):
    return [str(value) for value in (
        info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns
    )]


@contextmanager
def open_selected(path, size, identity, *, owner_only=False):
    if not isinstance(path, str) or len(path) > 4096 or '\0' in path:
        raise ValueError("Choose a regular file in the native picker.")
    selected = Path(path)
    if not selected.is_absolute() or str(selected) != path or ".." in selected.parts or not safe_name(selected.name):
        raise ValueError("Choose a regular file in the native picker.")
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    directory = os.open("/", directory_flags)
    try:
        for part in selected.parent.parts[1:]:
            child = os.open(part, directory_flags, dir_fd=directory)
            os.close(directory)
            directory = child
        descriptor = os.open(selected.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=directory)
        with os.fdopen(descriptor, "rb") as source:
            info = os.fstat(descriptor)
            if (not stat.S_ISREG(info.st_mode) or info.st_size != size or file_identity(info) != identity
                    or owner_only and (info.st_uid != os.getuid() or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600)):
                raise ValueError("The selected file changed or does not have the required privacy.")
            yield source
            end = os.fstat(descriptor)
            current = os.stat(selected.name, dir_fd=directory, follow_symlinks=False)
            if file_identity(end) != identity or file_identity(current) != identity:
                raise ValueError("The selected file changed while it was being read.")
    finally:
        os.close(directory)


@dataclass
class SelectedInput:
    consumer: str
    name: str
    size: int
    expires: float
    path: str | None = None
    identity: list | None = None
    spool: object = None
    review: str | None = None
    proof: str | None = None

    @contextmanager
    def open(self):
        if self.spool is not None:
            descriptor = os.open(f"/proc/self/fd/{self.spool.fileno()}", os.O_RDONLY | os.O_CLOEXEC)
            with os.fdopen(descriptor, "rb") as source:
                if not os.path.samestat(os.fstat(descriptor), os.fstat(self.spool.fileno())):
                    raise ValueError("The private staged input changed.")
                yield source
        else:
            with open_selected(self.path, self.size, self.identity, owner_only=self.consumer == "backup-key") as source:
                yield source

    def close(self):
        if self.spool is not None:
            self.spool.close()


def local_input(consumer, name, length, path, identity):
    size = input_length(length, consumer)
    if not isinstance(name, str) or not safe_name(name) or not isinstance(path, str) or name != Path(path).name:
        raise ValueError("Choose a valid file from the native picker.")
    if not isinstance(identity, list) or len(identity) != 6 or any(
            not isinstance(item, str) or not re.fullmatch(r"-?[0-9]{1,24}", item) for item in identity):
        raise ValueError("The selected file identity is invalid.")
    result = SelectedInput(consumer, name, size, time.monotonic() + SELECTION_LIFETIME, path, identity)
    with result.open():
        pass
    return result


def streamed_input(consumer, name, length, body, state, more, required_space=0):
    size = input_length(length, consumer)
    if not isinstance(name, str) or not safe_name(name):
        raise ValueError("Choose a valid file from the native picker.")
    directory = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(directory)
        space = os.fstatvfs(directory)
        if info.st_uid != os.getuid() or info.st_mode & 0o077 or space.f_bavail * space.f_frsize < size + required_space:
            raise ValueError("The private transfer directory or available space could not be verified.")
        spool = tempfile.TemporaryFile(dir=f"/proc/self/fd/{directory}")
    finally:
        os.close(directory)
    try:
        digest = sha256()
        remaining = size
        while remaining:
            part = body.read(min(remaining, 65536))
            if not part:
                raise ValueError("The selected file transfer ended early.")
            remaining -= len(part)
            digest.update(part)
            spool.write(part)
        proof = body.read(65)
        if not hmac.compare_digest(proof, digest.hexdigest().encode("ascii") + b"\n") or more():
            raise ValueError("The transferred bytes did not match the selected file.")
        spool.flush()
        os.fsync(spool.fileno())
        if os.fstat(spool.fileno()).st_size != size:
            raise ValueError("The staged bytes did not match the selected length.")
        return SelectedInput(consumer, name, size, time.monotonic() + SELECTION_LIFETIME, spool=spool)
    except BaseException:
        spool.close()
        raise


def portable_review(source):
    from hashlib import file_digest
    from hcm.backup_envelope import read_summary

    source.seek(0)
    summary = read_summary(source)
    source.seek(0)
    digest = file_digest(source, "sha256").hexdigest()
    source.seek(0)
    return {"summary": summary, "digest": digest}


def reviewed_key(source, key_id, proof=None):
    from hcm.backup_envelope import decode_key

    source.seek(0)
    value = source.read(1025)
    try:
        decoded = decode_key(value)
    except (ValueError, RecursionError):
        raise ValueError("Choose the original private backup key for the reviewed ZIP.") from None
    digest = sha256(value).hexdigest()
    if decoded["id"] != key_id or (proof and not hmac.compare_digest(digest, proof)):
        raise ValueError("The backup key does not match the reviewed selection.")
    return value, digest


def transfer_address(code):
    if not isinstance(code, str) or not re.fullmatch(r"[a-f0-9]{64}", code):
        raise ValueError("The private terminal transfer reference is invalid.")
    return f"\0hcm-transfer-{os.getuid()}-{code}"


def peer_owner(connection):
    _, uid, _ = struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    if uid != os.getuid():
        raise ValueError("The private terminal transfer service belongs to a different owner.")


@contextmanager
def transfer_listener(code):
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
        listener.bind(transfer_address(code))
        listener.listen(1)
        listener.settimeout(30)
        yield listener


def send_input(listener, source, key=None, proof=None):
    with listener.accept()[0] as connection:
        peer_owner(connection)
        data = b"portable-zip" if source else b"saved-zip"
        descriptors = [source.fileno()] if source else []
        if key is not None:
            data += b"+key:" + proof.encode("ascii")
            descriptors.append(key.fileno())
        written = socket.send_fds(connection, [data], descriptors) if descriptors else connection.send(data)
        if written != len(data):
            raise ValueError("The private portable ZIP transfer did not complete.")


def send_output(listener, destination):
    with listener.accept()[0] as connection:
        peer_owner(connection)
        if socket.send_fds(connection, [b"output"], [destination.fileno()]) != 6:
            raise ValueError("The private export destination could not be handed to the terminal.")


@contextmanager
def terminal_output(code):
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as connection:
        connection.settimeout(15)
        connection.connect(transfer_address(code))
        peer_owner(connection)
        message, descriptors, flags, _ = socket.recv_fds(connection, 16, 1, socket.MSG_CMSG_CLOEXEC)
    try:
        if message != b"output" or len(descriptors) != 1 or flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC):
            raise ValueError("The terminal did not receive the private output transfer.")
        with os.fdopen(descriptors.pop(), "r+b") as output:
            info = os.fstat(output.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 0 or
                    stat.S_IMODE(info.st_mode) != 0o600 or info.st_size != 0):
                raise ValueError("The terminal could not confirm a private export file.")
            yield output
    finally:
        for descriptor in descriptors:
            os.close(descriptor)


@contextmanager
def terminal_input(code):
    from contextlib import ExitStack

    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as connection:
        connection.settimeout(15)
        connection.connect(transfer_address(code))
        peer_owner(connection)
        message, descriptors, flags, _ = socket.recv_fds(connection, 128, 2, socket.MSG_CMSG_CLOEXEC)
    try:
        framed = re.fullmatch(b"(portable-zip|saved-zip)(?:\\+key:([a-f0-9]{64}))?", message)
        external = framed is not None and framed[1] == b"portable-zip"
        keyed = framed is not None and framed[2] is not None
        if (not framed or len(descriptors) != int(external) + int(keyed)
                or flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC)):
            raise ValueError("The private terminal did not receive the reviewed portable ZIP.")
        with ExitStack() as files:
            source = files.enter_context(os.fdopen(descriptors.pop(0), "rb")) if external else None
            key = files.enter_context(os.fdopen(descriptors.pop(0), "rb")) if keyed else None
            if source is not None and not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise ValueError("The private terminal did not receive an ordinary portable ZIP.")
            if key is not None:
                info = os.fstat(key.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600
                        or not 0 < info.st_size <= LIMITS["backup-key"]):
                    raise ValueError("The private terminal did not receive the reviewed backup key.")
            yield source, key, framed[2].decode("ascii") if keyed else None
    finally:
        for descriptor in descriptors:
            os.close(descriptor)
