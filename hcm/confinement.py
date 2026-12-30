"""Shared filesystem checks for owner and protected records."""
import os
from pathlib import Path
import re
import stat


PROFILE_NAME = re.compile(r"[a-z][a-z0-9]+(?:-[a-z0-9]{2,})?")


def valid_name(name):
    return isinstance(name, str) and len(name) <= 32 and PROFILE_NAME.fullmatch(name) is not None


def mount_paths():
    for record in Path("/proc/self/mountinfo").read_text().splitlines():
        encoded = record.partition(" - ")[0].split()[4]
        yield Path(re.sub(r"\\([0-7]{3})", lambda value: chr(int(value[1], 8)), encoded))


def private_text(path, limit):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, encoding="utf-8", newline="") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > limit:
            raise ValueError("Unsupported owner, type or size for the profile file. Check that the configuration is a normal file owned by you, without links in its path.")
        return stream.read(limit + 1)
