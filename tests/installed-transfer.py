"""Test-only producer and admission barrier around the installed native transport."""
import hashlib
import os
from pathlib import Path
import shutil
import sys
import time
from types import SimpleNamespace
from unittest.mock import patch

package, control = map(Path, sys.argv[1:])
sys.path.insert(0, str(package))
from hcm import native_input, server
from hcm.desktop_session import serve_desktop
from hcm.native_output import PortableExport
from hcm.privilege import write_record


def barrier(name):
    (control / name).touch(exist_ok=False)
    started = time.monotonic()
    while not (control / ("release-" + name)).exists():
        elapsed = time.monotonic() - started
        if elapsed > 60:
            raise RuntimeError(f"{name} barrier timed out after {elapsed:.1f}s (limit 60s)")
        time.sleep(.05)


reply = server.Handler.reply


def observe(handler, status, *args, **kwargs):
    if handler.path == "/api/transfers/import" and status == 201:
        # Use the actual selected descriptor. Only the protected ZIP producer
        # is replaced here. Never interpret or execute the synthetic payload.
        (operation, item), = handler.server.native_inputs.values()
        assert operation == "portable-inspect" and item.consumer == "portable-zip"
        barrier("admitted")
        record = state / ("privilege-" + "a"*64 + ".json")
        with item.open() as source:
            size = os.fstat(source.fileno()).st_size
            digest = hashlib.file_digest(source, "sha256").hexdigest()
            source.seek(0)
            transfer = PortableExport.stage("a"*64, record, state, size)
            handler.server.native_export = transfer
            shutil.copyfileobj(source, transfer.file, 1024**2)
            transfer.file.flush()
        write_record(record, {"status": "verified", "nativeExport": transfer.reference,
                              "portable": {"id": "b"*32, "size": size, "digest": digest, "exported": False}},
                     durable=True)
        transfer.ready.set()
        with (control / "completed").open("a") as proof:
            print(digest, file=proof)
    return reply(handler, status, *args, **kwargs)


server.Handler.reply = observe
# Reconnect to the same receipt directory, including across the WSL bridge.
assert control.name.startswith("hcm-transfer-")
home = Path.home() / (".fixture-" + control.name)
state = home / "state"
restart = (control / "completed").exists()
if not restart:
    home.mkdir(mode=0o700)
    state.mkdir(mode=0o700)
    with patch("os.fstatvfs", return_value=SimpleNamespace(f_bavail=1, f_frsize=4096)):
        try:
            native_input.streamed_input("portable-zip", "test.zip", "4096", None, state, None, required_space=1)
        except ValueError as error:
            assert "available space" in str(error)
        else:
            raise AssertionError("Staging ignored shared scratch space")
else:
    assert home.resolve(strict=True) == home and state.resolve(strict=True) == state
    assert (state / ("privilege-" + "a"*64 + ".json")).is_file()
os.environ["XDG_DATA_HOME"] = str(home / ".local/share")
serve_desktop(home, state, "WSL2 Ubuntu" if os.environ.get("WSL_DISTRO_NAME") else "Native Ubuntu")
if restart:
    shutil.rmtree(home)
