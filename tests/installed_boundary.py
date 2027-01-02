"""Cloud's network block through the installed service, its real terminal and the pinned image. Called by installed_model_route.py."""
from contextlib import contextmanager, nullcontext
import tempfile
import json
import os
from pathlib import Path
import pty
import re
import select
import signal
import subprocess
import time

import cloud_boundary_proof as proof
from hcm import cloud_boundary, managed_guard, managed_runtime, managed_service
from hcm.managed_service import CLOUD_SETUP, CLOUD_TABLE, HELPER_CODE, SERVICE, STATE, replace_private

PYTHON = managed_service.PYTHON
CONNECT = ("import socket,sys\ntry:\n s=socket.create_connection((sys.argv[1],int(sys.argv[2])),4); s.sendall((sys.argv[3]+'\\n').encode());"
           " print('connected')\nexcept OSError as e: print(type(e).__name__)")


def terminal(arguments, answers, *, seconds=200, kill_after=None):
    """Answer the owner's private terminal. Returns its exit status and text."""
    child, screen = pty.fork()
    if not child:
        os.execv(arguments[0], arguments)
    text, waiting, limit = "", list(answers), time.monotonic() + seconds
    try:
        while time.monotonic() < limit:
            if kill_after and kill_after():
                os.killpg(child, signal.SIGKILL)  # Its Docker client too, so nothing asks the container to stop.
                break
            if not select.select([screen], [], [], .3)[0]:
                continue
            try:
                data = os.read(screen, 4096)
            except OSError:
                break
            if not data:
                break
            text += data.decode(errors="replace")
            if waiting and waiting[0][0] in text:
                os.write(screen, (waiting.pop(0)[1] + "\n").encode())
        else:
            os.killpg(child, signal.SIGKILL)
            raise AssertionError("The private terminal did not finish. Outcome unknown.")
        return os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]), text
    finally:
        os.close(screen)


def tables():
    return cloud_boundary.listed() & set(cloud_boundary.TABLES)


def reach(container, host, port, token):
    return managed_runtime.run_engine("exec", container, PYTHON, "-I", "-c", CONNECT, host, str(port), token, timeout=20).decode().strip()


@contextmanager
def unavailable(*, stall=False, protection=False):
    """Only mask one read in the disposable installed service's private mount namespace."""
    assert not (protection and stall)
    pid = int(subprocess.check_output(["systemctl", "show", SERVICE, "-p", "MainPID", "--value"]))
    namespace = f"/proc/{pid}/ns/mnt"
    assert pid > 1 and not os.path.samefile(namespace, "/proc/self/ns/mnt")
    def inside(*args):
        subprocess.run(["nsenter", "--mount=" + namespace, "--", *args], check=True, timeout=10)
    with tempfile.TemporaryDirectory(dir="/run") as directory:
        source, target = "/usr/bin/false", cloud_boundary.NFT
        if not protection:
            # procfs recreates the table entries on lookup. Bind their stable
            # parent and forward every other read through the fixture's PID.
            assert os.path.samefile(f"/proc/{pid}/ns/net", "/proc/self/ns/net")
            source, target = directory, f"/proc/{pid}/net"
            for entry in Path(f"/proc/{os.getpid()}/net").iterdir():
                if entry.name != "tcp6":
                    (Path(directory) / entry.name).symlink_to(entry)
            path = Path(directory) / "tcp6"
            if stall:
                os.mkfifo(path)
            else:
                path.touch()
        # An empty table has no required header. An open FIFO holds the actual reader.
        with path.open("r+b", buffering=0) if stall else nullcontext():
            inside("mount", "-n", "--bind", source, target)
            try:
                yield
            finally:
                inside("umount", "-n", "-l", target)


def replacement_listener(address, port):
    import socket
    # create_server sets SO_REUSEADDR on Linux. An active listener still wins.
    return socket.create_server((address, port))


def protection_loss(owner, cloud, port, command, activate, status):
    """Lose verification during an advisory condition without opening the firewall."""
    with replacement_listener("0.0.0.0", port):
        activate(owner, "cloud")
        row = status(owner)
        assert row["running"] and not row.get("launchFailure") and str(port) in row["exposureNotice"]
        with unavailable(protection=True):
            proof_until(lambda: managed_guard.private_record(STATE / "incident.json")["stopVerified"],
                        "No verified stop after loss of boundary verification.", 90)
            assert not managed_runtime.inspect("container", cloud)["State"]["Running"]
    incident = managed_guard.private_record(STATE / "incident.json")
    reference = managed_guard.reference([managed_guard.private_record(STATE / "boundary.json"), incident])
    subprocess.run(command(owner, "recheck", reference), check=True, timeout=240)
    assert not status(owner)["running"] and not (STATE / "incident.json").exists()
    print("PASS protection loss during exposure required verified stop and reviewed recovery", flush=True)


def cloud_run(cloud):
    record = managed_runtime.inspect("container", cloud)
    state = record["State"]
    if (record["Id"] != cloud or not state["Running"] or state["Paused"] or state["Restarting"]
            or not state["StartedAt"] or not state["Pid"]):
        raise AssertionError("Expected the reviewed Cloud instance to be running.")
    return state["StartedAt"], record["RestartCount"]


def relay_failure(cloud, since):
    """Only fixed fields from this attempt. A supervision message can follow an exit."""
    details = {}
    try:
        state = managed_runtime.inspect("container", cloud)["State"]
        for key in ("Running", "Paused", "Restarting", "OOMKilled"):
            if type(state.get(key)) is bool:
                details[key] = state[key]
        if state.get("Running") is False:
            if type(state.get("ExitCode")) is int:
                details["ExitCode"] = state["ExitCode"]
            if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]{8,18}Z", state.get("FinishedAt", "")):
                details["FinishedAt"] = state["FinishedAt"]
    except (OSError, RuntimeError, KeyError, TypeError, ValueError):
        details["inspection"] = "unavailable"
    details["supervision"] = "unknown"
    try:
        message = subprocess.check_output(
            ["journalctl", "--no-pager", "-u", SERVICE, "--since", f"@{since:.6f}", "-n", "1",
             "--grep=^Cloud supervision stopped the runtime", "-o", "cat"],
            stderr=subprocess.DEVNULL, timeout=3)
        match = re.fullmatch(rb"Cloud supervision stopped the runtime \((role-inspection|settings-review|permit-renewal), [A-Za-z]{1,64}\)\.\n?", message)
        if match:
            details["supervision"] = match[1].decode("ascii")
    except (OSError, subprocess.SubprocessError):
        pass
    print("Cloud relay check:", json.dumps(details), flush=True)


@contextmanager
def paired_denial(cloud, remote):
    since = time.time()
    try:
        initial = cloud_run(cloud)
        yield
        if cloud_run(cloud) != initial or remote.child.poll() is not None:
            raise AssertionError("Cloud changed or the receiver exited before the probe.")
        # The private-address drop rule silently discards packets. No other
        # output (including an empty successful exec) proves this denial.
        result = reach(cloud, proof.SERVER, proof.PORT, "unapproved")
        if cloud_run(cloud) != initial or remote.child.poll() is not None:
            raise AssertionError("Cloud changed or the receiver exited during the probe.")
        if result != "TimeoutError" or remote.got("unapproved"):
            raise AssertionError("The live Cloud denial was not established.")
    except Exception:
        try:
            relay_failure(cloud, since)
        except Exception:
            print("Cloud relay diagnostics unavailable.", flush=True)
        raise


def exercise(owner, cloud, command, activate, status, image, *, paired=False, routing=False):
    """Block, approval, use, withdrawal, service loss and a killed setup terminal."""
    operation = lambda name: command(owner, name, status(owner)["providerReference"])
    def server_action(name, approved):
        rows = status(owner)["privateServers"]["entries"]
        row, = [row for row in rows if row["address"] == proof.SERVER and row["port"] == proof.PORT
                and row["approved"] == approved]
        return command(owner, name, row["reference"])
    assert len(tables()) == 1, "The installed service holds no single Cloud table."
    home = Path(managed_runtime.inspect("volume", "hcm-cloud-home")["Mountpoint"])
    config = home / "config.yaml"
    original = config.read_bytes() if config.exists() else None
    proof.clear()
    network = managed_runtime.inspect("network", managed_runtime.CLOUD_NETWORK)
    gateway = network["IPAM"]["Config"][0]["Gateway"]
    remote = host = None
    try:
        proof.run("ip", "netns", "add", "hcmboundary")
        proof.run("ip", "link", "add", "hcmb0", "type", "veth", "peer", "name", "hcmb1", "netns", "hcmboundary")
        proof.run("ip", "addr", "add", proof.LINK + "/30", "dev", "hcmb0")
        proof.run("ip", "link", "set", "hcmb0", "up")
        for item in (["addr", "add", "198.18.7.2/30", "dev", "hcmb1"], ["link", "set", "hcmb1", "up"], ["link", "set", "lo", "up"],
                     ["addr", "add", proof.SERVER + "/32", "dev", "lo"], ["route", "add", "default", "via", proof.LINK]):
            proof.run("ip", "-n", "hcmboundary", *item)
        proof.run("ip", "route", "add", proof.SERVER + "/32", "via", "198.18.7.2")
        remote, host = proof.Receiver(("ip", "netns", "exec", "hcmboundary")), proof.Receiver()

        activate(owner, "cloud")
        if not (paired or routing):
            for name, address, receiver in (("this computer", gateway, host), ("another computer", proof.SERVER, remote)):
                control = managed_runtime.run_engine("run", "--rm", "--network", "bridge", "--entrypoint", PYTHON, image, "-I", "-c",
                                                     CONNECT, address, str(proof.PORT), "control", timeout=60).decode().strip()
                found = reach(cloud, address, proof.PORT, "cloud")
                time.sleep(.3)
                assert control == "connected" and receiver.got("control"), f"No working control for {name}: {control}"
                assert found != "connected" and not receiver.got("cloud"), f"Cloud reached {name}."
            assert reach(cloud, "9.9.9.9", 53, "public") == "connected", "Cloud lost public internet access."
            print("PASS the installed Cloud role reaches public addresses only, while an ordinary container reaches the rest", flush=True)

        with paired_denial(cloud, remote) if paired else nullcontext():
            replace_private(config, json.dumps({"model": {"provider": "custom", "default": "m", "base_url":
                                                          f"http://{proof.SERVER}:{proof.PORT}/v1"}}).encode(), 0o600, managed_runtime.AGENT)
            proof_until(lambda: status(owner)["privateServers"]["needApproval"] == 1, "The new private server was not noticed.")
            assert any(row["address"] == proof.SERVER and row["port"] == proof.PORT and row["reference"]
                       for row in status(owner)["privateServers"]["entries"])
        if not paired:
            assert reach(cloud, proof.SERVER, proof.PORT, "unapproved") != "connected"
        activate(owner, "cloud", endpoint="unreachable")
        code, text = terminal(server_action("cloud-approve-servers", False), [])
        assert code == 0 and "The approved server answered as llama.cpp" in text, (code, text[-600:])
        assert not managed_runtime.inspect("container", cloud)["State"]["Running"], "Approval started Cloud."
        if paired:
            proof_until(lambda: status(owner, "local")["actionReference"], "Helper did not return after approval.", 90)
        activate(owner, "cloud")
        assert reach(cloud, proof.SERVER, proof.PORT, "approved") == "connected" and reach(cloud, proof.SERVER, proof.CLOSED, "other") != "connected"
        activate(owner, "cloud", endpoint="reachable")
        # Stall replies on the private helper port only on the disposable WSL host.
        rule = ("INPUT", "-p", "tcp", "-d", "127.0.0.1", "--dport", "12431", "-j", "DROP")
        if paired:
            assert not status(owner)["exposureNotice"]
            def active_assignment():
                return any(row["windows"] and row["role"] == "cloud" and row["active"]
                           for row in status(owner, "assignments"))
            proof_until(active_assignment, "Windows Cloud route was not active before the stall.")
            print("Pausing the paired helper during the approved stream", flush=True)
            proof.run("iptables", "-I", *rule)
        try:
            with unavailable(stall=True) if routing else nullcontext():
                # Hold the same bidirectional connection well past the kernel expiry.
                managed_runtime.run_engine("exec", cloud, PYTHON, "-I", "-c", """
import socket, sys, time
with socket.create_connection((sys.argv[1], int(sys.argv[2])), 5) as stream:
    stream.sendall(b"renew")
    for _ in range(20):
        assert stream.recv(2, socket.MSG_WAITALL) == b"ok"
        time.sleep(.9)
        stream.sendall(b"+")
""", proof.SERVER, str(proof.PORT), timeout=35)
                assert reach(cloud, proof.SERVER, proof.PORT, "renewed") == "connected", "The approved server was not renewed."
                if paired or routing:
                    print("PASS stream and fresh request across three renewals", flush=True)
                    started = time.monotonic()
                    row = status(owner)
                    assert row["running"] and not row.get("launchFailure") and row["exposureNotice"]
                    assert time.monotonic() - started < 10
                    assert not routing or "could not check all Local servers on Ubuntu" in row["exposureNotice"]
                    if paired:
                        assigned, = [s for s in status(owner, "assignments") if s["windows"] and s["role"] == "cloud"]
                        assert not assigned["active"] and assigned.get("connectionIssue") == "check"
                        print("PASS the stalled Windows route closed independently", flush=True)
                    started = time.monotonic()
                    activate(owner, "cloud", endpoint="stop")
                    assert time.monotonic() - started < 30
                    assert not status(owner)["running"]
                    print("PASS Stop during the stalled report", flush=True)
        finally:
            if paired:
                proof.run("iptables", "-D", *rule)
        if paired:
            proof_until(lambda: status(owner, "local")["actionReference"], "Helper did not reconnect.", 90)
            print("PASS paired helper reconnected after the stall", flush=True)
            activate(owner, "cloud")
            proof_until(lambda: not status(owner)["exposureNotice"], "Reconnected report did not clear.")
        code, text = terminal(server_action("cloud-withdraw-servers", True), [])
        assert code == 0, text[-600:]
        activate(owner, "cloud")
        assert reach(cloud, proof.SERVER, proof.PORT, "withdrawn") != "connected" and not remote.got("withdrawn") and not remote.got("unapproved")
        activate(owner, "cloud", endpoint="stop")
        print("PASS one approval opens one server, renews it and closes on withdrawal", flush=True)

        if paired or routing:
            print("PASS an approved stream survived stalled reports and Stop remained available", flush=True)
            return

        # The table outlives the service in every way it can end.
        record = managed_guard.private_record(STATE / CLOUD_TABLE)
        first = tables()
        subprocess.run(["systemctl", "stop", SERVICE], check=True, timeout=200)
        cloud_boundary.verify_stored(record, network["Id"])
        assert tables() == first, "Stopping the service removed the table."
        subprocess.run(["systemctl", "start", SERVICE], check=True, timeout=200)
        second = tables()
        assert len(second) == 1 and second != first
        subprocess.run(["systemctl", "kill", "-s", "KILL", SERVICE], check=True)
        time.sleep(1)
        assert tables() == second, "A crash removed the table."
        proof_until(lambda: tables() and tables() != second and subprocess.run(["systemctl", "is-active", "--quiet", SERVICE]).returncode == 0,
                    "The service did not recover after a crash.", 90)
        print("PASS systemd kept the table across stop, crash and restart of the installed service", flush=True)

        # The owner's terminal dies during online sign-in, while its container is on Cloud's network.
        time.sleep(3)
        replace_private(config, original if original is not None else b"{}", 0o600, managed_runtime.AGENT)
        proof_until(lambda: status(owner)["providerState"] in ("absent", "configured"), "Cloud settings were not reviewed again.")

        def started():
            try:
                identity = managed_guard.private_record(STATE / CLOUD_SETUP)["id"]
                return identity and managed_runtime.inspect("container", identity)["State"]["Running"]
            except (OSError, RuntimeError, ValueError):
                return False
        terminal(operation("cloud-provider-online"), [], kill_after=started)
        left = managed_guard.private_record(STATE / CLOUD_SETUP)["id"]
        assert managed_runtime.inspect("container", left)["State"]["Running"] and len(tables()) == 1, "Expected a surviving, covered container."
        assert reach(left, gateway, proof.PORT, "orphan") != "connected" and not host.got("orphan")
        subprocess.run(["systemctl", "start", SERVICE], check=True, timeout=200)
        assert left not in managed_runtime.run_engine("container", "ls", "--all", "--no-trunc", "--quiet").decode()
        assert not (STATE / CLOUD_SETUP).exists() and not (STATE / "incident.json").exists()
        print("PASS a killed sign-in terminal left a covered container that the service removed", flush=True)
    finally:
        for item in (remote, host):
            if item:
                item.child.kill()
        proof.run("ip", "link", "del", "hcmb0", check=False)
        proof.run("ip", "netns", "del", "hcmboundary", check=False)
        if original is None:
            config.unlink(missing_ok=True)
        else:
            replace_private(config, original, 0o600, managed_runtime.AGENT)


def proof_until(condition, message, seconds=40):
    limit = time.monotonic() + seconds
    while time.monotonic() < limit:
        try:
            if condition():
                return
        except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError):
            pass
        time.sleep(.5)
    raise AssertionError(message)


def windows_helper(owner, command, bind, confirm, activate, status, roles, server_review):
    """Pair the real helper across WSL's own NAT connection. The Windows side answers on stdin and stdout."""
    import sys
    code, port, ollama = sys.stdin.readline().split()
    result, text = terminal(command(owner, "helper-pair"), [("pairing code: ", code)])
    assert result == 0 and "The Windows helper is connected" in text, (result, text[-600:])
    assert code not in json.dumps(status(owner)) and (STATE / HELPER_CODE).stat().st_mode & 0o777 == 0o600
    bind(owner, "windows-lmstudio", int(port))
    confirm(roles["local"], int(port), "installed WSL Windows model marker")
    activate(owner, "local", endpoint="stop")
    subprocess.run(["systemctl", "restart", SERVICE], check=True, timeout=200)
    proof_until(lambda: status(owner, "local")["actionReference"], "The same window did not reconnect after a service restart.", 60)
    activate(owner, "local")
    confirm(roles["local"], int(port), "after service restart")
    activate(owner, "local", endpoint="stop")
    print("PASS the installed service reached LM Studio on Windows 127.0.0.1 through WSL NAT, also after a restart", flush=True)
    server_review(owner, int(port), roles["local"])
    from installed_model_route import installed_assign, confirmed_windows_keys
    def current():
        return [key for key, row in managed_service.windows_candidates(owner.pw_uid, None).items()
                if row["source"] == "windows-ollama" and row["port"] == int(ollama) and row["pid"] == pid]
    for stage in ("CURRENT", "RESTART"):
        print(stage + "-OLLAMA", flush=True)
        pid = int(sys.stdin.readline())
        key, = confirmed_windows_keys(current, 1, "windows-ollama")
        installed_assign(owner, {key: "cloud"})
    assert managed_guard.private_record(managed_service.MODEL_ROUTE)["servers"][key]["authority"]["role"] == "cloud"
    exercise(owner, roles["cloud"], command, activate, status, managed_service.owner_configuration()["agent"]["image"], paired=True)
    installed_assign(owner, {key: "neither"})
    proof_until(lambda: status(owner, "local")["actionReference"], "Helper did not return after withdrawal.", 90)
    activate(owner, "cloud")
    assert not status(owner)["exposureNotice"], "A paired helper should leave no exposure notice."
    print("CLOSE-HELPER", flush=True)
    assert sys.stdin.readline().strip() == "closed"
    proof_until(lambda: (cloud := status(owner))["running"] and cloud["exposureNotice"], "Cloud did not test the network after the helper closed.")
    activate(owner, "cloud", endpoint="stop")
    activate(owner, "cloud")
    proof_until(lambda: "gateway" in (status(owner)["exposureNotice"] or ""), "Missing first limited check.")
    time.sleep(12)
    assert status(owner)["running"], "Cloud stopped although the Windows server is on 127.0.0.1 only."
    activate(owner, "cloud", endpoint="stop")
    assert not status(owner, "local")["actionReference"], "Local was offered without a helper."
    print("PASS Cloud ran with a paired and with a closed helper. Local waited for the helper", flush=True)
