'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { setTimeout: delay } = require('node:timers/promises');
const { app, dialog, ipcMain } = require('electron');
const { createDesktopWindow, keepDesktopWindow, officialLink } = require('../desktop/native-window.cjs');
const { startBackend } = require('../desktop/backend-process.cjs');
const release = require('../desktop/electron-release.json');

app.enableSandbox();
app.on('window-all-closed', () => {});
const home = fs.mkdtempSync(path.join(os.tmpdir(), 'hcm-native-window-'));
app.setPath('userData', path.join(home, 'electron'));

async function waitForBackendReply(filename) {
    const started = Date.now();
    while (Date.now() - started < 5000) {
        if (fs.existsSync(filename)) return;
        await delay(20);
    }
    assert.fail('Backend reply did not reach the hide fixture after ' + (Date.now() - started) + 'ms (limit 5000ms)');
}

async function smoke() {
    assert.equal(process.versions.electron, release.version);
    const notes = 'https://github.com/alexchwong/hermes-container-manager/releases/tag/v1.2.3';
    assert.equal(officialLink(notes), notes);
    for (const target of [
        notes + '?token=not-allowed', notes + '#fragment', notes.replace('github.com', 'wrong.example'),
        notes.replace('https://', 'https://user@'), notes.replace('https:', 'http:'), 'file:///tmp/canary',
        'https://github.com/alexchwong/hermes-container-manager/releases/download/v1.2.3/candidate.exe',
    ]) assert.equal(officialLink(target), null);
    const root = path.resolve(__dirname, '..');
    const state = path.join(home, 'state');
    fs.mkdirSync(state, { mode: 0o700 });
    const hold = path.join(home, 'hold-reply');
    const admitted = path.join(home, 'admitted-replies');
    const releaseReply = path.join(home, 'release-reply');
    const backend = await startBackend('python3', ['-c',
`from pathlib import Path
from sys import argv
import time
from unittest.mock import Mock
from hcm import application_update, versions
from hcm.desktop_session import serve_desktop
from hcm.server import Handler

application_update.stable_release_metadata = Mock(return_value=({}, "v1.2.3"))
versions.linux_desktop_release = Mock(side_effect=ValueError("offline fixture"))
home, state, hold, admitted, released = map(Path, argv[1:])
reply = Handler.reply

def delayed_reply(handler, status, *args, **kwargs):
    if handler.path == "/api/workflow/result" and hold.exists():
        with admitted.open("a") as log:
            log.write("reply admitted\\n")
        started = time.monotonic()
        while not released.exists():
            elapsed = time.monotonic() - started
            if elapsed >= 10:
                raise TimeoutError(f"Hide fixture held a backend reply for {elapsed:.2f}s (limit 10s)")
            time.sleep(0.02)
    return reply(handler, status, *args, **kwargs)

Handler.reply = delayed_reply
serve_desktop(home, state, "Native Ubuntu")
`,
        home, state, hold, admitted, releaseReply], {
        cwd: root, distribution: null, direct: true, invalidate: () => {},
        version: fs.readFileSync(path.join(root, 'VERSION'), 'utf8').trim(),
        env: { ...process.env, HOME: home, XDG_CONFIG_HOME: path.join(home, 'config'),
            XDG_DATA_HOME: path.join(home, 'data'), XDG_STATE_HOME: state },
    });
    let window;
    try {
        ipcMain.handle('hcm:pick-backup-output', () => {});
        try {
            await assert.rejects(createDesktopWindow(path.join(root, 'hcm'), () => backend.current()), /second handler/i);
        } finally {
            ipcMain.removeHandler('hcm:pick-backup-output');
        }
        for (let cycle = 0; cycle < 2; cycle++) {
            const first = await createDesktopWindow(path.join(root, 'hcm'), () => backend.current());
            first.destroy();
        }
        let simulateReplacement = false;
        let available = true;
        window = await createDesktopWindow(path.join(root, 'hcm'),
            () => available ? backend.current() : undefined,
            () => { if (simulateReplacement) available = false; });
        const reported = await window.webContents.executeJavaScript(`(async () => ({
            isolated: typeof process === 'undefined' && typeof require === 'undefined',
            loaded: Boolean(document.querySelector('#hcm-studio')),
            accepted: (await window.hcmDesktop.read('workflow/result')).status,
            refused: (await window.hcmDesktop.read('hcm-update/apply')).status,
            absentService: (await window.hcmDesktop.read('files/status?store=library&path=')).status,
            refusedPath: (await window.hcmDesktop.read('files/status?store=library&path=folder')).status,
            refusedTraversal: (await window.hcmDesktop.readStore('preview', 'safe', 'folder/../canary.txt')).status,
            scopedList: (await window.hcmDesktop.readStore('list', 'library', 'Research & notes')).status,
            refusedDownload: (await window.hcmDesktop.readStore('download', 'imports', 'fixture.txt')).status,
            refusedLibraryWrite: (await window.hcmDesktop.changeStore('move', 'library', 'folder', {items: []})).status,
            refusedTransfer: (await window.hcmDesktop.change('transfers/import', {path: '/tmp/canary'})).status,
            refusedDesktopPath: (await window.hcmDesktop.change('desktop/plan', {operation: 'install', source: '/tmp/canary'})).status,
            scopedMove: (await window.hcmDesktop.changeStore('move', 'safe', 'folder', {items: []})).status,
            refusedSelfUpgrade: (await window.hcmDesktop.change('hcm-update/plan', {})).status,
            refusedPurgeOnUninstall: (await window.hcmDesktop.change('managed/plan',
                {operation: 'remove-managed', removalMode: 'purge'})).status,
            unreviewedApply: (await window.hcmDesktop.change('docker/apply', {code: 'a'.repeat(64)})).status,
        }))()`);
        assert.deepEqual(reported, { isolated: true, loaded: true, accepted: 200, refused: 403,
            absentService: 503, refusedPath: 403, refusedTraversal: 403, scopedList: 503, refusedDownload: 403,
            refusedLibraryWrite: 403, refusedTransfer: 403, refusedDesktopPath: 403, scopedMove: 503,
            refusedSelfUpgrade: 403, refusedPurgeOnUninstall: 403, unreviewedApply: 409 });
        simulateReplacement = true;
        assert.equal(await window.webContents.executeJavaScript(
            "window.hcmDesktop.read('discovery').then(result => result.status)"
        ), 503);
        simulateReplacement = false;
        available = true;
        const terminal = await window.webContents.executeJavaScript(`(() => {
            globalThis.hcmTerminalAttention(true);
            const text = document.querySelector('dialog[open] #progress-terminal')?.textContent;
            globalThis.hcmTerminalAttention(false);
            return { text, finished: !document.querySelector('dialog[open]') };
        })()`);
        assert.deepEqual(terminal, { text: 'Look in the new terminal window.', finished: true });
        const picked = path.join(home, 'native-picker-fixture.txt');
        fs.writeFileSync(picked, 'synthetic upload');
        const openDialog = dialog.showOpenDialog;
        dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [picked] });
        try {
            const choice = await window.webContents.executeJavaScript("window.hcmDesktop.pickStoreFiles('safe', 'fixture')");
            assert.equal(choice.status, 'selected');
            assert.equal(choice.files[0].name, 'native-picker-fixture.txt');
            assert.deepEqual(Object.keys(choice.files[0]).sort(), ['id', 'name']);
            assert.equal(window.hasPendingFileSelection(), true);
            await window.webContents.executeJavaScript(`window.hcmDesktop.discardStoreFiles([${JSON.stringify(choice.files[0].id)}])`);
            assert.equal(window.hasPendingFileSelection(), false);
        } finally {
            dialog.showOpenDialog = openDialog;
        }
        const officialName = 'HermesBundled-1.10.0-linux-x86_64.AppImage';
        const appimage = path.join(home, officialName);
        fs.writeFileSync(appimage, 'synthetic AppImage');
        dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [appimage] });
        try {
            const choice = await window.webContents.executeJavaScript("window.hcmDesktop.pickAppImage('install')");
            assert.equal(choice.status, 'selected');
            assert.equal(choice.name, officialName);
            assert.deepEqual(Object.keys(choice).sort(), ['id', 'name', 'status']);
            assert.equal(window.hasPendingFileSelection(), true);
            await window.webContents.executeJavaScript(`window.hcmDesktop.discardPathInput(${JSON.stringify(choice.id)})`);
            assert.equal(window.hasPendingFileSelection(), false);
        } finally {
            dialog.showOpenDialog = openDialog;
        }
        let mayHide = false;
        keepDesktopWindow(window, () => false, () => mayHide);
        window.close();
        assert.equal(window.isVisible(), true);
        const original = backend.current();
        fs.writeFileSync(hold, '');
        const inFlight = window.webContents.executeJavaScript("window.hcmDesktop.read('workflow/result')");
        inFlight.catch(() => {});
        await waitForBackendReply(admitted);
        mayHide = true;
        window.close();
        assert.equal(window.isDestroyed(), false);
        assert.equal(window.isVisible(), false);
        assert.equal(backend.current(), original);
        fs.writeFileSync(releaseReply, '');
        assert.equal((await inFlight).status, 200);
        assert.equal(window.isVisible(), false);
        assert.equal(fs.readFileSync(admitted, 'utf8'), 'reply admitted\n');
        fs.unlinkSync(hold);
        window.show();
        assert.equal(await window.webContents.executeJavaScript(
            "window.hcmDesktop.read('workflow/result').then(result => result.status)"
        ), 200);
    } finally {
        fs.writeFileSync(releaseReply, '');
        window?.destroy();
        const started = Date.now();
        let timeout;
        try {
            const code = await Promise.race([
                backend.closeInput(),
                new Promise((_resolve, reject) => {
                    timeout = setTimeout(() => reject(new Error(
                        'Electron smoke backend shutdown timed out after ' + (Date.now() - started) + 'ms (limit 5000ms)',
                    )), 5000);
                }),
            ]);
            assert.equal(code, 0);
            assert.equal(backend.isStopped(), true);
            assert.equal(backend.current(), undefined);
        } finally {
            clearTimeout(timeout);
        }
    }
}

app.whenReady().then(smoke).then(() => {
    console.log('PASS sandboxed Electron window renders HCM and permits only the scoped backend read');
    app.exit(0);
}).catch((error) => {
    console.error(error.message);
    app.exit(1);
});
app.on('quit', () => fs.rmSync(home, { recursive: true, force: true }));
