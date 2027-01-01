'use strict';

const { app, dialog, Menu } = require('electron');
const { execFile } = require('node:child_process');
const fs = require('node:fs/promises');
const path = require('node:path');
const { randomUUID } = require('node:crypto');
const { setTimeout: delay } = require('node:timers/promises');
const { promisify } = require('node:util');
const { startBackend } = require('./backend-process.cjs');
const { createDesktopWindow, keepDesktopWindow } = require('./native-window.cjs');
const { sessionRequest } = require('./session-request.cjs');
const { discoverRegistrations, eligibleRegistration, findRegistration, preferredRegistration,
    shortcutRegistration } = require('./wsl-registration.cjs');

const execFileAsync = promisify(execFile);
const TITLE = 'Hermes Container Manager';
function startupCheckpoint(stage) {
    if (process.env.HCM_STARTUP_DIAGNOSTICS === '1') {
        process.stderr.write('HCM startup: ' + stage + '\n');
    }
}
const LINUX_ROOT = '/usr/lib/hermes-container-manager';
const PYTHON_ENTRY = 'import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module("hcm.desktop_session",run_name="__main__")';
const WSL_ENTRY = [
    'from pathlib import Path', 'import base64,os,stat,sys',
    'diagnostic=sys.argv[2:]==["--startup-diagnostics"]',
    'if diagnostic: print("HCM startup: WSL bootstrap",file=sys.stderr,flush=True)',
    'home=Path.home()',
    'guard=home/".local/state/hcm-package/hcm-package-guard"',
    'info=guard.lstat()',
    'if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:',
    '    sys.exit("Repair the private HCM package in this Ubuntu distribution.")',
    'backend=home/".local/share/hermes-container-manager/backend"',
    'entry=base64.b64decode(sys.argv[1]).decode("ascii")',
    'if diagnostic: print("HCM startup: WSL guard entry",file=sys.stderr,flush=True)',
    'os.execv(guard,[str(guard),"--private","--","/usr/bin/python3","-I","-B","-c",entry,str(backend),*sys.argv[2:]])',
].join('\n');

app.enableSandbox();
app.setPath('userData', path.join(app.getPath('appData'), 'hermes-container-manager'));

async function privateJson(filename) {
    try {
        const info = await fs.lstat(filename);
        if (!info.isFile() || info.size > 8192) {
            throw new Error('A saved HCM selection could not be verified. Review it before reopening HCM.');
        }
        const record = JSON.parse((await fs.readFile(filename, 'utf8')).replace(/^\uFEFF/, ''));
        if (!record || typeof record !== 'object' || Array.isArray(record)) {
            throw new Error('The saved HCM selection has an unexpected format.');
        }
        return record;
    } catch (error) {
        if (error.code === 'ENOENT') return null;
        throw new Error('A saved HCM selection could not be read. Review the Windows profile and reopen HCM.');
    }
}

async function chooseWindowsDistribution({ choose = false, args = [] } = {}) {
    if (!process.env.SystemRoot || !process.env.LOCALAPPDATA) {
        throw new Error('Windows did not provide the current account paths. Reopen HCM under your ordinary Windows account.');
    }
    const system = path.join(process.env.SystemRoot, 'System32');
    let stdout;
    try {
        ({ stdout } = await execFileAsync(path.join(system, 'whoami.exe'), ['/user', '/fo', 'csv', '/nh'],
            { windowsHide: true, timeout: 5000, maxBuffer: 4096 }));
    } catch {
        throw new Error('Windows could not verify the HCM account. Reopen HCM under your ordinary Windows account.');
    }
    const identity = stdout.match(/"(S-[0-9]+(?:-[0-9]+)+)"/i);
    if (!identity) throw new Error('Windows could not verify the HCM account. Reopen HCM under your ordinary Windows account.');
    const sid = identity[1].toUpperCase();
    const registrations = await discoverRegistrations(sid);
    const candidates = registrations.filter(eligibleRegistration);
    if (candidates.length === 0) {
        throw new Error('No supported WSL2 registration is available. Install or repair Ubuntu 24.04 or later, then reopen HCM.');
    }

    const selectionFile = path.join(app.getPath('userData'), 'wsl-selection.json');
    let chosen = shortcutRegistration(args, registrations);
    if (!choose && !chosen) {
        const remembered = await privateJson(selectionFile);
        chosen = await preferredRegistration(registrations, sid, remembered, async (candidate) => {
            const record = await privateJson(path.join(process.env.LOCALAPPDATA, 'hermes-config-manager', 'wsl-' + candidate.name + '.json'));
            return record?.schema === 2;
        });
    }
    if (!chosen) {
        const cancel = candidates.length;
        const result = await dialog.showMessageBox({
            title: TITLE, type: 'question', message: 'Choose the Ubuntu distribution for HCM.',
            detail: 'Use the distribution with the matching HCM desktop package. Existing data and registrations stay in their own distributions.',
            buttons: [...candidates.map((entry) => entry.name), 'Cancel'],
            defaultId: cancel, cancelId: cancel, noLink: true,
        });
        if (result.response === cancel) return null;
        chosen = candidates[result.response];
    }
    return { chosen, selectionFile, sid, executable: path.join(system, 'wsl.exe') };
}

async function saveWindowsDistribution(selection) {
    const { chosen, selectionFile, sid } = selection;
    await fs.mkdir(path.dirname(selectionFile), { recursive: true, mode: 0o700 });
    const staging = selectionFile + '.' + randomUUID() + '.tmp';
    try {
        await fs.writeFile(staging, JSON.stringify({ sid, id: chosen.id, name: chosen.name }), { flag: 'wx', mode: 0o600 });
        await fs.rename(staging, selectionFile);
    } finally {
        await fs.rm(staging, { force: true });
    }
}

function startup() {
    let window;
    let backend;
    let activeSelection;
    let queuedShortcut;
    let starting = true;
    let ending = false;
    let quitPending = false;
    let attentionSession;
    let terminalNeedsOwner = false;
    let terminalRequests = 0;
    let attentionRevision = 0;
    let fileActivities = 0;
    if (!app.requestSingleInstanceLock()) {
        app.exit(0);
        return;
    }

    function reveal() {
        if (window) {
            if (window.webContents.isCrashed()) window.webContents.reload();
            if (window.isMinimized()) window.restore();
            window.show();
            window.focus();
        }
    }

    function startTerminalRequest() {
        terminalRequests += 1;
        terminalNeedsOwner = true;
        return () => {
            terminalRequests -= 1;
            attentionRevision += 1;
            void watchTerminalAttention();
        };
    }

    function startFileActivity() {
        if (quitPending || ending) return undefined;
        fileActivities += 1;
        return () => { fileActivities -= 1; };
    }

    async function watchTerminalAttention() {
        const current = backend?.current();
        const view = window;
        if (!current || !view || attentionSession === current || quitPending || ending) return;
        attentionSession = current;
        const isCurrent = () => !ending && backend?.current() === current && window === view && !view.isDestroyed();
        let prompted;
        let shown = false;
        let canCancel = false;
        try {
            while (isCurrent() && !quitPending) {
                const revision = attentionRevision;
                const response = await sessionRequest(current, '/api/native/attention', undefined, isCurrent);
                if (response.status !== 200 || !isCurrent()) return;
                const attention = response.payload;
                terminalNeedsOwner = terminalRequests > 0 || revision !== attentionRevision || attention.needsOwner !== false;
                if (attention.status === 'pending' && /^[a-f0-9]{32}$/.test(attention.id) && Number.isSafeInteger(attention.step)) {
                    if (prompted !== attention.id) {
                        prompted = attention.id;
                        reveal();
                    }
                    if (view.isFocused() && view.isVisible()) {
                        const decision = await view.webContents.executeJavaScript('globalThis.hcmTerminalAttention?.(true)');
                        shown = true;
                        canCancel = true;
                        if (decision === 'cancel') {
                            await sessionRequest(current, '/api/native/attention/cancel', { id: attention.id, step: attention.step },
                                isCurrent).catch(() => {});
                        } else if (decision === true && view.isFocused() && isCurrent() && !quitPending) {
                            // Query the server again after either an acknowledgement or a lost reply.
                            await sessionRequest(current, '/api/native/attention', { id: attention.id, step: attention.step },
                                () => isCurrent() && view.isFocused() && !quitPending).catch(() => {});
                        }
                    }
                } else if (attention.status === 'idle') {
                    if (shown) await view.webContents.executeJavaScript('globalThis.hcmTerminalAttention?.(false)');
                    shown = false;
                    canCancel = false;
                    if (!attention.busy && !terminalNeedsOwner) return;
                } else if (canCancel) {
                    await view.webContents.executeJavaScript('globalThis.hcmTerminalAttention?.(false, false)');
                    canCancel = false;
                }
                await delay(250);
            }
        } catch {
            if (prompted && isCurrent()) terminalNeedsOwner = true;
        } finally {
            if (attentionSession === current) attentionSession = undefined;
        }
    }

    async function stopSession(switching, target) {
        const current = backend?.current();
        if (!current) {
            throw new Error('The private backend is unavailable. Check that HCM and its operations have stopped before reopening.');
        }
        const isCurrent = () => backend?.current() === current;
        if (process.platform === 'win32') {
            const idle = await sessionRequest(current, '/api/native/quit-check', {}, isCurrent);
            if (idle.status !== 200 || idle.payload.status !== 'idle') {
                throw new Error(idle.payload.error || 'HCM could not verify that it is safe to stop the session.');
            }
            const verb = switching ? 'Switch' : 'Quit';
            const { response } = await dialog.showMessageBox(window, {
                type: 'warning', title: TITLE,
                message: switching ? 'Switch the Ubuntu distribution?' : 'Quit Hermes Container Manager?',
                detail: 'This releases the current WSL session. Windows may stop the distribution and interrupt running gateways.',
                buttons: ['Cancel', verb], cancelId: 0, defaultId: 0, noLink: true,
            });
            if (response !== 1) return false;
            if (target) await verifyDeployment(target);
        }
        const result = await sessionRequest(current, '/api/native/quit', {}, isCurrent);
        if (result.status !== 200 || result.payload.status !== 'stopping') {
            throw new Error(result.payload.error || 'HCM could not verify that it is safe to stop the session.');
        }
        await backend.closeInput();
        return true;
    }

    async function quit(switchArgs) {
        if (ending || quitPending) return;
        if (fileActivities || window?.hasPendingFileSelection()) {
            dialog.showErrorBox(TITLE, 'Finish or cancel the active file selection or operation, then retry.');
            return;
        }
        quitPending = true;
        try {
            const switching = switchArgs !== undefined;
            const selection = switching ? await chooseWindowsDistribution({ choose: true, args: switchArgs }) : null;
            if (switching && (!selection || (selection.chosen.id === activeSelection?.chosen.id &&
                selection.chosen.name === backend?.current()?.distribution))) return;
            if (selection) await verifyDeployment(selection);
            if (!await stopSession(switching, selection)) return;
            if (selection) {
                const previousWindow = window;
                window = undefined;
                previousWindow.destroy();
                await launch(selection);
            } else {
                ending = true;
                app.quit();
            }
        } catch (error) {
            dialog.showErrorBox(TITLE, error.message);
            if (!window) {
                void backend?.closeInput();
                app.exit(1);
            }
        } finally {
            quitPending = false;
            handleQueuedShortcut();
            void watchTerminalAttention();
        }
    }

    async function reconnect() {
        if (ending || quitPending || !window || backend?.current()) return;
        if (!backend?.isStopped()) {
            dialog.showErrorBox(TITLE, 'The previous backend has not stopped. Wait for its operations to settle before reconnecting.');
            return;
        }
        quitPending = true;
        try {
            await launch(activeSelection, true);
        } catch (error) {
            void backend?.closeInput();
            dialog.showErrorBox(TITLE, error.message);
        } finally {
            quitPending = false;
            handleQueuedShortcut();
            void watchTerminalAttention();
        }
    }

    function handleQueuedShortcut() {
        if (!queuedShortcut || !window || starting || ending || quitPending) return;
        const request = queuedShortcut;
        queuedShortcut = undefined;
        void quit(request);
    }

    app.on('second-instance', (_event, args) => {
        reveal();
        void watchTerminalAttention();
        const requests = args.filter((arg) => arg.startsWith('--wsl-registration='));
        if (process.platform === 'win32' && requests.length) {
            queuedShortcut = requests;
            handleQueuedShortcut();
        }
    });
    app.on('activate', () => {
        reveal();
        void watchTerminalAttention();
    });
    app.on('window-all-closed', () => {});
    app.on('before-quit', (event) => {
        if (!ending && window) {
            event.preventDefault();
            void quit();
            return;
        }
        ending = true;
        void backend?.closeInput();
    });

    async function launch(selection, reuseWindow = false) {
        const diagnostic = process.env.HCM_STARTUP_DIAGNOSTICS === '1' ? startupCheckpoint : undefined;
        let command;
        let args;
        if (process.platform === 'linux') {
            command = '/var/lib/hcm-package/hcm-package-guard';
            args = ['--', '/usr/bin/python3', '-I', '-c', PYTHON_ENTRY, path.join(LINUX_ROOT, 'backend')];
        } else if (process.platform === 'win32') {
            await verifySelection(selection);
            command = selection.executable;
            args = ['--distribution', selection.chosen.name, '--exec',
                '/usr/bin/python3', '-I', '-c', 'import base64,sys;exec(base64.b64decode(sys.argv.pop(1)))',
                Buffer.from(WSL_ENTRY, 'ascii').toString('base64'),
                Buffer.from(PYTHON_ENTRY, 'ascii').toString('base64')];
        } else {
            throw new Error('Install HCM on a supported Ubuntu desktop or Windows with WSL2.');
        }
        if (diagnostic) args.push('--startup-diagnostics');
        startupCheckpoint('opening private backend');
        backend = await startBackend(command, args, {
            distribution: selection ? selection.chosen.name : null,
            direct: false,
            version: (await fs.readFile(path.join(__dirname, '..', 'VERSION'), 'utf8')).trim(),
            diagnostic,
            invalidate: () => {
                if (window && !ending && !quitPending) {
                    reveal();
                    dialog.showErrorBox(TITLE, 'The private backend disconnected. Review Activity before retrying any work.');
                }
            },
        });
        startupCheckpoint('private backend ready');
        await verifyStartupSession(backend, Boolean(selection));
        startupCheckpoint('private session verified');
        if (selection) await refreshWindows(selection, true);
        if (reuseWindow) {
            window.webContents.reload();
            reveal();
            return;
        }
        window = await createDesktopWindow(path.join(__dirname, '..', 'hcm'), () => backend?.current(),
            (route) => activeSelection ? refreshWindows(activeSelection, route === 'discovery') : undefined,
            startTerminalRequest, startFileActivity);
        if (!backend.current()) {
            throw new Error('The private HCM backend closed during startup. Reopen HCM before continuing.');
        }
        if (selection) await saveWindowsDistribution(selection);
        activeSelection = selection;
        startupCheckpoint('manager window ready');
        window.on('query-session-end', () => { ending = true; });
        window.on('focus', () => void watchTerminalAttention());
        keepDesktopWindow(window, () => ending, () => !terminalNeedsOwner);
    }

    async function verifyStartupSession(candidate, forwarded) {
        const session = candidate.current();
        const limit = 6000;
        const started = performance.now();
        while (session && candidate.current() === session) {
            try {
                const response = await sessionRequest(session, '/api/workflow/result', undefined,
                    () => candidate.current() === session);
                if (response.status === 200 && candidate.current() === session) return;
                startupCheckpoint('private session response refused');
                break;
            } catch (error) {
                if (error.code !== 'HCM_LISTENER_UNAVAILABLE' || !forwarded) {
                    if (error.code === 'HCM_PIN_MISMATCH') startupCheckpoint('private session pin mismatch');
                    else if (error.code === 'HCM_HANDSHAKE_TIMEOUT') startupCheckpoint('private session handshake timed out');
                    else startupCheckpoint('private session request failed');
                    throw error;
                }
                if (performance.now() - started >= limit) {
                    startupCheckpoint('Windows loopback listener unavailable');
                    throw new Error('Windows could not reach the private Ubuntu listener within 6 seconds. Check that WSL localhost forwarding is available, then reopen HCM.');
                }
                await delay(200);
            }
        }
        throw new Error('The private HCM session could not be verified. Reopen HCM before continuing.');
    }

    async function refreshWindows(selection, rescan) {
        const now = Date.now();
        const interval = rescan ? 5000 : 55 * 60 * 1000;
        if (selection.lastStatus && now - selection.lastStatus < interval) return;
        if (!selection.statusRefresh) {
            const powershell = path.join(process.env.SystemRoot, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe');
            const helper = path.join(__dirname, '..', 'hermes-config-manager-windows.ps1');
            selection.statusRefresh = verifySelection(selection).then(() => execFileAsync(powershell,
                ['-NoProfile', '-NonInteractive', '-File', helper, '-Status', '-Distro', selection.chosen.name],
                { windowsHide: true, timeout: 15000, maxBuffer: 8192 }
            )).then(() => {
                selection.lastStatus = Date.now();
            }).catch(() => {
                throw new Error('Windows status could not be refreshed. Check that the selected Ubuntu distribution and Windows helper are available, then rescan.');
            }).finally(() => {
                selection.statusRefresh = undefined;
            });
        }
        await selection.statusRefresh;
    }

    async function verifyDeployment(selection) {
        await verifySelection(selection);
        const { sid, chosen, executable } = selection;
        try {
            const state = path.join(process.env.LOCALAPPDATA, 'hermes-container-manager', 'package-state');
            const pair = await privateJson(path.join(state, 'installed-pair.json'));
            const target = pair.affected.find(item => item.sid === sid && item.id === chosen.id && item.name === chosen.name);
            const manifest = await fs.readFile(path.join(__dirname, '..', 'host-files.json'));
            const sha = bytes => require('node:crypto').createHash('sha256').update(bytes).digest('hex');
            const worker = await fs.readFile(path.join(__dirname, 'wsl-worker.py'));
            if (!target || pair.sid !== sid || sha(manifest) !== pair.host ||
                sha(worker) !== JSON.parse(manifest)['desktop/wsl-worker.py']) throw new Error();
            const probe = execFileAsync(executable, ['--distribution', chosen.name, '--exec',
                '/usr/bin/python3', '-I', '-B', '-c', 'import base64,sys;exec(base64.b64decode(sys.stdin.buffer.readline()))'],
                { windowsHide: true, timeout: 20000, maxBuffer: 4096 });
            probe.child.stdin.on('error', () => {});
            probe.child.stdin.end(worker.toString('base64') + '\n' +
                JSON.stringify({ operation: 'inspect', intended: pair.linux, owner: target.owner }) + '\n');
            if (JSON.parse((await probe).stdout).status !== 'verified') throw new Error();
            await verifySelection(selection);
        } catch {
            throw new Error('Cannot verify this Ubuntu deployment. Close both Desktop roles and quit any other HCM session in the destination, then retry. If needed, use the matching Windows installer to add or repair the distribution.');
        }
    }

    async function verifySelection(selection) {
        const { sid, chosen } = selection;
        const current = findRegistration(await discoverRegistrations(sid), chosen.name, chosen.id);
        if (!current || !eligibleRegistration(current)) {
            throw new Error('The selected Ubuntu registration changed. Reopen HCM and choose the intended distribution.');
        }
    }

    startupCheckpoint('waiting for Electron');
    app.whenReady().then(async () => {
        startupCheckpoint('Electron ready');
        if (app.commandLine.hasSwitch('no-sandbox')) {
            throw new Error('HCM requires the Chromium sandbox. Reopen from the installed desktop entry and repair the package if needed.');
        }
        const submenu = [
            { label: 'Reconnect backend', click: () => void reconnect() },
            { label: 'Quit', accelerator: 'CommandOrControl+Q', click: () => void quit() },
        ];
        let selection;
        if (process.platform === 'win32') {
            submenu.unshift({ label: 'Switch Ubuntu…', click: () => void quit([]) });
            startupCheckpoint('selecting WSL registration');
            selection = await chooseWindowsDistribution({ args: process.argv.slice(app.isPackaged ? 1 : 2) });
            if (!selection) {
                app.exit(0);
                return;
            }
        }
        Menu.setApplicationMenu(Menu.buildFromTemplate([{ label: TITLE, submenu }]));
        await launch(selection);
        starting = false;
        handleQueuedShortcut();
        void watchTerminalAttention();
    }).catch((error) => {
        startupCheckpoint('host startup refused');
        void backend?.closeInput();
        dialog.showErrorBox(TITLE, error.message);
        app.exit(1);
    });
}

startup();
