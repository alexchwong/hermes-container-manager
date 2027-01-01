"""Refuse packaged self-replacement. Run only in a disposable Ubuntu owner home."""
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import zipfile

from workflow_client import WorkflowClient


TRANSPORT = '''
import base64, hashlib, io, json, platform, urllib.request
from pathlib import Path
from hcm import versions
def fetch(host, path):
    if path == versions.HERMES_RELEASE_PATH:
        return json.dumps(dict(draft=False, prerelease=False, tag_name="v9.0.0"))
    if host == versions.HERMES_ASSETS:
        arch = "arm64" if platform.machine() == "aarch64" else "x86_64"
        link = f"/releases/tag/v3.7.1/HermesBundled-3.7.1-linux-{arch}.AppImage"
        digest = base64.b64encode(bytes(64)).decode("ascii")
        return f"version: 3.7.1\\nfiles:\\n- url: {link}\\n  sha512: {digest}\\n  size: 40\\npath: {link}\\nsha512: {digest}\\n"
    raise AssertionError("Service review must not download HCM.")
versions.fetch = fetch
'''


def session(process):
    for _ in range(4):
        if not select.select([process.stdout], [], [], 45)[0]:
            raise TimeoutError("Packaged server did not start.")
        line = process.stdout.readline().decode().strip()
        if line.startswith("http://127.0.0.1:"):
            return WorkflowClient(line)
    raise AssertionError("Fixture did not publish its private session.")


def run(source, expected):
    home = Path.home()
    app = home / ".local/share/hermes-config-manager"
    assert not app.exists() and os.getuid() != 0
    # Ubuntu can create ~/.local group-writable when the runner provisions the state tree.
    # Only the disposable test owner may prepare this private installation.
    app.mkdir(mode=0o700, parents=True)
    for directory in (app.parent.parent, app.parent):
        assert directory.resolve(strict=True) == directory and directory.stat().st_uid == os.getuid()
        directory.chmod(0o700)
    with tempfile.TemporaryDirectory() as directory, zipfile.ZipFile(source) as package:
        transport = Path(directory)
        (transport / "sitecustomize.py").write_text(TRANSPORT)
        package.extractall(app)
        (app / "hermes-config-manager").chmod(0o755)
        original = {name:(app / name).read_bytes() for name in package.namelist() if not name.endswith("/")}
        env = dict(os.environ, PYTHONPATH=str(transport) + ":" + str(app), PYTHONDONTWRITEBYTECODE="1")
        process = subprocess.Popen([sys.executable, Path(__file__).with_name("browser_fixture.py"), app], env=env,
                                   stdout=subprocess.PIPE, bufsize=0)
        try:
            first = session(process)
            for route in ("plan", "apply"):
                try:
                    first.request("hcm-update/" + route, {})
                except RuntimeError as error:
                    assert "(404)" in str(error)
                else:
                    raise AssertionError("Retired replacement route accepted")
            plan = first.request("workflow/plan", {"operation": "upgrade"})
            assert plan["stage"] == expected
            assert all(step["kind"] != "hcm" for step in plan["steps"])
            assert any(step.get("operation") == "update" for step in plan["steps"])
            assert first.request("workflow/cancel", {"code":plan["code"]})["status"] == "cancelled"
            assert process.poll() is None and all((app / name).read_bytes() == data for name,data in original.items())
            print("PASS replacement refused, package intact and service review cancelled")
        finally:
            process.terminate()
            process.wait(timeout=20)


if __name__ == "__main__":
    run(Path(sys.argv[1]), sys.argv[2])
