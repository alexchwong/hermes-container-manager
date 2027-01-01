"""Descriptor-safe inputs selected by the installed desktop host."""
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import hmac
import os
from pathlib import Path
import re
import stat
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
                    or owner_only and (info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_mode & 0o077)):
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

    @contextmanager
    def open(self):
        if self.spool is not None:
            self.spool.seek(0)
            yield self.spool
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


def streamed_input(consumer, name, length, body, state, required_space=0):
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
        if not hmac.compare_digest(proof, digest.hexdigest().encode("ascii") + b"\n") or body.read(1):
            raise ValueError("The transferred bytes did not match the selected file.")
        spool.flush()
        os.fsync(spool.fileno())
        if os.fstat(spool.fileno()).st_size != size:
            raise ValueError("The staged bytes did not match the selected length.")
        return SelectedInput(consumer, name, size, time.monotonic() + SELECTION_LIFETIME, spool=spool)
    except BaseException:
        spool.close()
        raise
