"""Canonical owner home and private HCM state."""
import os
import stat


def private_directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError("State directory must be an owner-only directory (mode 700). Verify ownership and the real path before setting mode 700 on the private HCM directory only.")



class Workspace:
    def __init__(self, home, state):
        self.home = home.resolve(strict=True)
        self.state = state
        private_directory(state)
