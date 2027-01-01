"""Exercise installed adoption and reviewed repair in a disposable owner's private copy."""
from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import runpy
import socket
import ssl
import sys
import tempfile
import threading
import time

backend = Path(sys.argv[1]).resolve(strict=True)
sys.path.insert(0, str(backend))
sys.path.append(str(Path(__file__).resolve().parent))
from hcm.desktop_client import ROLE_ENTRIES, desktop_lock, menu_entry
from hcm.desktop_session import session_tls
from hcm.managed_tools_cli import verify_installed_service
from hcm.server import LocalServer


def repair(server, pin, version):
    started = time.monotonic()
    try:
        return request(server, pin, "managed/tools/repair", {"version": version})
    except TimeoutError:
        raise AssertionError(f"Repair request timed out after {time.monotonic() - started:.1f}s (limit 30s per socket operation).") from None


def request(server, pin, route, payload):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    body = json.dumps(payload)
    request = (f"POST /api/{route} HTTP/1.0\r\nHost: {server.authority}\r\n"
               f"Origin: hcm://desktop\r\nX-HCM-Token: {server.token}\r\n"
               f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n{body}")
    with socket.create_connection(server.server_address, timeout=30) as connection:
        with context.wrap_socket(connection) as peer:
            assert hashlib.sha256(peer.getpeercert(binary_form=True)).hexdigest() == pin
            peer.sendall(request.encode("ascii"))
            with peer.makefile("rb") as response:
                status = int(response.readline().split()[1])
                while response.readline() not in (b"\r\n", b""):
                    pass
                return status, json.load(response)


def exercise_reviews(server, pin):
    from concurrent.futures import ThreadPoolExecutor
    from unittest.mock import patch
    from hcm import privilege
    from hcm.native_input import local_input, file_identity
    from terminal_matrix import CLASSES

    def post(route, body):
        return request(server, pin, route, body)[0]

    def install(family, plan, seconds=60):
        code = privilege.code_for(plan)
        with server.lock:
            deadline = time.monotonic() + seconds
            server.managed_deadline = server.startup_deadline = deadline
            server.plans[family] = ((code, plan, deadline) if family in {"desktop", "desktop-cleanup", "service"}
                                    else (code, plan))
        return code

    def idle(expected):
        assert post("native/quit-check", {}) == expected

    for family in ("managed", "docker", "prerequisite", "workflow", "desktop", "desktop-cleanup", "service", "maintenance"):
        apply = ("desktop/cleanup" if family == "desktop-cleanup" else family) + "/apply"
        old = install(family, {"steps": [], "nonce": "old"})
        fresh = install(family, {"steps": [], "nonce": "fresh"})
        assert post("review/cancel", {"family": family, "code": old}) == 200
        assert post(apply, {"code": old}) == 409
        idle(409)
        assert post("native/quit", {}) == 409
        assert post("review/cancel", {"family": family, "code": fresh}) == 200
        assert post(apply, {"code": fresh}) == 409
        idle(200)
        expired = install(family, {"steps": []}, -1)
        assert post(apply, {"code": expired}) == 409
        idle(200)

    # Expiry and cancellation must release both the selected ZIP and its key.
    source = server.workspace.state / "selected.zip"
    source.write_bytes(b"fixture")
    for expired in (False, True):
        reference = "a"*64
        code = install("managed", {"source": reference}, -1 if expired else 60)
        for key, consumer in ((reference, "portable-zip"), ("b"*64, "backup-key")):
            source.chmod(0o600)
            item = local_input(consumer, source.name, str(source.stat().st_size), str(source), file_identity(source.stat()))
            item.review = code
            server.native_inputs[key] = ("portable-inspect", item)
            server.native_input_timers[key] = threading.Timer(60, lambda: None)
        if not expired:
            assert post("review/cancel", {"family": "managed", "code": code}) == 200
        idle(200)
        assert not server.native_inputs and not server.native_input_timers

    # Dispatch every managed verb against a fixed disposable target. No
    # acknowledgement is sent, so no privileged command can run in this phase.
    with patch("hcm.server.privileged_terminal", return_value="/usr/bin/xterm"):
        for verbs in CLASSES.values():
            for operation in verbs:
                plan = dict(privilege.with_sudo([["/usr/bin/false"]], "Fixture refusal"),
                            kind="managed", operation=operation)
                if operation in CLASSES["keep"]:
                    plan["removalMode"] = "keep"
                code = install("managed", plan, -1)
                assert post("managed/apply", {"code": code}) == 409
                install("managed", plan)
                with patch("hcm.server.current_plan", return_value=dict(plan, nonce="different")):
                    assert post("managed/apply", {"code": code}) == 409
                assert server.terminal_attention.status()["status"] == "idle"
                install("managed", plan)
                with patch("hcm.server.current_plan", return_value=plan):
                    assert post("managed/apply", {"code": code}) == 202, operation
                    detail = server.native_attention_status()
                    assert detail["operation"] == operation and detail["status"] == "pending"
                    assert post("native/quit", {}) == 409
                    assert post("native/attention/cancel", {"id": detail["id"], "step": detail["step"]}) == 200
                    worker, record = server.vendor_job
                    started = time.monotonic()
                    worker.join(5)
                    assert not worker.is_alive(), f"Cancel {operation} exceeded 5s after {time.monotonic()-started:.2f}s"
                    assert json.loads(record.read_text())["status"] == "cancelled"
                assert post("managed/apply", {"code": code}) == 409
        idle(200)
        with ThreadPoolExecutor(max_workers=2) as pool:
            code = install("managed", plan)
            with patch("hcm.server.current_plan", return_value=plan):
                cancel = pool.submit(post, "review/cancel", {"family": "managed", "code": code})
                apply = pool.submit(post, "managed/apply", {"code": code})
                if apply.result() == 202:
                    assert cancel.result() in (200, 409)
                    detail = server.native_attention_status()
                    assert post("native/attention/cancel", {"id": detail["id"], "step": detail["step"]}) == 200
                    server.vendor_job[0].join(5)
                else:
                    assert apply.result() == 409 and cancel.result() == 200
                assert post("managed/apply", {"code": code}) == 409
        idle(200)


def exercise(server, pin, checks):
    home, state = server.workspace.home, server.workspace.state
    share = home / ".local/share"
    legacy = share / "hermes-config-manager/hermes-config-manager"
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b"legacy owner launcher")
    entries = share / "applications"
    entries.mkdir()
    for name, role in ROLE_ENTRIES.items():
        (entries / name).write_text(menu_entry(legacy, role))
    for role in ("cloud", "local"):
        with desktop_lock(state, role) as acquired:
            assert acquired
            server.initial_adoption()
            assert server.tools_status == "unavailable"
            assert not (share / "hermes-managed-tools/current").exists()
    server.initial_adoption()
    assert server.tools_status == "ready"
    tools = checks["active_tree"](home, os.getuid())
    assert checks["verified_tree"](tools, os.getuid())[0] == server.app_version
    assert legacy.read_bytes() == b"legacy owner launcher"
    for name, role in ROLE_ENTRIES.items():
        assert f'hcm-desktop-role" {role}' in (entries / name).read_text()
    for role in ("cloud", "local"):
        with desktop_lock(state, role) as acquired:
            assert acquired
            server.initial_adoption()
            assert server.tools_status == "ready"
    module = tools / "hcm/privilege.py"
    assert module.resolve(strict=True).is_relative_to(home) and module.stat().st_nlink == 1
    module.write_bytes(b"damaged")
    (tools / "notes").write_bytes(b"keep")
    server.initial_adoption()
    assert server.tools_status == "unavailable"
    status, refusal = repair(server, pin, "0.0.0")
    assert status == 409 and "review the repair" in refusal["error"]
    with desktop_lock(state, "cloud") as acquired:
        assert acquired
        status, refusal = repair(server, pin, server.app_version)
        assert status == 409 and "Cloud role" in refusal["error"]
    assert module.read_bytes() == b"damaged"
    assert repair(server, pin, server.app_version) == (200, {"status": "ready"})
    assert checks["verified_tree"](checks["active_tree"](home, os.getuid()), os.getuid())[0] == server.app_version
    preserved, = tools.parent.glob(".preserved-*")
    assert (preserved / "notes").read_bytes() == b"keep"
    assert (preserved / "hcm/privilege.py").read_bytes() == b"damaged"
    for name, role in ROLE_ENTRIES.items():
        assert f'hcm-desktop-role" {role}' in (share / "applications" / name).read_text()
    assert (home / ".local/bin/hermes-managed-remove").read_bytes() == (backend / "packaging/hcm-managed-remove").read_bytes()
    verify_installed_service()


def exercise_role(server, pin, checks, role):
    """Run with the disposable real account, installed service and gateway."""
    import select
    import subprocess
    from unittest.mock import patch
    from hcm.desktop_client import open_gateway
    from hcm.managed_files import owner_token

    home, state = server.workspace.home, server.workspace.state
    token = owner_token(state)
    active = checks["active_tree"](home, os.getuid())
    checks["verified_tree"](active, os.getuid())
    entries = Path(os.environ["XDG_DATA_HOME"]) / "applications"
    original = {name: (entries / name).read_bytes() for name in ROLE_ENTRIES}
    marker = active / ("owner-notes-" + role)
    with marker.open("xb") as stream:
        stream.write(b"keep")
    server.initial_adoption()
    assert server.tools_status == "unavailable"
    with patch("shutil.copyfileobj", side_effect=OSError("fixture staging interruption")):
        assert repair(server, pin, server.app_version)[0] == 409
    assert marker.read_bytes() == b"keep"
    assert all((entries / name).read_bytes() == data for name, data in original.items())
    verify_installed_service()
    assert repair(server, pin, server.app_version) == (200, {"status": "ready"})
    checks["verified_tree"](active, os.getuid())
    preserved, = active.parent.glob(".preserved-*/" + marker.name)
    assert preserved.read_bytes() == b"keep"

    def post(route, body=None):
        return request(server, pin, route, body or {})

    with subprocess.Popen(["Xvfb", "-displayfd", "1", "-nolisten", "tcp"], stdout=subprocess.PIPE) as display:
        try:
            started = time.monotonic()
            if not select.select([display.stdout], [], [], 15)[0]:
                raise RuntimeError(f"Xvfb readiness took {time.monotonic()-started:.1f}s (limit 15s)")
            number = display.stdout.readline().decode().strip()
            assert number.isdecimal()
            os.environ["DISPLAY"] = ":" + number
            os.environ.pop("WAYLAND_DISPLAY", None)
            body = {"environment": role}
            with desktop_lock(state, role) as acquired:
                assert acquired
                assert post("native/quit-check")[0] == 409
                assert post("native/quit")[0] == 409
                assert post("managed/desktop", body)[0] in (200, 202)
                assert role not in server.desktop_processes
            # The other role is open from startup until this one connects.
            other = {"local": "cloud", "cloud": "local"}[role]
            published = (active.parent.parent / "current").stat().st_ino, sorted(os.listdir(active.parent))
            with desktop_lock(state, other) as acquired:
                assert acquired
                server.tools_status = None
                server.initial_adoption()
                assert server.tools_status == "ready"
                assert post("managed/desktop", body)[0] == 202
                worker = server.desktop_processes[role]
                assert other not in server.desktop_processes
                # Name the starting role, because the other lock refuses Quit too.
                status, refusal = post("native/quit-check")
                assert status == 409 and f"Close {role.title()} Hermes Desktop" in refusal["error"]
                started = time.monotonic()
                while True:
                    assert worker.poll() is None
                    connection, status = open_gateway(role, "status", token)
                    connection.close()
                    if status.get("status") == "connected":
                        break
                    elapsed = time.monotonic() - started
                    if elapsed > 140:
                        raise RuntimeError(f"{role} did not connect after {elapsed:.1f}s (limit 140s)")
                    time.sleep(.5)
                assert published == ((active.parent.parent / "current").stat().st_ino, sorted(os.listdir(active.parent)))
            assert post("managed/desktop", body) == (200, {"status": "already-open"})
            assert server.desktop_processes[role] is worker
            assert post("native/quit")[0] == 409
        finally:
            display.terminate()
        started = time.monotonic()
        try:
            worker.wait(timeout=30)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"{role} teardown took {time.monotonic()-started:.1f}s (limit 30s)") from None
    assert post("native/quit-check")[0] == 200
    assert post("native/quit")[0] == 200
    verify_installed_service()



assert os.getuid() != 0
live_role = len(sys.argv) == 4 and sys.argv[2] == "--disposable-role" and sys.argv[3] in ("local", "cloud")
if live_role:
    assert os.environ.get("GITHUB_ACTIONS") == "true" or os.environ.get("HCM_DISPOSABLE_NATIVE_UBUNTU") == "1" or (
        os.environ.get("WSL_DISTRO_NAME") == "Hcm-Replacement-Ubuntu" and Path.home().name == "hcm-launch")
checks = runpy.run_path(str(backend / "packaging/hcm-managed-tools"))
with (nullcontext(Path.home()) if live_role else tempfile.TemporaryDirectory(dir=Path.home())) as folder:
    home = Path(folder)
    if not live_role:
        os.environ["XDG_DATA_HOME"] = str(home / ".local/share")
    state = home / ".local/state/hermes-config-manager"
    if not live_role:
        state.mkdir(mode=0o700, parents=True)
    context, pin = session_tls()
    label = "WSL2" if "wsl2" in os.uname().release.lower() else "Ubuntu"
    with checks["session_lock"](state, os.getuid()), LocalServer(home, state, label, desktop_tls=context) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            if live_role:
                exercise_role(server, pin, checks, sys.argv[3])
            else:
                exercise(server, pin, checks)
                exercise_reviews(server, pin)
        finally:
            server.shutdown()
            thread.join()
