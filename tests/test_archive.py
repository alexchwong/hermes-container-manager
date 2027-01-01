import pathlib
import runpy
import subprocess
import sys
import tempfile
import unittest
import zipfile


class ArchiveTest(unittest.TestCase):
    def test_local_candidate_uses_manifest_and_executable_launcher(self):
        script = pathlib.Path(__file__).resolve().parents[1] / "tools/build-zip.py"
        builder = runpy.run_path(str(script))
        with tempfile.TemporaryDirectory() as directory:
            destination = pathlib.Path(directory) / "hermes.zip"
            builder["build"](destination)
            with zipfile.ZipFile(destination) as archive:
                self.assertIsNone(archive.testzip())
                self.assertEqual(tuple(archive.namelist()), builder["MANIFEST"])
                self.assertTrue(archive.getinfo("hermes-config-manager").external_attr >> 16 & 0o111)
                self.assertTrue(all(not name.startswith(".") for name in archive.namelist()))
                self.assertFalse(any("spawn-agent" in name or name.endswith("/hermes-agent-setup")
                                     for name in archive.namelist()))
                self.assertIn("hcm/managed_service.py", archive.namelist())
                for variant in ("cloud-blue", "local-red"):
                    for size in (48, 256):
                        png = archive.read(f"hcm/icons/hermes-{variant}-{size}.png")
                        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
                        self.assertEqual(png[16:24], size.to_bytes(4, "big") * 2)
                for name in archive.namelist():
                    if name.endswith(".py"):
                        compile(archive.read(name), name, "exec")
                archive.extractall(directory)
            # Exercise startup using only the archived modules and a disposable home.
            subprocess.run([sys.executable, "-I", "-c", """
from pathlib import Path
import sys
from unittest.mock import patch
import runpy
sys.path.insert(0, str(Path.cwd()))
from hcm import server

state = Path("state")
state.mkdir(mode=0o700)
with patch.object(server.LocalServer, "serve_forever") as loop:
    assert runpy.run_path(sys.argv[1])["serve"](Path.cwd(), state.resolve(), "Ubuntu") is False
    loop.assert_called_once_with()
""", str(pathlib.Path(__file__).with_name("browser_fixture.py"))], cwd=directory, check=True, stdout=subprocess.DEVNULL, timeout=15)

    def test_packaged_session_assets(self):
        script = pathlib.Path(__file__).resolve().parents[1] / "tools/build-zip.py"
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "candidate.zip"
            runpy.run_path(str(script))["build"](path)
            with zipfile.ZipFile(path) as archive:
                self.assertFalse(any(n.startswith("tests/") or "workflow_client" in n or
                                     "spec_" in n or n.endswith(".pdf") for n in archive.namelist()))
                archive.extractall(directory)
            subprocess.run([sys.executable, "-I", "-c", """
import os, runpy, sys, threading, urllib.request, urllib.error
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
from hcm import server
assert Path(server.__file__).resolve().parent == Path.cwd() / "hcm"
fixture = runpy.run_path(sys.argv[1])
state = Path.cwd() / "state"
state.mkdir(mode=0o700)
for old_asset in ("index.html", "app.js", "style.css", "assignments.js"):
    Path("hcm", old_asset).unlink(missing_ok=True)
for selector in (None, "preserved"):
    os.environ.pop("HCM_UI", None)
    if selector:
        os.environ["HCM_UI"] = selector
    with fixture["browser_server"](Path.cwd(), state, "Ubuntu WSL2") as app:
        threading.Thread(target=app.serve_forever, daemon=True).start()
        base = "http://" + app.authority
        url = base + "/#" + app.token
        with fixture["session_handoff"](state, url):
            os.environ["HCM_UI"] = "manager" if selector else "preserved"
            assert fixture["live_session"](state) == url
            files = {name: name for name in ("manager.js", "manager.css", "manager_base.css", "manager_assignments.js")}
            files[""] = "manager.html"
            for name, expected in files.items():
                with urllib.request.urlopen(base+"/"+name) as reply:
                    assert reply.read() == Path("hcm",expected).read_bytes()
                    assert "script-src 'self'" in reply.headers["Content-Security-Policy"]
                    assert reply.headers["Cache-Control"] == "no-store"
            helper = "hermes-config-manager-windows.ps1"
            assert urllib.request.urlopen(base+"/"+helper).read() == Path(helper).read_bytes()
            for target, origin in [("/app.js", base), ("/", "https://invalid.example")]:
                try:
                    urllib.request.urlopen(urllib.request.Request(base+target,headers={"Origin":origin}))
                    raise AssertionError("unexpected asset access")
                except urllib.error.HTTPError as error:
                    assert error.code == (404 if origin == base else 403)
        app.shutdown()
""", str(pathlib.Path(__file__).with_name("browser_fixture.py"))], cwd=directory, check=True, timeout=20)
