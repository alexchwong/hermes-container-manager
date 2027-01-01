"""Exercise the installed backend's graphical xterm and disposable sudo policy."""
from contextlib import closing
import hashlib
import http.client
import json
import os
from pathlib import Path
import selectors
import signal
import ssl
import subprocess
import tempfile
import time

IDLE = {"status": "idle", "needsOwner": False, "busy": False}


def wait_for(label, seconds, callback):
    started = time.monotonic()
    while time.monotonic() - started < seconds:
        result = callback()
        if result is not None:
            return result
        time.sleep(0.2)
    raise RuntimeError(f"{label} timed out after {time.monotonic() - started:.1f}s (limit {seconds}s).")


class NativeSession:
    def __init__(self, ready):
        self.ready = ready

    def api(self, url, body=None):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        with closing(http.client.HTTPSConnection("127.0.0.1", self.ready["port"], context=context, timeout=12)) as connection:
            connection._http_vsn = 10
            connection._http_vsn_str = "HTTP/1.0"
            connection.connect()
            assert hashlib.sha256(connection.sock.getpeercert(binary_form=True)).hexdigest() == self.ready["certificateSha256"]
            connection.request("GET" if body is None else "POST", url, None if body is None else json.dumps(body),
                               {"Host": f"127.0.0.1:{self.ready['port']}", "Origin": "hcm://desktop",
                                "X-HCM-Token": self.ready["token"], "Content-Type": "application/json"})
            response = connection.getresponse()
            return response.status, json.loads(response.read())


def xdotool(*args, input=None):
    return subprocess.run(["xdotool", *args], input=input, capture_output=True, text=True, timeout=10)


def interrupt_inspection(backend, observe):
    # Exercise only the independent read-only review. Cancel in the real sudo prompt.
    script = """
import os, runpy, secrets, sys
from contextlib import nullcontext
from pathlib import Path
backend, state = map(Path, sys.argv[1:])
tools = backend / "managed-tools"
bootstrap = backend / "packaging/hcm-managed-tools"
checks = runpy.run_path(str(bootstrap))
tools = checks["publish"](tools, state, os.getuid(), nullcontext, lambda _: None)
sys.path.insert(0, str(tools))
from hcm import managed_tools_cli as cli
plan = cli.privilege.managed_plan(state, secrets.token_hex(16), "inspect-recovery")
result = cli.execute(state, tools, bootstrap, plan, legacy_extraction=False)
assert result["status"] in ("interrupted", "failed", "refused", "cancelled") and result["message"] and not result["completed"]
"""
    with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
        state = Path(directory)
        with subprocess.Popen(["/usr/bin/python3", "-I", "-B", "-c", script, str(backend), directory],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as parent:
            try:
                window = wait_for("Independent inspection xterm", 25, observe)
                wait_for("Independent inspection claim", 15, lambda: next(state.glob("claim-*"), None))
                time.sleep(2)
                for _ in range(2):
                    parent.send_signal(signal.SIGINT)
                    time.sleep(0.3)
                    assert parent.poll() is None and observe() == window
                assert xdotool("windowfocus", window).returncode == 0
                assert xdotool("key", "ctrl+c").returncode == 0
                wait_for("Independent cancellation", 25, parent.poll)
                output, error = parent.communicate()
                assert parent.returncode == 0 and error.count(b"Waiting for xterm") == 2
                assert b"Traceback" not in output + error and directory.encode() not in output + error
                assert len(list(state.glob("claim-*"))) == 1
                assert subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode != 0
            finally:
                if parent.poll() is None:
                    parent.terminate()


def main():
    password = os.environ.pop("HCM_FIXTURE_PASSWORD")
    home = Path.home()
    wsl = "wsl2" in os.uname().release.lower()
    if wsl:
        guard = home / ".local/state/hcm-package/hcm-package-guard"
        backend = home / ".local/share/hermes-container-manager/backend"
    else:
        guard = Path("/var/lib/hcm-package/hcm-package-guard")
        backend = Path("/usr/lib/hermes-container-manager/backend")
    command = [str(guard), *(["--private"] if wsl else []), "--", "/usr/bin/python3", "-I", "-B", "-c",
               "import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module('hcm.desktop_session',run_name='__main__')",
               str(backend)]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                wait_for("Installed native backend readiness", 20, lambda: True if selector.select(0.1) else None)
                session = NativeSession(json.loads(process.stdout.readline(2048)))

            for package in ("bubblewrap", "nftables"):
                observed = subprocess.run(
                    ["/usr/bin/dpkg-query", "-W", "-f=${db:Status-Status}", package],
                    capture_output=True, text=True, timeout=10,
                )
                status, review = session.api("/api/prerequisite/plan", {"kind": package})
                if observed.returncode == 0 and observed.stdout == "installed":
                    assert status == 409 and "already installed" in review["error"]
                else:
                    assert status == 200
                    assert review["actions"] == [["/usr/bin/apt-get", "install", "-y", "--no-remove", package]]

            def start():
                # The result can be published just before the terminal process ends.
                wait_for("Idle administrator terminal", 15,
                         lambda: True if session.api("/api/native/attention")[1] == IDLE else None)
                status, plan = session.api("/api/prerequisite/plan", {"kind": "xephyr"})
                assert status == 200, plan
                assert plan["actions"] == [["/usr/bin/apt-get", "install", "-y", "--no-remove", "xserver-xephyr"]]
                assert session.api("/api/prerequisite/apply", {"code": plan["code"]})[0] == 202
                status, attention = session.api("/api/native/attention")
                assert status == 200 and attention["status"] == "pending"
                assert session.api("/api/native/attention", {"id": "0" * 32, "step": 1})[0] == 409
                return attention

            def observe():
                result = xdotool("search", "--onlyvisible", "--name", "^Hermes Container Manager$")
                return result.stdout.splitlines()[0] if result.returncode == 0 and result.stdout.strip() else None

            def result():
                status, value = session.api("/api/prerequisite/result")
                assert status == 200
                return value if value["status"] != "pending" else None

            first = start()
            assert observe() is None
            assert session.api("/api/native/attention/cancel", {"id": first["id"], "step": first["step"]})[0] == 200
            assert wait_for("Cancelled administrator reservation", 15, result)["status"] == "cancelled"
            second = start()
            assert session.api("/api/native/attention", {"id": second["id"], "step": second["step"]})[0] == 200
            cancelled = wait_for("xterm for rejected authentication", 25, observe)
            time.sleep(2)
            assert xdotool("windowfocus", cancelled).returncode == 0
            assert xdotool("type", "--clearmodifiers", "--file", "-", input="incorrect-fixture-password").returncode == 0
            assert xdotool("key", "Return").returncode == 0
            time.sleep(2)
            assert xdotool("key", "ctrl+c").returncode == 0
            outcome = wait_for("Interrupted xterm authentication", 25, result)
            assert outcome["status"] in {"interrupted", "failed", "refused", "cancelled"} and not outcome["completedCount"], outcome
            assert subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode != 0
            lost = start()
            time.sleep(2)
            assert observe() is None and session.api("/api/native/attention")[1]["id"] == lost["id"]
            assert session.api("/api/native/quit-check", {})[0] == 409
            assert session.api("/api/native/attention", {"id": lost["id"], "step": lost["step"]})[0] == 200
            window = wait_for("Delayed xterm", 25, observe)
            time.sleep(2)
            assert xdotool("windowkill", window).returncode == 0
            outcome = wait_for("Loss of the authentication terminal", 30, result)
            assert outcome["status"] in {"interrupted", "failed", "refused", "cancelled"} and outcome["message"]
            assert session.api("/api/native/attention", {"id": lost["id"], "step": lost["step"]})[0] == 409
            assert subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode != 0
            final = start()
            assert session.api("/api/native/attention", {"id": final["id"], "step": final["step"]})[0] == 200
            popup = wait_for("Real xterm for desktop privilege", 25, observe)
            time.sleep(2)
            assert xdotool("windowfocus", popup).returncode == 0
            assert xdotool("type", "--clearmodifiers", "--file", "-", input=password).returncode == 0
            assert xdotool("key", "Return").returncode == 0
            assert wait_for("Reviewed xserver-xephyr installation", 420, result)["status"] == "verified"
            installed = subprocess.check_output(["dpkg-query", "-W", "-f=${db:Status-Status}", "xserver-xephyr"], text=True)
            assert installed == "installed"
            assert subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode != 0
            print("PASS installed native terminal cancellation, real password authentication and ticket cleanup")
        finally:
            process.stdin.close()
            process.wait(timeout=20)

    interrupt_inspection(backend, observe)
    from terminal_matrix import exercise
    exercise(backend, password, wait_for, xdotool)

if __name__ == "__main__":
    main()
