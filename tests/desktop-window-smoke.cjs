'use strict';

const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { app } = require('electron');
const { createDesktopWindow } = require('../desktop/native-window.cjs');
const { readSessionReadiness } = require('../desktop/session-readiness.cjs');
const release = require('../desktop/electron-release.json');

app.enableSandbox();
app.on('window-all-closed', () => {});
const home = fs.mkdtempSync(path.join(os.tmpdir(), 'hcm-native-window-'));
app.setPath('userData', path.join(home, 'electron'));

async function smoke() {
    assert.equal(process.versions.electron, release.version);
    const root = path.resolve(__dirname, '..');
    const state = path.join(home, 'state');
    fs.mkdirSync(state, { mode: 0o700 });
    const child = spawn('python3', ['-c',
        'from pathlib import Path; from sys import argv; ' +
        'from hcm.desktop_session import serve_desktop; ' +
        'serve_desktop(Path(argv[1]), Path(argv[2]), "Native Ubuntu")',
        home, state], {
        cwd: root,
        stdio: ['pipe', 'pipe', 'ignore'],
        env: { ...process.env, HOME: home, XDG_CONFIG_HOME: path.join(home, 'config'),
            XDG_DATA_HOME: path.join(home, 'data'), XDG_STATE_HOME: state },
    });
    const exited = once(child, 'exit');
    let ready;
    let window;
    try {
        ready = await readSessionReadiness(child.stdout, {
            distribution: null, pid: child.pid, invalidate: () => { ready = undefined; },
        });
        window = await createDesktopWindow(path.join(root, 'hcm'), () => ready);
        const reported = await window.webContents.executeJavaScript(`(async () => ({
            isolated: typeof process === 'undefined' && typeof require === 'undefined',
            loaded: Boolean(document.querySelector('#hcm-studio')),
            accepted: (await window.hcmDesktop.read('workflow/result')).status,
            refused: (await window.hcmDesktop.read('hcm-update/apply')).status,
        }))()`);
        assert.deepEqual(reported, { isolated: true, loaded: true, accepted: 200, refused: 403 });
    } finally {
        window?.destroy();
        child.stdin.end();
        const started = Date.now();
        const timeout = setTimeout(() => {
            console.error('Electron smoke backend shutdown timed out after %dms (limit 5000ms)', Date.now() - started);
            child.kill('SIGKILL');
        }, 5000);
        try {
            const [code] = await exited;
            assert.equal(code, 0);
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
