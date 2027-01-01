"""Installed xterm dispatch classes. Only a fixed failing action is authorized here."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch


# Verbs sharing the same stdin/stdout/stderr contract. The ordinary installed
# prerequisite case exercises apt. Boundary jobs exercise actual target effects.
CLASSES = {
    "captured": ("inspect-cloud", "inspect-storage", "inspect-recovery", "install-after-purge",
                 "delete-backup", "delete-backups", "delete-retained", "delete-all", "agent-upgrade",
                 "agent-rollback", "agent-recover", "recover-writer", "recheck", "remove-profile",
                 "credentials", "dispatch"),
    "streamed": ("install", "update", "recover-update", "reinstall"),
    "keep": ("remove-managed", "resume-removal"),
    "interactive": ("cloud-provider", "cloud-provider-online", "cloud-select-default", "cloud-settings-recover",
                    "cloud-approve-servers", "cloud-withdraw-servers", "assign-servers", "system-startup",
                    "windows-startup", "helper-pair", "helper-unpair"),
    "later-review": ("recover-transaction", "portable-recover", "repair-service"),
    "private-input": ("portable-inspect", "portable-restore"),
    "private-output": ("portable-export", "portable-create-export"),
    "saved": ("portable-create",),
}
ACTION = ["/usr/bin/false"]


def reviewed(privilege, operation, nonce):
    plan = dict(privilege.with_sudo([ACTION], "Exercise the disposable terminal target."),
                kind="managed", operation=operation, nonce=nonce)
    if operation in CLASSES["keep"]:
        plan["removalMode"] = "keep"
    if operation in CLASSES["private-input"]:
        plan["nativeSource"] = True
    if operation in CLASSES["private-output"]:
        plan.update(outputReference="b"*64, outputSize="16", reference="c"*64)
    return plan


def child(backend, state, code):
    sys.path.insert(0, str(backend))
    from hcm import privilege

    record = state / f"privilege-{code}.json"
    plan = json.loads(record.read_text())["plan"]
    operation = plan["operation"]
    assert operation in {verb for group in CLASSES.values() for verb in group}
    fixed = reviewed(privilege, operation, plan["nonce"])
    if plan != fixed or privilege.code_for(fixed) != code:
        raise ValueError("Refusing an unexpected fixture plan.")
    trace = state / (code + ".trace")

    def mark(event):
        with trace.open("a") as log:
            print(event, file=log, flush=True)

    invoke = privilege.invoke

    def observe(argv, **options):
        if argv[:2] == [privilege.SUDO, "-p"]:
            assert fixed["effect"] in argv[2] and argv[-1] == "-v"
            mark("prompt")
        if argv == fixed["argv"][0]:
            assert options["capture"] == (operation not in CLASSES["interactive"])
            assert options["stream_stdout"] == (operation in CLASSES["streamed"] + CLASSES["later-review"])
            mark("action")
            if operation in CLASSES["interactive"]:
                assert input("Disposable input: ") == "fixture-response"
                mark("answered")
            if operation in CLASSES["later-review"]:
                started = time.monotonic()
                while not (state / (code + ".continue")).exists():
                    elapsed = time.monotonic() - started
                    if elapsed > 30:
                        raise RuntimeError(f"Review pause exceeded 30s after {elapsed:.1f}s")
                    time.sleep(.05)
        result = invoke(argv, **options)
        if argv == [privilege.SUDO, "-k"] and result.returncode == 0:
            mark("cleared")
        return result

    with patch.object(privilege, "current_plan", return_value=fixed), patch.object(privilege, "invoke", observe):
        result = privilege.run(state, code)
    assert result == 1
    assert subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode != 0
    assert privilege.run(state, code) == 1
    mark("refused-replay")


def exercise(backend, password, wait_for, xdotool):
    sys.path.insert(0, str(backend))
    from hcm import native_input, privilege, server
    from hcm.desktop_session import session_tls
    from hcm.native_output import PortableExport

    original = server.lifecycle_command

    def fixture(app, state, code, terminal):
        args = original(app, state, code, terminal)
        assert args[:4] == ["/usr/bin/xterm", "-T", "Hermes Container Manager", "-e"]
        # Preserve xterm, package guard, isolated Python and installed backend.
        return args[:args.index("-c")] + [str(Path(__file__).resolve()), str(backend), str(state), code]

    label = "WSL2 Ubuntu" if "wsl2" in os.uname().release.lower() else "Native Ubuntu"
    with tempfile.TemporaryDirectory(dir=Path.home()) as folder, patch.object(server, "lifecycle_command", fixture):
        state = Path(folder)
        with server.LocalServer(Path.home(), state, label, desktop_tls=session_tls()[0]) as app:
            with patch.dict(os.environ, DISPLAY=""):
                try:
                    server.privileged_terminal(app)
                except ValueError as error:
                    assert "display" in str(error)
                else:
                    raise AssertionError("Missing display allowed dispatch.")
            terminal = server.privileged_terminal(app)
            for operation in ("inspect-cloud", "install", "remove-managed", "cloud-provider", "helper-pair",
                              "repair-service", "portable-recover", "recover-transaction",
                              "portable-inspect", "portable-export", "portable-create", "portable-create-export"):
                plan = reviewed(privilege, operation, secrets.token_hex(16))
                code = privilege.code_for(plan)
                record = state / f"privilege-{code}.json"
                trace = state / (code + ".trace")
                guided = operation == "install"
                workflow = {"operation": "setup", "steps": [plan], "nonce": plan["nonce"]}
                app.managed_deadline = time.monotonic() + 120
                selected = exported = None
                if plan.get("nativeSource"):
                    source = state / "selected.zip"
                    source.write_bytes(b"synthetic input")
                    selected = native_input.local_input("portable-zip", source.name, str(source.stat().st_size),
                                                        str(source), native_input.file_identity(source.stat()))
                if plan.get("outputReference"):
                    exported = PortableExport.stage(plan["outputReference"], record, state, 16)
                if guided:
                    saved = state / ("workflow-" + privilege.code_for(workflow) + ".json")
                    worker = threading.Thread(target=server.execute_workflow, args=(app, workflow, saved))
                else:
                    privilege.write_record(record, {"status": "pending", "plan": plan})
                    reserve = server.reserve_native_terminal(app, plan, record, "managed", 1, app.managed_deadline)
                    worker = threading.Thread(target=server.dispatch_native_terminal,
                                              args=(app, reserve, record, plan, terminal, lambda: plan, selected, None, exported))

                def events():
                    return trace.read_text().splitlines() if trace.exists() else []

                def awaiting():
                    current = app.native_attention_status()
                    return current if current["status"] == "pending" else None

                with patch.object(server, "workflow_plan", return_value=workflow), patch.object(server, "current_plan", return_value=plan):
                    worker.start()
                    request = wait_for("Terminal reservation for " + operation, 15, awaiting)
                    assert request["operation"] == operation and request["needsOwner"]
                    assert app.terminal_attention.acknowledge(request["id"], request["step"])
                    assert not app.terminal_attention.acknowledge(request["id"], request["step"])
                    wait_for("Installed password prompt for " + operation, 20, lambda: True if "prompt" in events() else None)
                    windows = xdotool("search", "--onlyvisible", "--name", "^Hermes Container Manager$").stdout.split()
                    window, = windows
                    assert xdotool("windowfocus", window).returncode == 0
                    time.sleep(1)
                    assert app.native_attention_status()["needsOwner"]
                    assert xdotool("type", "--clearmodifiers", "--file", "-", input=password).returncode == 0
                    assert xdotool("key", "Return").returncode == 0
                    if operation in CLASSES["interactive"] + CLASSES["later-review"]:
                        wait_for("Post-authentication input for " + operation, 20, lambda: True if "action" in events() else None)
                        assert app.native_attention_status()["needsOwner"] == (operation in CLASSES["interactive"])
                        if operation in CLASSES["interactive"]:
                            assert xdotool("type", "fixture-response").returncode == 0
                            assert xdotool("key", "Return").returncode == 0
                        else:
                            (state / (code + ".continue")).touch()
                    wait_for("Terminal exit for " + operation, 45, lambda: True if not worker.is_alive() else None)
                    worker.join()
                if exported:
                    exported.close()
                assert events().count("prompt") == 1 and events().count("cleared") == 2
                assert events()[-1] == "refused-replay"
                if operation in CLASSES["interactive"]:
                    assert events().count("answered") == 1
                result = json.loads(record.read_text())
                assert result["status"] in ("failed", "refused") and not result["completed"]
                assert (state / ("claim-" + code)).is_file() and password not in record.read_text()
                if guided:
                    assert json.loads(saved.read_text())["status"] == "interrupted"
                assert app.native_attention_status()["status"] == "idle"
                print("PASS installed xterm dispatch and controlled refusal", operation, flush=True)


if __name__ == "__main__":
    child(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])
