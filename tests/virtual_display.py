"""Start one disposable X display that also works under WSLg."""
import errno
from pathlib import Path
import socket
import subprocess
import time

LIMIT = 15


def start(prefix=()):
    """WSLg mounts the X socket folder read-only, where Xvfb cannot pick a number itself."""
    for number in range(90, 120):
        if Path(f"/tmp/.X{number}-lock").exists() or reachable(number):
            continue
        process = subprocess.Popen([*prefix, "Xvfb", f":{number}", "-screen", "0", "1280x900x24", "-nolisten", "tcp"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        started = time.monotonic()
        while process.poll() is None:
            if reachable(number):
                return process, f":{number}"
            elapsed = time.monotonic() - started
            if elapsed > LIMIT:
                process.terminate()
                raise RuntimeError(f"Xvfb readiness took {elapsed:.1f}s (limit {LIMIT}s)")
            time.sleep(0.1)
    raise RuntimeError("No disposable X display could start")


def reachable(number):
    name = f"/tmp/.X11-unix/X{number}"
    for address in (name, "\0" + name):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            try:
                client.connect(address)
                return True
            except OSError as error:
                if error.errno not in (errno.ENOENT, errno.ECONNREFUSED):
                    raise
    return False
