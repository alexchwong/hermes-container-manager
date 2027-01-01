"""Private Linux backend entry for the native desktop host."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import ssl
import stat
import subprocess
import sys
from tempfile import TemporaryFile

from hcm.confinement import private_pipe
from hcm.server import LocalServer, platform, stop_with_window
from hcm.workspace import private_directory


def session_tls():
    """Create a fresh certificate without placing a key in the user's namespace."""
    with TemporaryFile(mode="w+b") as key, TemporaryFile(mode="w+b") as certificate:
        key_path = f"/proc/self/fd/{key.fileno()}"
        certificate_path = f"/proc/self/fd/{certificate.fileno()}"
        try:
            subprocess.run(
                ["/usr/bin/openssl", "req", "-x509", "-sha256", "-nodes", "-config", "/dev/null",
                 "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                 "-subj", "/CN=HCM Desktop Session", "-days", "1",
                 "-keyout", key_path, "-out", certificate_path],
                pass_fds=(key.fileno(), certificate.fileno()),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=10, check=True,
            )
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(certificate_path, key_path)
            certificate.seek(0)
            der = ssl.PEM_cert_to_DER_cert(certificate.read().decode("ascii"))
        except (OSError, ValueError, subprocess.SubprocessError):
            raise ValueError("Could not create the private HCM session. Verify that OpenSSL is installed and relaunch HCM.") from None
    return context, hashlib.sha256(der).hexdigest()


def startup_checkpoint(enabled, stage):
    if enabled:
        print(f"HCM startup: {stage}", file=sys.stderr, flush=True)


def serve_desktop(home, state, label, *, diagnostic=False):
    guard = os.open(state / "session.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(guard)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_nlink != 1 or info.st_mode & 0o022):
            raise ValueError("The HCM session lock is unsafe. Check the private state directory before reopening HCM.")
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("HCM already owns this session. Reopen the existing window or close the legacy launcher before retrying.") from None
        startup_checkpoint(diagnostic, "session lock acquired")

        def end(*_):
            raise KeyboardInterrupt

        for name in (signal.SIGHUP, signal.SIGTERM):
            signal.signal(name, end)

        context, pin = session_tls()
        startup_checkpoint(diagnostic, "session TLS ready")
        with LocalServer(home, state, label, desktop_tls=context) as server:
            print(json.dumps({
                "schema": 1, "pid": os.getpid(), "port": server.server_port,
                "certificateSha256": pin, "token": server.token,
                "version": server.app_version,
                "distribution": os.environ.get("WSL_DISTRO_NAME") if label == "WSL2 Ubuntu" else None,
            }, separators=(",", ":")), flush=True)
            if (Path(__file__).resolve().parent.parent / "managed-tools").is_dir():
                from hcm import inventory
                from hcm.server import adopt_managed_tools

                if inventory.managed_installation() == "Installed":
                    try:
                        adopt_managed_tools(server)
                    except (OSError, ValueError):
                        print("The independent Hermes tools require the matching verified release or closed Desktop windows.",
                              file=sys.stderr)
            stop_with_window(server)
            server.serve_forever()
    finally:
        os.close(guard)


def main():
    diagnostic = sys.argv[1:] == ["--startup-diagnostics"]
    startup_checkpoint(diagnostic, "Python backend entry")
    try:
        if (len(sys.argv) != 1 and not diagnostic) or not all(private_pipe(fd) for fd in (0, 1)):
            raise ValueError("Start HCM from its installed desktop entry to establish private session pipes.")
        startup_checkpoint(diagnostic, "private pipes verified")
        # The graphical host is Windows when running in WSL. Operations
        # that need a Linux display validate it separately before dispatch.
        label = platform(require_display=False)
        startup_checkpoint(diagnostic, "Ubuntu environment verified")
        home = Path.home()
        state = Path(os.environ.get("XDG_STATE_HOME") or home / ".local/state") / "hermes-config-manager"
        private_directory(state)
        serve_desktop(home, state, label, diagnostic=diagnostic)
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError) as error:
        startup_checkpoint(diagnostic, "session startup refused")
        if isinstance(error, OSError):
            error = "The private HCM backend could not start. Check its installation and reopen HCM."
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
