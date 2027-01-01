import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from hcm.desktop_client import HERMES_ASSETS
from hcm.desktop_session import session_tls
from hcm.native_input import file_identity, input_length, local_input, send_input, terminal_input, transfer_listener
from hcm.server import LocalServer


class NativeInputTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)

    def test_length_parser_and_owner_only_descriptor(self):
        self.assertEqual(input_length(str(2**63 - 1), "portable-zip"), 2**63 - 1)
        self.assertEqual(input_length(str(2 * 1024**3), "appimage"), 2 * 1024**3)
        for raw, consumer in (("0", "appimage"), ("+8", "backup-key"), ("01", "backup-key"),
                              ("1025", "backup-key"), (str(2**63), "portable-zip"), ("1", "unknown")):
            with self.subTest(raw=raw, consumer=consumer), self.assertRaises(ValueError):
                input_length(raw, consumer)
        key = self.root / "fixture.key"
        key.write_bytes(b"fixture")
        key.chmod(0o600)
        entry = local_input("backup-key", key.name, "7", str(key), file_identity(key.stat()))
        with entry.open() as stream:
            self.assertEqual(stream.read(), b"fixture")
        key.chmod(0o644)
        with self.assertRaises(ValueError):
            local_input("backup-key", key.name, "7", str(key), file_identity(key.stat()))
        with self.assertRaises(ValueError), entry.open():
            self.fail("The prior selection must be refused after a mode change.")
        linked = self.state / "linked"
        linked.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(OSError):
            local_input("backup-key", key.name, "7", str(linked / key.name), file_identity(key.stat()))

    def test_terminal_receives_a_read_only_descriptor_for_the_selected_zip(self):
        path = self.root / "external.zip"
        path.write_bytes(b"private fixture")
        selected = local_input("portable-zip", path.name, str(path.stat().st_size), str(path),
                               file_identity(path.stat()))
        code = "e" * 64
        with transfer_listener(code) as listener, selected.open() as source:
            thread = threading.Thread(target=send_input, args=(listener, source))
            thread.start()
            try:
                with terminal_input(code) as reviewed:
                    self.assertEqual(reviewed.read(), b"private fixture")
                    with self.assertRaises(OSError):
                        os.write(reviewed.fileno(), b"x")
            finally:
                thread.join(3)
            self.assertFalse(thread.is_alive())

    @unittest.skipUnless(shutil.which("node"), "Node is required for the pinned transfer transport")
    def test_appimage_transfer_is_bound_to_review_and_single_use(self):
        data = b"exact official fixture bytes"
        architecture = "arm64" if os.uname().machine == "aarch64" else "x86_64"
        name = f"HermesBundled-1.10.0-linux-{architecture}.AppImage"
        file = self.root / name
        file.write_bytes(data)
        release = {"version": "1.10.0", "architecture": architecture, "size": len(data),
                   "sha512": base64.b64encode(hashlib.sha512(data).digest()).decode(),
                   "url": f"https://{HERMES_ASSETS}/releases/tag/v1.10.0/{name}"}
        self.enterContext(patch("hcm.server.versions.linux_desktop_release", return_value=release))
        script = """
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const { importAppImage, sessionRequest } = require('./desktop/session-request.cjs');
const { session, name, path, size, identity, streaming } = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
async function main() {
    const handle = streaming ? await fs.open(path, 'r') : undefined;
    const selection = {path, size, identity, handle, unchanged: async () => true};
    const reference = 'a'.repeat(64);
    const post = (route, body) => sessionRequest(session, '/api/' + route, body);
    try {
        const selected = await importAppImage(session, reference, 'install', name, selection);
        assert.deepEqual(selected, {status: 201, payload: {status: 'selected'}});
        assert.equal((await post('desktop/plan', {operation: 'update', source: reference})).status, 409);
        assert.equal((await post('desktop/plan', {operation: 'install', source: path})).status, 409);
        const plan = await post('desktop/plan', {operation: 'install', source: reference});
        assert.equal(plan.status, 200, JSON.stringify(plan));
        assert.equal(plan.payload.source, reference);
        assert.ok(!JSON.stringify(plan).includes(path));
        assert.equal((await post('transfers/discard', {reference})).status, 200);
        assert.equal((await post('desktop/apply', {code: plan.payload.code})).status, 409);
        const replay = await importAppImage(session, reference, 'install', name, selection)
            .catch((error) => {
                assert.ok(['EPIPE', 'ECONNRESET'].includes(error.code), error.message);
                return {status: 409};
            });
        assert.equal(replay.status, 409);
        if (!streaming) {
            const stale = 'b'.repeat(64);
            assert.equal((await importAppImage(session, stale, 'install', name, selection)).status, 201);
            await fs.writeFile(path, Buffer.alloc(size));
            assert.equal((await post('desktop/plan', {operation: 'install', source: stale})).status, 409);
        }
    } finally {
        await handle?.close();
    }
}
main().catch((error) => { process.stderr.write(error.stack); process.exitCode = 1; });
"""
        for streaming, platform in ((True, "Ubuntu WSL2"), (False, "Native Ubuntu")):
            with self.subTest(platform=platform):
                context, pin = session_tls()
                server = self.enterContext(LocalServer(self.root, self.state, platform, desktop_tls=context))
                listener = threading.Thread(target=server.serve_forever)
                listener.start()
                self.addCleanup(listener.join, 3)
                self.addCleanup(server.shutdown)
                result = subprocess.run(["node", "-e", script], text=True, capture_output=True, timeout=15,
                                        input=json.dumps({"session": {"port": server.server_port, "token": server.token,
                                                                     "certificateSha256": pin},
                                                          "name": name, "path": str(file), "size": len(data),
                                                          "identity": file_identity(file.stat()), "streaming": streaming}))
                self.assertEqual(result.returncode, 0, result.stderr)
