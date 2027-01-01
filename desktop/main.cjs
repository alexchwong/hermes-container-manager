'use strict';

const { app, dialog, Menu } = require('electron');
const { execFile } = require('node:child_process');
const fs = require('node:fs/promises');
const path = require('node:path');
const { randomUUID } = require('node:crypto');
const { promisify } = require('node:util');
const { startBackend } = require('./backend-process.cjs');
const { createDesktopWindow } = require('./native-window.cjs');
const { discoverRegistrations, eligibleRegistration, findRegistration, shortcutRegistration } = require('./wsl-registration.cjs');

const execFileAsync = promisify(execFile);
const TITLE = 'Hermes Container Manager';
const LINUX_ROOT = '/usr/lib/hermes-container-manager';
const PYTHON_ENTRY = 'import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module("hcm.desktop_session",run_name="__main__")';
const WSL_ENTRY = [
    'from pathlib import Path', 'import os,stat,sys',
    'home=Path.home()',
    'guard=home/".local/state/hcm-package/hcm-package-guard"',
    'info=guard.lstat()',
    'if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:',
    '    sys.exit("Repair the private HCM package in this Ubuntu distribution.")',
    'backend=home/".local/share/hermes-container-manager/backend"',
    'os.execv(guard,[str(guard),"--private","--","/usr/bin/python3","-I","-c",sys.argv[1],str(backend)])',
].join('\n');

app.enableSandbox();
app.setPath('userData', path.join(app.getPath('appData'), 'hermes-container-manager'));

async function privateJson(filename) {
    try {
        const info = await fs.lstat(filename);
        if (!info.isFile() || info.size > 8192) {
            throw new Error('A saved HCM selection could not be verified. Review it before reopening HCM.');
        }
        return JSON.parse((await fs.readFile(filename, 'utf8')).replace(/^\uFEFF/, ''));
    } catch (error) {
        if (error.code === 'ENOENT') return null;
        throw new Error('A saved HCM selection could not be read. Review the Windows profile and reopen HCM.');
    }
}

async function chooseWindowsDistribution() {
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
    const remembered = await privateJson(selectionFile);
    let chosen = shortcutRegistration(process.argv.slice(app.isPackaged ? 1 : 2), registrations);
    if (!chosen && remembered?.sid === sid) {
        try {
            const prior = findRegistration(registrations, remembered.name, remembered.id);
            if (candidates.includes(prior)) chosen = prior;
        } catch {
            // An identity change requires an explicit replacement choice.
        }
    }
    if (!chosen && !remembered) {
        const legacy = [];
        for (const candidate of candidates) {
            const record = await privateJson(path.join(process.env.LOCALAPPDATA, 'hermes-config-manager', 'wsl-' + candidate.name + '.json'));
            if (record?.schema === 2) legacy.push(candidate);
        }
        if (legacy.length === 1) chosen = legacy[0];
        if (legacy.length === 0 && candidates.length === 1) chosen = candidates[0];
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
    let ending = false;
    if (!app.requestSingleInstanceLock()) {
        app.exit(0);
        return;
    }

    function reveal() {
        if (window) {
            if (window.isMinimized()) window.restore();
            window.show();
            window.focus();
        }
    }

    app.on('second-instance', reveal);
    app.on('activate', reveal);
    app.on('window-all-closed', () => {});
    app.on('before-quit', () => {
        ending = true;
        void backend?.closeInput();
    });

    app.whenReady().then(async () => {
        Menu.setApplicationMenu(null);
        let selection;
        let command;
        let args;
        if (process.platform === 'linux') {
            command = '/var/lib/hcm-package/hcm-package-guard';
            args = ['--', '/usr/bin/python3', '-I', '-c', PYTHON_ENTRY, path.join(LINUX_ROOT, 'backend')];
        } else if (process.platform === 'win32') {
            selection = await chooseWindowsDistribution();
            if (!selection) {
                app.exit(0);
                return;
            }
            command = selection.executable;
            args = ['--distribution', selection.chosen.name, '--exec',
                '/usr/bin/python3', '-I', '-c', WSL_ENTRY, PYTHON_ENTRY];
        } else {
            throw new Error('Install HCM on a supported Ubuntu desktop or Windows with WSL2.');
        }
        backend = await startBackend(command, args, {
            distribution: selection ? selection.chosen.name : null,
            direct: false,
            version: (await fs.readFile(path.join(__dirname, '..', 'VERSION'), 'utf8')).trim(),
            invalidate: () => {},
        });
        window = await createDesktopWindow(path.join(__dirname, '..', 'hcm'), backend.current);
        if (selection) await saveWindowsDistribution(selection);
        window.on('query-session-end', () => { ending = true; });
        window.on('close', (event) => {
            if (!ending) {
                event.preventDefault();
                window.hide();
            }
        });
    }).catch((error) => {
        dialog.showErrorBox(TITLE, error.message);
        void backend?.closeInput();
        app.exit(1);
    });
}

startup();
