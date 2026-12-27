"""Disposable Windows hosts only. Keep the fixture programs separate from the real helper."""
from contextlib import ExitStack
import ipaddress
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile

from windows_model_route import Helper, TOKEN, Vendor
from wsl_windows_foundation import DISTRO, SOURCE, link_fixture


def stop_parent(process, finished):
    # A surviving worker can inherit the writer handle even when its own
    # standard streams are redirected. EOF must wait until after END-WORKER.
    process.terminate()
    process.wait(timeout=10)
    finished.append(process)


def deliveries(finished):
    return [line for process in finished for line in process.communicate(timeout=10)[0].splitlines()]


def end_worker(marker):
    pid = int(marker.read_text())
    import ctypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = ctypes.c_void_p(kernel.OpenProcess(0x100000, False, pid))
    assert handle.value
    try:
        assert kernel.WaitForSingleObject(handle, 0) == 258
        Path(str(marker) + ".done").touch()
        assert kernel.WaitForSingleObject(handle, 5000) == 0
    finally:
        kernel.CloseHandle(handle)
    return pid


def exercise(root, check_worker=False):
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    llama, ollama = root / "llama-server.exe", root / "ollama.exe"
    subprocess.run([compiler, "/nologo", "/platform:x64", "/out:" + str(llama),
                    Path(__file__).with_name("WindowsServerFixture.cs")], check=True, timeout=30)
    shutil.copyfile(llama, ollama)
    models = root / "models"
    models.mkdir()
    cold = models / "cold.gguf"
    cold.touch()
    with ExitStack() as sockets:
        ports = []
        for _ in range(3):
            sock = sockets.enter_context(socket.socket())
            sock.bind(("127.0.0.1", 0))
            ports.append(str(sock.getsockname()[1]))
    programs = {
        "windows-ollama": [[ollama, "serve"]],
        "windows-llama-cpp": [[llama, "--port", ports[1], "--model", cold],
                              [llama, "--port", ports[2], "--offline", "--models-dir", models, "--api-key", TOKEN]],
    }
    marker = root / "worker.pid"
    finished = {port: [] for port in ports}
    with ExitStack() as work:
        running = {name: {} for name in programs}

        def start(name):
            group = running[name]
            assert not group
            for args in programs[name]:
                port = ports[0] if args[0] == ollama else args[2]
                process = work.enter_context(subprocess.Popen(
                    args, cwd=root, stdout=subprocess.PIPE, text=True,
                    env={**os.environ, "HCM_TEST_WORKER": str(marker), "OLLAMA_HOST": "127.0.0.1:" + ports[0]}))
                work.callback(process.kill)
                assert process.stdout.readline().strip() == "ready"
                group[port] = process

        if check_worker:
            from http.client import HTTPConnection
            start("windows-ollama")
            client = HTTPConnection("127.0.0.1", int(ports[0]), timeout=10)
            try:
                client.request("POST", "/v1/embeddings", b'{"model":"small:7b"}')
                response = client.getresponse()
                assert response.status == 200 and response.read()
            finally:
                client.close()
            stop_parent(running["windows-ollama"].pop(ports[0]), finished[ports[0]])
            try:
                start("windows-ollama")
            finally:
                end_worker(marker)
            assert deliveries(finished[ports[0]]) == ["small:7b"]
            print("PASS replacement bound the same port while the native worker survived")
            return

        studio = root / "windows-lmstudio"
        studio.mkdir()
        vendor = Vendor("windows-lmstudio", studio)
        work.callback(vendor.stop)
        link_fixture(root, vendor.port)
        # The owner confirms all four programs at the initial console prompt.
        # Subsequent starts reuse the same program, digest and port.
        for name in programs:
            start(name)
        helper = Helper("powershell.exe", 12431, profile=root)
        work.callback(helper.stop)
        inside = work.enter_context(subprocess.Popen(
            ["wsl.exe", "--distribution", DISTRO, "--user", "root", "--cd", SOURCE, "--exec", "python3",
             "tests/installed_model_route.py", "--windows-servers", "hcm-browser-owner"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, errors="replace"))
        work.callback(inside.kill)
        print(helper.code, *ports, vendor.port, file=inside.stdin, flush=True)
        for line in inside.stdout:
            print(line, end="", flush=True)
            command, _, name = line.strip().partition(" ")
            if command == "END-WORKER":
                pid = end_worker(marker)
                print(pid, file=inside.stdin, flush=True)
                continue
            if command == "REPLACE-STUDIO":
                vendor.stop()
                address = ipaddress.IPv4Address(name)
                assert address.is_private and not address.is_loopback and not address.is_unspecified
                # Only on the disposable host's private WSL adapter. No accept or application data.
                replacement = work.enter_context(socket.socket())
                replacement.bind((str(address), vendor.port))
                replacement.listen()
                print("replaced", file=inside.stdin, flush=True)
                continue
            if name not in programs:
                continue
            if command == "START":
                if not running[name]:
                    start(name)
                print(*(child.pid for child in running[name].values()), file=inside.stdin, flush=True)
            elif command == "STOP":
                assert running[name]
                for port, process in running[name].items():
                    stop_parent(process, finished[port])
                running[name].clear()
                print("stopped", file=inside.stdin, flush=True)
        assert inside.wait(30) == 0 and not any(running.values())
        received = [deliveries(group) for group in finished.values()]
    # One original embedding and three each in the two- and three-server runs.
    assert received == [["small:7b", "small:7b", "remote"], ["same:7b"] * 7, ["same:7b"] * 7], received
    assert vendor.seen() == ["Windows server check"] * 6
    print("PASS native Windows Ollama and llama.cpp process replacement and exact deliveries", flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        exercise(Path(directory).resolve(), check_worker=sys.argv[1:] == ['--check-worker'])
