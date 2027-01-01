"""Publish owner-selected output without replacing an existing file."""
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import tempfile
import threading

from hcm.confinement import private_pipe
from hcm.publication import atomic_rename, safe_name


class PublicationUncertain(OSError):
    """The requested name may exist, but the filesystem did not confirm publication."""


@dataclass
class PortableExport:
    reference: str
    record: Path
    file: object
    ready: threading.Event
    claimed: bool = False
    delivered: bool = False
    abandoned: bool = False

    @classmethod
    def stage(cls, reference, record, state, size):
        with open_parent(state / ".native-export") as (directory, info):
            if stat.S_IMODE(info.st_mode) != 0o700:
                raise ValueError("The export needs a private HCM state directory.")
            space = os.fstatvfs(directory)
            if space.f_bavail * space.f_frsize < size + 64 * 1024**2:
                raise ValueError("Free space for private ZIP staging before exporting.")
            stream = tempfile.TemporaryFile(dir=f"/proc/self/fd/{directory}")
        return cls(reference, record, stream, threading.Event())

    def close(self):
        self.file.close()


class CommittedInput:
    """Require the private caller to confirm the complete upstream response."""

    def __init__(self, stream, length):
        self.stream = stream
        self.remaining = length
        self.digest = sha256()

    def read(self, amount):
        if self.remaining:
            block = self.stream.read(min(self.remaining, amount))
            self.remaining -= len(block)
            self.digest.update(block)
            return block
        trailer = self.stream.readline(66)
        if trailer != self.digest.hexdigest().encode("ascii") + b"\n" or self.stream.read(1):
            raise ValueError("The private caller did not confirm a complete output.")
        return b""


@contextmanager
def open_parent(path):
    if not path.is_absolute() or ".." in path.parts or not safe_name(path.name):
        raise ValueError("Choose a new file in a normal local folder.")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    directory = os.open('/', flags)
    try:
        for part in path.parent.parts[1:]:
            child = os.open(part, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        info = os.fstat(directory)
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ValueError("Choose a folder owned by you that other accounts cannot change.")
        yield directory, info
    finally:
        os.close(directory)


def publish(path, source, size, parent_identity, expected_digest=None):
    if type(size) is not int or not 0 <= size < 2**63:
        raise ValueError("The reviewed output length is invalid.")
    if expected_digest is not None and (not isinstance(expected_digest, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_digest)):
        raise ValueError("The reviewed output digest is invalid.")
    with open_parent(path) as (directory, parent):
        if parent_identity != [str(parent.st_dev), str(parent.st_ino)]:
            raise ValueError("The destination folder changed. Choose it again before saving.")
        try:
            os.stat(path.name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise FileExistsError("Choose a new name for the exported file.")
        space = os.fstatvfs(directory)
        if space.f_bavail * space.f_frsize < size:
            raise ValueError("The destination does not have enough free space.")

        temporary = ".hcm-save-" + secrets.token_hex(16)
        flags = os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_RDWR
        descriptor = os.open(temporary, flags, 0o600, dir_fd=directory)
        with os.fdopen(descriptor, "w+b") as output:
            try:
                digest = sha256()
                remaining = size
                while remaining:
                    block = source.read(min(remaining, 64 * 1024))
                    if not block:
                        raise ValueError("The streamed output ended before its reviewed length.")
                    output.write(block)
                    digest.update(block)
                    remaining -= len(block)
                if source.read(1):
                    raise ValueError("The streamed output exceeded its reviewed length.")
                output.flush()
                os.fsync(output.fileno())
                info = os.fstat(output.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                        or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size != size):
                    raise ValueError("The destination did not preserve private file permissions or length.")
                output.seek(0)
                checksum = digest.hexdigest()
                if file_digest(output, "sha256").hexdigest() != checksum or (expected_digest and checksum != expected_digest):
                    raise ValueError("The staged output did not match its reviewed digest.")
                with open_parent(path) as (_, current):
                    staged = os.stat(temporary, dir_fd=directory, follow_symlinks=False)
                    if not os.path.samestat(parent, current) or not os.path.samestat(info, staged):
                        raise ValueError("The destination changed before publishing. Choose it again.")
                    atomic_rename(temporary, path.name, directory, directory, 1)  # RENAME_NOREPLACE
                    try:
                        published = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
                        if not os.path.samestat(info, published) or published.st_nlink != 1:
                            raise PublicationUncertain("The saved name could not be verified.")
                        os.fsync(directory)
                        with open_parent(path) as (verified_parent, verified_info):
                            final = os.stat(path.name, dir_fd=verified_parent, follow_symlinks=False)
                            if not os.path.samestat(parent, verified_info) or not os.path.samestat(info, final):
                                raise PublicationUncertain("The saved destination changed during publication.")
                    except (OSError, ValueError):
                        raise PublicationUncertain("The saved name or its durability could not be verified.") from None
                return checksum
            finally:
                try:
                    staged = os.stat(temporary, dir_fd=directory, follow_symlinks=False)
                    if os.path.samestat(staged, os.fstat(output.fileno())):
                        os.unlink(temporary, dir_fd=directory)
                except OSError:
                    pass


def main():
    if len(sys.argv) != 1 or not all(private_pipe(fd) for fd in (0, 1)):
        return 1
    source = sys.stdin.buffer
    try:
        prelude = source.readline(16385)
        if len(prelude) > 16384 or not prelude.endswith(b"\n"):
            raise ValueError("The private output request is incomplete.")
        request = json.loads(prelude)
        if (not isinstance(request, dict) or set(request) != {"path", "length", "parent", "digest"}
                or not isinstance(request["length"], str)):
            raise ValueError("The private output request is invalid.")
        length = request["length"]
        if not length.isascii() or not length.isdecimal() or len(length) > 19:
            raise ValueError("The private output length is invalid.")
        size = int(length)
        result = publish(Path(request["path"]), CommittedInput(source, size), size, request["parent"], request["digest"])
        print(json.dumps({"status": "saved", "digest": result}), flush=True)
        return 0
    except PublicationUncertain:
        status = "uncertain"
    except FileExistsError:
        status = "occupied"
    except (OSError, TypeError, ValueError):
        status = "refused"
    print(json.dumps({"status": status}), flush=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())
