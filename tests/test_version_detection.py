import base64
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch

import official_desktop_inputs
from hcm import desktop_client, inventory, models, versions


class VersionTest(unittest.TestCase):
    @patch("hcm.versions.platform.machine", return_value="x86_64")
    @patch("hcm.versions.fetch")
    def test_linux_desktop_discovery_uses_only_the_vendor_feed(self, fetch, machine):
        path = "/releases/tag/rc.2-v3.7.1/HermesBundled-3.7.1-linux-x86_64.AppImage"
        digest = base64.b64encode(bytes(64)).decode("ascii")
        feed = f"version: 3.7.1\nfiles:\n- url: {path}\n  sha512: {digest}\n  size: 40\npath: {path}\nsha512: {digest}\n"
        fetch.return_value = feed
        self.assertEqual(versions.linux_desktop_release(), {
            "version": "3.7.1", "architecture": "x86_64", "size": 40, "sha512": digest,
            "url": f"https://{versions.HERMES_ASSETS}{path}",
        })
        wrapped = (feed.replace("- url:", "  - url:").replace("  sha512: ", "    sha512:\n      ")
                   .replace("  size:", "    size:").replace("\nsha512: ", "\nsha512:\n  "))
        fetch.assert_called_once_with("hermes-assets.nousresearch.com", "/releases/linux/stable/stable-linux.yml")
        fetch.reset_mock()
        machine.return_value = "aarch64"
        fetch.return_value = wrapped.replace("x86_64", "arm64")
        arm = versions.linux_desktop_release()
        self.assertEqual((arm["architecture"], arm["sha512"]), ("arm64", digest))
        fetch.assert_called_once_with("hermes-assets.nousresearch.com", "/releases/linux/stable/stable-linux-arm64.yml")
        machine.return_value = "x86_64"
        for different in (feed.replace("rc.2", "rc.3", 1), feed.replace("version: 3.7.1", "version: 3.7.0"),
                          feed.replace("3.7.1", "3.7.1-beta"), feed.replace("3.7.1", "0.9.99"), feed.replace("x86_64", "arm64"),
                          feed.replace(path, "https://example.org" + path), feed.replace("rc.2-v3.7.1", ".."),
                          feed.replace("size: 40", "size: 0"), feed.replace("size: 40", "size: 2147483649"),
                          feed.replace(digest, "AAAA"), feed.replace(digest, "!" * 88),
                          feed + "version: 3.7.1\n", feed.replace("files:\n", f"files:\n- url: {path}\n")):
            fetch.return_value = different
            with self.subTest(feed=different), self.assertRaises(ValueError):
                versions.linux_desktop_release()

    @patch("platform.system", return_value="Linux")
    @patch("platform.machine", return_value="x86_64")
    def test_linux_staging_and_install_recheck_only_the_vendor_feed(self, machine, system):
        data = b"synthetic AppImage"
        digest = base64.b64encode(hashlib.sha512(data).digest()).decode("ascii")
        path = "/releases/tag/rc.2-v3.7.1/HermesBundled-3.7.1-linux-x86_64.AppImage"
        feed = (f"version: 3.7.1\nfiles:\n- url: {path}\n  sha512: {digest}\n  size: {len(data)}\n"
                f"path: {path}\nsha512: {digest}\n")
        url = "https://hermes-assets.nousresearch.com" + path
        head = io.BytesIO()
        head.url, head.headers = url, {"Content-Length": str(len(data))}
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            source, metadata, result = state / "app", state / "metadata", state / "result"
            with (patch("sys.argv", ["probe", "--verify-linux", str(source), "--metadata", str(metadata)]),
                  patch.object(official_desktop_inputs, "request", side_effect=[io.BytesIO(data), head]) as request,
                  patch.object(versions, "fetch", side_effect=[feed, feed.replace("rc.2", "rc.3")]) as fetch):
                official_desktop_inputs.main()
                self.assertEqual(source.read_bytes(), data)
                plan = {"source": str(source), "release": json.loads(metadata.read_text())}
                desktop_client.install_package(state, plan, result)
            self.assertEqual(request.call_args_list, [call(url), call(url, method="HEAD")])
            self.assertEqual(fetch.call_args_list, [call("hermes-assets.nousresearch.com",
                                                         "/releases/linux/stable/stable-linux.yml")] * 2)
            outcome = json.loads(result.read_text())
            self.assertEqual(outcome["status"], "failed")
            self.assertIn("changed after review", outcome["message"])
            self.assertFalse((state / desktop_client.DESKTOP_PACKAGES).exists())

    def test_stamp_and_legacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "hermes_cli").mkdir()
            (root / "hermes_cli/__init__.py").write_text('raise Exception()\n__version__ = "1.2.3"\n')
            self.assertEqual(versions.hermes_version(root), "1.2.3")
            stamp = root / "install-stamp.json"
            stamp.write_text('{"baseVersion":"1.2.4"}')
            self.assertEqual(versions.hermes_version(root), "1.2.4")
            for value in ("0.0.0", "1.2.4-beta", None):
                stamp.write_text(json.dumps({"baseVersion": value}))
                self.assertIsNone(versions.hermes_version(root))

    @patch("hcm.versions.platform.machine", return_value="x86_64")
    @patch("hcm.versions.fetch")
    def test_release_sources(self, fetch, machine):
        fetch.return_value = "https://installers.lmstudio.ai/linux/x64/0.4.31-10/LM-Studio-0.4.31-10-x64.AppImage"
        self.assertEqual(versions.check("studio", "0.4.31-9")["status"], "Newer version available")
        fetch.assert_called_once_with("lmstudio.ai", "/download/latest/linux/x64", "HEAD")
        self.assertEqual(versions.check("studio", "0.4.31")["status"], "Comparison unavailable")
        fetch.return_value = fetch.return_value.replace("x64.AppImage", "arm64.AppImage")
        self.assertIsNone(versions.latest("studio"))
        with self.assertRaises(ValueError):
            versions.check("llm", None)
        fetch.return_value = '{"tag_name":"v1.2.9","draft":false,"prerelease":false}'
        self.assertEqual(versions.check("hermes", "1.2.10")["status"], "Installed version is newer")
        self.assertEqual(versions.check("hermes", None)["status"], "Installed version unknown")
        fetch.return_value = fetch.return_value.replace("false", "true")
        self.assertIsNone(versions.latest("hermes"))
        fetch.side_effect = TimeoutError
        self.assertEqual(versions.check("hermes", "1.1.1")["status"], "Check unavailable")
        with self.assertRaises(ValueError):
            versions.check("arbitrary", None)


class UpgradeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def test_docker_reports_baseline_without_a_vendor_lookup(self):
        for api, expected in (("1.43", "Below API baseline"), ("1.44", "Meets API baseline"),
                              ("1.100", "Meets API baseline"), ("", "Cannot verify"), ("unknown", "Cannot verify")):
            self.assertEqual(inventory.docker_compatibility(api), expected)
