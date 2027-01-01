'use strict';
// Separate test entry. Exercise the installed, sandboxed renderer and real host
// modules without adding a diagnostic switch to the packaged application.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const { createHash } = require('node:crypto');
const { execFileSync } = require('node:child_process');
const { setTimeout: delay } = require('node:timers/promises');
const { app, dialog } = require('electron');
const root = path.dirname(process.execPath);
const installed = name => require(path.join(root, 'desktop', name + '.cjs'));
const { startBackend } = installed('backend-process');
// Report why the native picker refused. The product keeps the reason private.
const requests = installed('session-request');
const { importPortableZip, sessionRequest, receivePortableExport } = requests;
let importOutcome = 'not requested';
requests.importPortableZip = async (...args) => {
    try {
        const result = await importPortableZip(...args);
        importOutcome = result.status + ' ' + (result.payload?.error ?? result.payload?.status);
        return result;
    } catch (error) {
        importOutcome = error.code ?? error.message;
        throw error;
    }
};
const { createDesktopWindow, keepDesktopWindow } = installed('native-window');
const { linuxOutput, windowsOutput, windowsOutputParent } = installed('native-output');
const distribution = process.platform === 'win32' ? process.argv[process.argv.findIndex(arg => ['shell', 'continuity'].includes(arg)) + 1] : null;
// Electron shows a modal dialog for a load error, which would hang the job.
process.on('uncaughtException', error => {
    console.error(error.stack);
    app.exit(1);
});
const home = fs.mkdtempSync(path.join(os.homedir(), 'hcm-transfer-'));
function setOwner(directory) {
    if (!distribution) return;
    // PowerShell 7 passes on module folders that Windows PowerShell cannot load.
    const { PSModulePath, ...environment } = process.env;
    execFileSync('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command',
        '$acl = Get-Acl -LiteralPath $env:HCM_TRANSFER_HOME; $acl.SetOwner([Security.Principal.WindowsIdentity]::GetCurrent().User); Set-Acl -LiteralPath $env:HCM_TRANSFER_HOME -AclObject $acl'],
        { env: { ...environment, HCM_TRANSFER_HOME: directory }, windowsHide: true });
}
setOwner(home);
const file = name => path.join(home, name);
const started = Date.now();
const limit = 240000;
const timeout = setTimeout(() => {
    console.error('Installed transfer timed out after ' + (Date.now() - started) + 'ms (limit 240000ms)');
    app.exit(1);
}, limit);
app.enableSandbox();
app.setPath('userData', fs.mkdtempSync(path.join(os.tmpdir(), 'hcm-electron-profile-')));
app.on('window-all-closed', () => {});

// WSL publishes a new loopback listener to Windows after a short delay. The
// application allows six seconds for it, as desktop/main.cjs does here.
async function launch() {
    const backend = await spawnBackend();
    for (const begun = Date.now(); ;) {
        try {
            assert.equal((await sessionRequest(backend.current(), '/api/workflow/result')).status, 200);
            return backend;
        } catch (error) {
            const elapsed = Date.now() - begun;
            if (error.code !== 'HCM_LISTENER_UNAVAILABLE' || !distribution) throw error;
            if (elapsed >= 6000) throw new Error('The private listener timed out after ' + elapsed + 'ms (limit 6000ms)');
            await delay(200);
        }
    }
}

function spawnBackend() {
    const script = path.join(__dirname, 'installed-transfer.py');
    const options = { distribution, direct: !distribution, invalidate() {},
        version: fs.readFileSync(path.join(root, 'VERSION'), 'utf8').trim() };
    if (!distribution) {
        return startBackend('/usr/bin/python3', ['-I', '-B', script, path.join(root, 'backend'), home], options);
    }
    const linux = name => execFileSync('wsl.exe', ['-d', distribution, '--exec', 'wslpath', '-a', name],
        { encoding: 'utf8', windowsHide: true }).trim();
    return startBackend('wsl.exe', ['-d', distribution, '--exec',
        '/home/hcm-launch/.local/state/hcm-package/hcm-package-guard', '--private', '--',
        '/usr/bin/python3', '-I', '-B', linux(script),
        '/home/hcm-launch/.local/share/hermes-container-manager/backend', linux(home)], options);
}

async function exercise() {
    const input = file('fixture.zip');
    const expected = createHash('sha256');
    const count = process.argv.includes('continuity') ? 1 : 257;
    for (let i = 0; i < count; i++) {
        const block = Buffer.alloc(1024 ** 2, i % 251);
        block.writeUInt32LE(i);
        fs.appendFileSync(input, block);
        expected.update(block);
    }
    const digest = expected.digest('hex');
    const original = dialog.showOpenDialog;
    let backend = await launch();
    let window;
    try {
        window = await createDesktopWindow(path.join(root, 'hcm'), () => backend.current());
        keepDesktopWindow(window, () => false);
        const renderer = script => window.webContents.executeJavaScript(script);
        assert.equal(await renderer("typeof require === 'undefined' && typeof process === 'undefined'"), true);
        assert.equal(window.webContents.getLastWebPreferences().sandbox, true);
        const session = backend.current();
        await assert.rejects(sessionRequest({ ...session, certificateSha256: '0'.repeat(64) }, '/api/workflow/result'));
        assert.equal((await sessionRequest({ ...session, token: 'x'.repeat(43) }, '/api/workflow/result')).status, 403);
        dialog.showOpenDialog = async () => ({ canceled: true });
        const pick = () => renderer("window.hcmDesktop.pickPortableZip('portable-inspect')");
        assert.equal((await pick()).status, 'cancelled');
        dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [input] });
        const pending = pick();
        pending.catch(() => {});
        while (!fs.existsSync(file('admitted'))) {
            await Promise.race([delay(50), pending.then(() => assert.fail('Import ended before admission: ' + importOutcome))]);
        }
        window.close();
        assert.equal(window.isVisible(), false);
        assert.equal(window.isDestroyed(), false);
        assert.equal((await sessionRequest(session, '/api/native/quit-check', {})).status, 409);
        fs.writeFileSync(file('release-admitted'), '');
        const choice = await pending;
        assert.equal(choice.status, 'selected');
        assert.deepEqual(Object.keys(choice).sort(), ['id', 'name', 'status']);
        assert.equal(window.isVisible(), false);
        assert.equal(backend.current(), session);
        window.show();
        await renderer('window.hcmDesktop.discardPathInput(' + JSON.stringify(choice.id) + ')');
        const output = file('roundtrip.zip');
        const launcher = path.join(root, 'hcm-desktop.exe');
        const parent = fs.statSync(home, { bigint: true });
        const identity = distribution ? await windowsOutputParent(launcher, output) : [String(parent.dev), String(parent.ino)];
        assert.ok(identity);
        const writer = (size, hash) => {
            assert.equal(hash, digest);
            assert.equal(size, BigInt(count * 1024 ** 2));
            return distribution ? windowsOutput(launcher, output, identity, size, hash) : linuxOutput(output, identity, size, hash);
        };
        const reference = 'a'.repeat(64);
        const result = await receivePortableExport(session, reference, writer);
        assert.deepEqual(result, { status: 200, payload: { status: 'saved' } });
        assert.equal((await receivePortableExport(session, reference, writer)).status, 409);
        const saved = createHash('sha256');
        for await (const chunk of fs.createReadStream(output)) saved.update(chunk);
        assert.equal(saved.digest('hex'), digest);
        // Race a replacement parent and an occupied destination against real writers.
        const directory = file('parent');
        const target = path.join(directory, 'test.zip');
        fs.mkdirSync(directory, { mode: 0o700 });
        setOwner(directory);
        const stat = fs.statSync(directory, { bigint: true });
        const prior = distribution ? await windowsOutputParent(launcher, target) : [String(stat.dev), String(stat.ino)];
        assert.ok(prior);
        const bytes = Buffer.from('abc');
        const hash = createHash('sha256').update(bytes).digest('hex');
        async function attempt(destination, reviewed) {
            const output = distribution ? windowsOutput(launcher, destination, reviewed, 3n, hash)
                : linuxOutput(destination, reviewed, 3n, hash);
            try {
                await output.write(bytes);
                return await output.finish();
            } catch (error) {
                if (error.code !== 'EPIPE') throw error;
                return output.abort();
            }
        }
        fs.writeFileSync(target, 'keep');
        assert.equal((await attempt(target, prior)).status, 'occupied');
        assert.equal(fs.readFileSync(target, 'utf8'), 'keep');
        fs.renameSync(directory, file('original'));
        fs.mkdirSync(directory, { mode: 0o700 });
        setOwner(directory);
        assert.equal((await attempt(target, prior)).status, 'refused');
        assert.equal(fs.existsSync(target), false);
        const acknowledge = current => sessionRequest(current, '/api/transfers/published', { reference, status: 'saved' });
        if (count === 1) assert.equal((await acknowledge(session)).status, 200);
        // Lose the large transfer's publication acknowledgement, then reattach
        // the same renderer. A new session cannot acknowledge or replay it.
        assert.equal(await backend.closeInput(), 0);
        backend = await launch();
        assert.notEqual(backend.current().token, session.token);
        assert.equal((await sessionRequest(backend.current(), '/api/native/quit-check', {})).status, count === 1 ? 200 : 409);
        assert.equal((await acknowledge(backend.current())).status, 409);
        assert.equal((await receivePortableExport(backend.current(), reference, writer)).status, 409);
        assert.equal(await renderer("window.hcmDesktop.read('workflow/result').then(r => r.status)"), 200);
        assert.equal(fs.readFileSync(file('completed'), 'utf8').trim(), digest);
        console.log('PASS installed hide, single completion, pinned round trip and reconnect (' + count + ' MiB)');
    } finally {
        dialog.showOpenDialog = original;
        fs.writeFileSync(file('release-admitted'), '');
        window?.destroy();
        await backend.closeInput();
    }
}

app.whenReady().then(exercise).then(() => app.exit(0), error => {
    console.error(error.stack);
    app.exit(1);
}).finally(() => clearTimeout(timeout));
app.on('quit', () => fs.rmSync(home, { recursive: true, force: true }));
