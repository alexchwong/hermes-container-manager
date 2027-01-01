"""Run as the disposable WSL owner before and after a real kernel restart."""
import json
import os
from pathlib import Path
import subprocess
import sys

backend = Path(sys.argv[1]).resolve(strict=True)
sys.path.insert(0, str(backend))
from hcm import discovery, managed_files, privilege, server
from hcm.desktop_session import session_tls

assert os.getuid() and os.environ.get("WSL_DISTRO_NAME") == "Hcm-Replacement-Ubuntu"
owner_state = Path.home() / ".local/state/hermes-config-manager"
state = Path.home() / ".local/state/hcm-settlement-fixture"
boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
if sys.argv[2] == "before":
    state.mkdir(mode=0o700)
    (state / "boot").write_text(boot)
else:
    assert sys.argv[2] == "after" and (state / "boot").read_text() != boot


sys.path.append(str(Path(__file__).parent))


def blocked(app):
    for commit in (False, True):
        try:
            app.prepare_native_quit(commit=commit)
        except ValueError:
            continue
        raise AssertionError("Unsettled evidence allowed exit")


OTHER = ("desktop-" + "7"*64, "service-" + "8"*64)


def reviewed_references(app):
    """Take real references of each available kind from the installed service."""
    status = server.workflow_status(app)
    found = {"remove-managed": (status.get("uninstall") or {}).get("reference"),
             "update": status.get("serviceUpdateReference"), "assign-servers": status.get("serverReview"),
             "dispatch": next((row.get("dispatchReference") for row in status["environments"]), None)}
    found = {operation: value for operation, value in found.items() if value}
    assert {"remove-managed", "update"} <= found.keys()
    assert status["reference"] not in found.values()
    return found


def refuse_rescan(app, error):
    try:
        app.reconcile_interruptions()
    except error:
        blocked(app)
        return
    raise AssertionError("Reconciled without matching evidence")


def seed(app):
    # Reuse the same validated, synthetic receipt as the short export tests.
    from test_privilege import CombinedBackupTest
    receipt = CombinedBackupTest.receipt
    privilege.remember_backup(state, receipt)
    for i, kind in enumerate(("managed", "legacy", "export"), 1):
        plan = {"kind": "managed", "nonce": str(i)*32}
        code = privilege.code_for(plan)
        claim = state / ("claim-" + code)
        claim.touch(mode=0o600)
        if kind != "legacy":
            claim.write_text(boot)
        entry = dict(plan=plan, status="pending", completed=["reviewed"])
        if kind == "export":
            entry.update(status="verified", nativeExport="4"*64, portable=dict(receipt, exported=False))
        privilege.write_record(state / f"privilege-{code}.json", entry, durable=True)
    references = reviewed_references(app)
    for operation, value in references.items():
        plan = {"kind": "managed", "operation": operation, "nonce": "reference", "reference": value}
        code = privilege.code_for(plan)
        claim = state / ("claim-" + code)
        claim.touch(mode=0o600)
        claim.write_text(boot)
        privilege.write_record(state / f"privilege-{code}.json",
                               {"status": "pending", "plan": plan, "completed": ["reviewed"]}, durable=True)
    (state / "expected").write_text(str(5 + len(OTHER) + len(references)))
    for name in ("workflow-" + "5"*64, "workflow-step-" + "6"*32, *OTHER):
        privilege.write_record(state / (name + ".json"), {"status": "pending", "completed": ["reviewed"]}, durable=True)
    # A child that outlives the launching process retains its writer exclusion.
    script = """import fcntl, os, sys
fd = os.open(sys.argv[1], os.O_RDONLY | os.O_DIRECTORY)
fcntl.flock(fd, fcntl.LOCK_SH)
if os.fork():
    os._exit(0)
print("holding", flush=True)
sys.stdin.read()
"""
    with subprocess.Popen([sys.executable, "-I", "-c", script, str(state)], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True) as writer:
        assert writer.wait(timeout=10) == 0 and writer.stdout.readline().strip() == "holding"
        refuse_rescan(app, BlockingIOError)
        writer.stdin.close()
        assert writer.stdout.read() == ""
    refuse_rescan(app, ValueError)
    assert len(discovery.pending_operations(state)) == int((state / "expected").read_text())


def settle(app):
    blocked(app)
    server.workflow_status(app)
    # An export without its exact retained receipt must still refuse after a genuine reboot.
    from test_privilege import CombinedBackupTest
    plan = {"kind": "managed", "nonce": "mismatched receipt"}
    code = privilege.code_for(plan)
    claim = state / ("claim-" + code)
    claim.touch(mode=0o600)
    claim.write_text((state / "boot").read_text())
    mismatch = state / f"privilege-{code}.json"
    receipt = dict(CombinedBackupTest.receipt, exported=False, digest="0"*64)
    privilege.write_record(mismatch, {"status": "verified", "plan": plan, "nativeExport": "4"*64, "portable": receipt}, durable=True)
    refuse_rescan(app, ValueError)
    assert json.loads(mismatch.read_text())["status"] == "verified"
    mismatch.rename(state / "mismatch-evidence")
    app.reconcile_interruptions()
    rows = list(discovery.operation_records(state))
    assert len(rows) == int((state / "expected").read_text())
    for _, _, entry, _ in rows:
        assert entry["status"] == "interrupted" and entry["completed"] == ["reviewed"]
        if "nativeExport" in entry:
            assert entry["portable"]["exported"] is False
    assert not discovery.pending_operations(state)
    app.prepare_native_quit(commit=False)
    app.prepare_native_quit()


with server.LocalServer(Path.home(), state, "WSL2 Ubuntu", desktop_tls=session_tls()[0]) as app:
    app.file_client = managed_files.FileClient(owner_state)
    app.native_connections = 1
    (seed if sys.argv[2] == "before" else settle)(app)
