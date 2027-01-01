"""Exercise installed adoption and reviewed repair in a disposable owner's private copy."""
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
from hcm.desktop_client import ROLE_ENTRIES, desktop_lock
from hcm.desktop_session import session_tls
from hcm.managed_tools_cli import verify_installed_service
from hcm.server import LocalServer


def repair(server, pin, version):
    started = time.monotonic()
    try:
        return request_repair(server, pin, version)
    except TimeoutError:
        raise AssertionError(f"Repair request timed out after {time.monotonic() - started:.1f}s (limit 30s per socket operation).") from None


def request_repair(server, pin, version):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    body = json.dumps({"version": version})
    request = (f"POST /api/managed/tools/repair HTTP/1.0\r\nHost: {server.authority}\r\n"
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


def exercise(server, pin, checks):
    home, state = server.workspace.home, server.workspace.state
    share = home / ".local/share"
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


assert os.getuid() != 0
checks = runpy.run_path(str(backend / "packaging/hcm-managed-tools"))
with tempfile.TemporaryDirectory(dir=Path.home()) as folder:
    home = Path(folder)
    os.environ["XDG_DATA_HOME"] = str(home / ".local/share")
    state = home / ".local/state/hermes-config-manager"
    state.mkdir(mode=0o700, parents=True)
    context, pin = session_tls()
    label = "WSL2" if "wsl2" in os.uname().release.lower() else "Ubuntu"
    with checks["session_lock"](state, os.getuid()), LocalServer(home, state, label, desktop_tls=context) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            exercise(server, pin, checks)
        finally:
            server.shutdown()
            thread.join()
