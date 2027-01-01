'use strict';

const { app, dialog } = require('electron');
const { spawn, execFile } = require('node:child_process');
const { createHash, randomBytes } = require('node:crypto');
// Verify the archive bytes in the install tree, outside Electron's ASAR filesystem view.
const { constants, createReadStream, promises: fs } = require('original-fs');
const path = require('node:path');
const { createInterface } = require('node:readline');
const { promisify } = require('node:util');
const { discoverRegistrations, eligibleRegistration } = require('../desktop/wsl-registration.cjs');
const { guardInstallTargets, installationTargets } = require('./windows-install-selection.cjs');

const run = promisify(execFile);
const TITLE = 'Hermes Container Manager';
const REPAIR = 'Restore access to the owning WSL distributions and retry with the matching verified Windows installer.';
const ARCHIVE_LIMIT = 64 * 1024 * 1024;
const DIGEST = /^[a-f0-9]{64}$/;
const state = process.env.HCM_INSTALLER_PACKAGE_STATE;
const sid = process.env.HCM_INSTALLER_WINDOWS_SID;

const local = process.env.LOCALAPPDATA;
const root = path.join(local, 'Programs', TITLE);
const stage = path.dirname(__dirname);
const system = path.join(process.env.SystemRoot, 'System32');
const wsl = path.join(system, 'wsl.exe');
const powershell = path.join(system, 'WindowsPowerShell', 'v1.0', 'powershell.exe');
const installedFile = path.join(state, 'installed-pair.json');
const markerFile = path.join(state, 'package-transaction.json');
const legacyExe = path.join(state, 'hermes-container-manager-setup.exe');
const sourceExe = path.join(stage, 'uninstall.exe');
let maintenanceExe;
const explicit = process.env.HCM_INSTALLER_REGISTRATION || '';
const outcomeFile = path.join(state, 'last-deployment-check.json');
let checkpoint = 'installer-start';

async function regular(file) {
    const info = await fs.lstat(file);
    if (!info.isFile() || info.nlink !== 1 || info.isSymbolicLink()) throw new Error(REPAIR);
    return info;
}

async function readRecord(file, required = false) {
    try {
        const info = await regular(file);
        if (info.size <= 0 || info.size > 256 * 1024) throw new Error(REPAIR);
        const value = JSON.parse(await fs.readFile(file, 'utf8'));
        if (!value || Array.isArray(value) || typeof value !== 'object') throw new Error(REPAIR);
        return value;
    } catch (error) {
        if (!required && error.code === 'ENOENT') return null;
        throw new Error(REPAIR);
    }
}

async function exists(file) {
    try {
        await fs.lstat(file);
        return true;
    } catch (error) {
        if (error.code === 'ENOENT') return false;
        throw error;
    }
}

async function writeRecord(file, value) {
    const temporary = file + '.' + randomBytes(16).toString('hex');
    const buffer = Buffer.from(JSON.stringify(value) + '\n');
    try {
        const handle = await fs.open(temporary, 'wx');
        try {
            await handle.writeFile(buffer);
            await handle.sync();
        } finally {
            await handle.close();
        }
        await fs.rename(temporary, file);
    } finally {
        await fs.rm(temporary, { force: true });
    }
}

async function digest(file) {
    const hash = createHash('sha256');
    for await (const chunk of createReadStream(file)) hash.update(chunk);
    return hash.digest('hex');
}

class PackageCheckRefused extends Error {
    constructor(phase) {
        const messages = {
            'worker-busy': 'Close both Hermes Desktop roles in the paired Ubuntu distribution. Use Quit in HCM, then retry the installer.',
            'worker-owner': 'Choose a supported Ubuntu WSL2 distribution that starts as the ordinary Ubuntu owner. Then retry the installer.',
            'worker-platform': 'Choose a supported Ubuntu 24.04 or later on WSL2 distribution and retry the installer.',
            'worker-openssl': 'Install OpenSSL in the owning Ubuntu distribution, then retry the installer.',
        };
        super(messages[phase] ?? REPAIR);
        this.phase = phase;
    }
}

async function verifyTree(directory, expected) {
    if (!DIGEST.test(expected) || path.resolve(await fs.realpath(directory)).toUpperCase() !== directory.toUpperCase()) {
        throw new PackageCheckRefused('host-tree-location');
    }
    const manifestName = 'host-files.json';
    const manifest = path.join(directory, manifestName);
    const files = await readRecord(manifest, true).catch(() => { throw new PackageCheckRefused('host-tree-manifest'); });
    if (await digest(manifest) !== expected) throw new PackageCheckRefused('host-tree-manifest');
    const observed = new Set();
    async function list(folder, prefix) {
        for (const item of await fs.readdir(folder, { withFileTypes: true })) {
            if (!/^[A-Za-z0-9_. -]{1,128}$/.test(item.name) || item.name === '.' || item.name === '..' ||
                item.name !== item.name.trim() || item.name.endsWith('.')) throw new PackageCheckRefused('host-tree-filename');
            const relative = prefix + item.name;
            const filename = path.join(folder, item.name);
            if (item.isDirectory()) {
                if (item.isSymbolicLink() || (await fs.realpath(filename)).toUpperCase() !== filename.toUpperCase()) {
                    throw new PackageCheckRefused('host-tree-subdirectory');
                }
                await list(filename, relative + '/');
            } else if (relative !== manifestName) {
                await regular(filename).catch(() => { throw new PackageCheckRefused('host-tree-file-type'); });
                if (!Object.hasOwn(files, relative) || !DIGEST.test(files[relative]) ||
                    await digest(filename) !== files[relative]) throw new PackageCheckRefused('host-tree-file-digest');
                observed.add(relative);
            }
        }
    }
    await list(directory, '');
    if (observed.size !== Object.keys(files).length) throw new PackageCheckRefused('host-tree-inventory');
}

function wslLease(worker, registration) {
    const process = spawn(wsl, ['--distribution', registration.name, '--exec', '/usr/bin/python3', '-I', '-B', '-c',
        'import base64,sys;exec(compile(base64.b64decode(sys.stdin.buffer.readline(65537).rstrip(b"\\n"),validate=True),"hcm-wsl-worker","exec"))'], {
        windowsHide: true, stdio: ['pipe', 'pipe', 'ignore'],
    });
    process.stdin.on('error', () => {});
    process.on('error', () => {});
    const reader = createInterface({ input: process.stdout, crlfDelay: Infinity });
    const lines = reader[Symbol.asyncIterator]();
    const done = new Promise(resolve => process.once('close', resolve));
    const write = (buffer) => new Promise((resolve, reject) => process.stdin.write(buffer,
        error => error ? reject(error) : resolve()));
    let initialized = false;
    return {
        async send(payload, archive) {
            const exchange = async () => {
                if (!initialized) {
                    await write(worker + '\n');
                    initialized = true;
                }
                await write(JSON.stringify(payload) + '\n');
                if (archive) await write(archive);
                return lines.next();
            };
            let deadline;
            try {
                const line = await Promise.race([exchange(), new Promise((_, reject) => {
                    deadline = setTimeout(() => reject(new PackageCheckRefused('worker-timeout')), 25000);
                })]);
                if (line.done || line.value.length > 8192) throw new PackageCheckRefused('worker-no-response');
                let result;
                try {
                    result = JSON.parse(line.value);
                } catch {
                    throw new PackageCheckRefused('worker-invalid-response');
                }
                if (!result || typeof result !== 'object' || Array.isArray(result)) {
                    throw new PackageCheckRefused('worker-invalid-response');
                }
                if (result.status === 'refused') {
                    const reasons = ['worker-owner', 'worker-platform', 'worker-openssl', 'worker-busy', 'worker-validation'];
                    throw new PackageCheckRefused(reasons.includes(result.reason) ? result.reason : 'worker-validation');
                }
                return result;
            } finally {
                clearTimeout(deadline);
            }
        },
        async close() {
            process.stdin.end();
            let timeout;
            try {
                await Promise.race([done, new Promise(resolve => {
                    timeout = setTimeout(() => { reader.close(); process.kill(); resolve(); }, 3000);
                })]);
            } finally {
                clearTimeout(timeout);
            }
        },
    };
}

async function choose(registrations, detail) {
    const choices = registrations.filter(eligibleRegistration);
    if (!choices.length) throw new Error('Install a supported Ubuntu WSL2 distribution before installing HCM.');
    const answer = await dialog.showMessageBox({
        title: TITLE, type: 'question', message: 'Choose the Ubuntu distribution to pair with HCM.',
        detail, buttons: [...choices.map(entry => entry.name), 'Cancel'], cancelId: choices.length,
        defaultId: choices.length, noLink: true,
    });
    return choices[answer.response] ?? null;
}

async function shortcuts(operation, preferred, previous) {
    const script = String.raw`
$ErrorActionPreference = 'Stop'
$remove = $env:HCM_SETUP_REMOVE -eq '1'
try {
    $option = if ($remove) { 'DoNotVerify' } else { 'Create' }
    $programs = [Environment]::GetFolderPath('Programs', $option)
    if (!$programs) { throw 'No Start menu folder for this user.' }
    $link = Join-Path $programs 'Hermes Container Manager.lnk'
    if (!$remove -or (Test-Path -LiteralPath $link)) {
        $entry = Join-Path $env:HCM_SETUP_ROOT 'hcm-desktop.exe'
        $menu = (New-Object -ComObject WScript.Shell).CreateShortcut($link)
        $owned = $menu.TargetPath -ieq $entry -and $menu.Arguments -cmatch '^--wsl-registration=[a-f0-9-]{36}$'
        if ($remove -and $owned) {
            Remove-Item -LiteralPath $link
        } elseif (!$remove -and $env:HCM_SETUP_REGISTRATION -and (!(Test-Path -LiteralPath $link) -or $owned)) {
            $menu.TargetPath = $entry
            $menu.Arguments = '--wsl-registration=' + $env:HCM_SETUP_REGISTRATION
            $menu.Description = 'Hermes Container Manager'
            $menu.Save()
        }
    }
} catch { exit 31 }
try {
    $base = [Microsoft.Win32.Registry]::CurrentUser
    $uninstall = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\HermesContainerManager'
    $command = '"' + $env:HCM_SETUP_MAINTENANCE + '" /uninstall'
    $legacy = '"' + $env:HCM_SETUP_PREVIOUS + '" /uninstall'
    $key = if ($remove) { $base.OpenSubKey($uninstall, $true) } else { $base.CreateSubKey($uninstall) }
    if ($null -eq $key) { exit 0 }
    $removeKey = $false
    try {
        $existing = $key.GetValue('UninstallString', $null)
        if ($null -ne $existing -and $existing -cne $command -and $existing -cne $legacy) { exit 32 }
        if ($remove -and ($existing -ceq $command -or $existing -ceq $legacy)) {
            $key.DeleteValue('UninstallString', $false)
            if ($key.GetValue('DisplayName') -ceq 'Hermes Container Manager') { $key.DeleteValue('DisplayName', $false) }
            if ($key.GetValue('InstallLocation') -ceq $env:HCM_SETUP_ROOT) { $key.DeleteValue('InstallLocation', $false) }
            $removeKey = $key.ValueCount -eq 0 -and $key.SubKeyCount -eq 0
        } elseif (!$remove -and ($existing -ceq $command -or $existing -ceq $legacy -or ($key.ValueCount -eq 0 -and $key.SubKeyCount -eq 0))) {
            $key.SetValue('DisplayName', 'Hermes Container Manager')
            $key.SetValue('UninstallString', $command)
            $key.SetValue('InstallLocation', $env:HCM_SETUP_ROOT)
        }
    } finally {
        $key.Close()
    }
    if ($removeKey) { $base.DeleteSubKey($uninstall, $false) }
} catch { exit 32 }
`;
    try {
        await run(powershell, ['-NoProfile', '-NonInteractive', '-EncodedCommand', Buffer.from(script, 'utf16le').toString('base64')], {
            windowsHide: true, timeout: 10000, env: { ...process.env, HCM_SETUP_ROOT: root, HCM_SETUP_MAINTENANCE: maintenanceExe, HCM_SETUP_PREVIOUS: previous || maintenanceExe,
                HCM_SETUP_REMOVE: operation === 'remove' ? '1' : '0', HCM_SETUP_REGISTRATION: preferred?.id || '' },
        });
    } catch (error) {
        const phase = error.code === 31 ? 'windows-start-menu' :
            error.code === 32 ? 'windows-app-inventory' : 'windows-registration';
        throw new PackageCheckRefused(phase);
    }
}

async function updateMaintenance(prior, pending) {
    await regular(sourceExe);
    const expected = await digest(sourceExe);
    if (await exists(maintenanceExe)) {
        await regular(maintenanceExe);
        const existing = await digest(maintenanceExe);
        if (existing === expected) return expected;
        if (existing !== (pending?.previousMaintenance ?? prior?.maintenance)) throw new Error(REPAIR);
    }
    const temporary = maintenanceExe + '.' + randomBytes(16).toString('hex');
    try {
        await fs.copyFile(sourceExe, temporary, constants.COPYFILE_EXCL);
        const file = await fs.open(temporary, 'r+');
        try { await file.sync(); } finally { await file.close(); }
        if (await digest(temporary) !== expected) throw new Error(REPAIR);
        await fs.rename(temporary, maintenanceExe);
    } finally {
        await fs.rm(temporary, { force: true });
    }
    return expected;
}

async function install() {
    checkpoint = 'verify-candidate';
    const packaged = await readRecord(path.join(stage, 'pair.json'), true);
    const prior = await readRecord(installedFile);
    let pending = await readRecord(markerFile);
    if ((prior && prior.sid !== sid) || (pending && pending.sid !== sid)) throw new Error(REPAIR);
    const requested = process.env.HCM_INSTALLER_OPERATION;
    const previousEntry = prior && (prior.uninstaller ? path.join(state, 'remove-' + prior.maintenance + '.exe') : legacyExe);
    if (prior) {
        if (!DIGEST.test(prior.maintenance)) throw new Error(REPAIR);
        await regular(previousEntry);
        if (await digest(previousEntry) !== prior.maintenance) throw new Error(REPAIR);
    }
    const operation = pending?.operation ?? requested;
    if (pending && requested !== 'repair' && requested !== operation) throw new Error(REPAIR);
    if (operation === 'remove' && !prior && !pending) throw new Error('There is no verified HCM Windows installation to remove.');
    if (!prior && !pending && await exists(root)) throw new Error('The Windows destination contains an unverified installation. Preserve it and repair using its matching installer.');
    const completing = pending && (pending.host !== packaged.host || pending.linux?.manifest !== packaged.linux.manifest);
    if (completing && (prior || pending.phase !== 'applied' || operation !== 'install' ||
        pending.previousLinux || pending.previousHost || pending.previousMaintenance ||
        !DIGEST.test(pending.host) || !DIGEST.test(pending.linux?.manifest))) throw new Error(REPAIR);

    if (operation === 'remove') {
        maintenanceExe = previousEntry || legacyExe;
    } else {
        await regular(sourceExe);
        const expected = await digest(sourceExe);
        maintenanceExe = path.join(state, 'remove-' + expected + '.exe');
        if (await exists(maintenanceExe)) {
            await regular(maintenanceExe);
            if (await digest(maintenanceExe) !== expected) throw new Error(REPAIR);
        }
    }
    checkpoint = 'discover-registrations';
    const registrations = await discoverRegistrations(sid);
    checkpoint = 'select-registration';
    let chosen;
    const affected = pending?.affected ?? prior?.affected ?? [];
    const existing = installationTargets(registrations, sid, affected, 'remove');
    if (explicit) {
        if (operation !== 'install') throw new Error(REPAIR);
        chosen = registrations.find(entry => entry.id === explicit && eligibleRegistration(entry));
        if (!chosen) throw new Error(REPAIR);
    } else if (!pending && operation === 'install' && existing.present.length) {
        const other = registrations.filter(entry => eligibleRegistration(entry) &&
            !existing.present.some(item => item.id === entry.id));
        if (other.length) {
            const { response } = await dialog.showMessageBox({
                title: TITLE, type: 'question', message: 'Choose the Windows installation targets.',
                buttons: ['Update existing', 'Add distribution', 'Cancel'], cancelId: 2, defaultId: 2, noLink: true,
            });
            if (response === 2) return;
            if (response === 1) {
                chosen = await choose(other, 'Deploy the matching pair to this additional Ubuntu distribution.');
                if (!chosen) return;
            }
        }
    } else if (operation !== 'remove' && !existing.present.length) {
        chosen = await choose(registrations, existing.absent.length
            ? 'The previous registration is absent. Choose an explicit replacement, or cancel to keep the installation unchanged.'
            : 'Managed data and existing registrations stay in their own Ubuntu distributions.');
        if (!chosen) return;
    }
    const selected = installationTargets(registrations, sid, affected, operation, chosen);
    const confirmed = explicit ? { response: 0 } : await dialog.showMessageBox({
        title: TITLE, type: 'question',
        message: operation === 'remove' ? 'Remove the HCM desktop application?' : 'Deploy the verified Windows and Linux pair?',
        detail: operation === 'remove'
            ? 'Managed Hermes, its tools and data remain. To remove it separately, run ~/.local/bin/hermes-managed-remove as the original Ubuntu owner. ' +
                (selected.present.length ? 'Close both Desktop roles and use Quit in HCM before continuing.' :
                    'The recorded Ubuntu distributions are absent. Only verified Windows HCM files will be removed.')
            : 'Close both Desktop roles and use Quit in HCM before continuing.',
        buttons: [operation === 'remove' ? 'Remove HCM' : 'Continue', 'Cancel'], defaultId: 1, cancelId: 1, noLink: true,
    });
    if (confirmed.response !== 0) return;
    checkpoint = 'recheck-registrations';
    const current = await discoverRegistrations(sid);
    if (JSON.stringify(current) !== JSON.stringify(registrations)) throw new Error(REPAIR);

    checkpoint = 'verify-transaction';
    let serial = pending?.serial ?? randomBytes(16).toString('hex');
    if (!/^[a-f0-9]{32}$/.test(serial)) throw new Error(REPAIR);
    let previous = path.join(path.dirname(root), '.hcm-previous-' + serial);
    const host = path.join(stage, 'host');
    if (completing && (await exists(previous) || !await exists(root) || selected.absent.length ||
        selected.present.length !== affected.length || !affected.length)) throw new Error(REPAIR);
    if (await exists(previous)) await verifyTree(previous, pending?.previousHost ?? prior?.host);
    let hostApplied = false;
    if (await exists(root)) {
        const observed = await digest(path.join(root, 'host-files.json'));
        // For a removal these files are the untouched installation.
        hostApplied = Boolean(operation !== 'remove' && !completing && pending && observed === packaged.host);
        if (completing) await verifyTree(root, pending.host);
        else await verifyTree(root, hostApplied ? packaged.host : pending?.previousHost ?? prior?.host);
    }
    if (operation !== 'remove') {
        checkpoint = 'verify-candidate-tree';
        await verifyTree(host, packaged.host);
        checkpoint = 'verify-pair-version';
        if ((await fs.readFile(path.join(host, 'VERSION'), 'utf8')).trim() !== packaged.linux.version) throw new Error(REPAIR);
    }
    checkpoint = 'verify-backend-archive';
    const archive = operation === 'remove' ? null : await fs.readFile(path.join(stage, 'backend.tar'));
    if (archive && (archive.length > ARCHIVE_LIMIT || createHash('sha256').update(archive).digest('hex') !== packaged.archive)) {
        throw new Error(REPAIR);
    }
    const worker = (await fs.readFile(path.join(stage, 'wsl-worker.py'))).toString('base64');
    if (worker.length === 0 || worker.length >= 65536) throw new PackageCheckRefused('worker-source-length');
    if (completing) {
        const deployed = await guardInstallTargets(selected, async registration => {
            const lease = wslLease(worker, registration);
            try {
                const result = await lease.send({operation, serial, intended: pending.linux, finalizeOnly: true});
                const remembered = affected.find(item => item.id === registration.id);
                if (!remembered || result.owner !== remembered.owner || !Number.isInteger(result.owner) ||
                    result.owner <= 0 || result.status !== 'deployed' ||
                    result.receipt?.manifest !== pending.linux.manifest ||
                    result.receipt.version !== pending.linux.version) throw new Error(REPAIR);
                return lease;
            } catch (error) {
                await lease.close();
                throw error;
            }
        });
        try {
            await verifyTree(root, pending.host);
            if ((await fs.readFile(path.join(root, 'VERSION'), 'utf8')).trim() !== pending.linux.version ||
                JSON.stringify(await discoverRegistrations(sid)) !== JSON.stringify(registrations)) throw new Error(REPAIR);
            for (const lease of deployed) if ((await lease.send({phase:'release'})).status !== 'complete') throw new Error(REPAIR);
            serial = randomBytes(16).toString('hex');
            previous = path.join(path.dirname(root), '.hcm-previous-' + serial);
            if (await exists(previous)) throw new Error(REPAIR);
            pending = {sid, operation, serial, affected, phase:'preflight', previousHost:pending.host,
                previousLinux:pending.linux, previousMaintenance:null, host:packaged.host, linux:packaged.linux};
            await writeRecord(markerFile, pending);
        } finally {
            await Promise.allSettled(deployed.map(lease => lease.close()));
        }
    }
    const marker = { sid, operation, serial, host: packaged.host, linux: packaged.linux,
        previousHost: pending?.previousHost ?? prior?.host ?? null,
        previousLinux: pending?.previousLinux ?? prior?.linux ?? null,
        previousMaintenance: pending?.previousMaintenance ?? prior?.maintenance ?? null,
        affected: [],
        phase: pending?.phase ?? 'preflight' };
    checkpoint = 'verify-wsl-guard';
    const leases = await guardInstallTargets(selected, async registration => {
        const lease = wslLease(worker, registration);
        try {
            const ready = await lease.send({ operation, serial, intended: operation === 'remove' ? null : packaged.linux });
            if (ready.status !== 'ready' || !Number.isInteger(ready.owner) || ready.owner <= 0) throw new Error(REPAIR);
            const remembered = affected.find((entry) => entry.id === registration.id);
            const interruptedFirstInstall = pending && !marker.previousLinux && operation === 'install' &&
                ready.receipt === null && pending.linux.manifest === packaged.linux.manifest;
            if (remembered && (ready.owner !== remembered.owner ||
                (!interruptedFirstInstall && ready.receipt?.manifest !== marker.previousLinux?.manifest &&
                 (!pending || ready.receipt?.manifest !== marker.linux.manifest)))) throw new Error(REPAIR);
            if (!remembered && ready.receipt) throw new Error(REPAIR);
            marker.affected.push({sid, id: registration.id, name: registration.name, owner: ready.owner});
            return lease;
        } catch (error) {
            await lease.close();
            throw error;
        }
    });
    try {
        if (JSON.stringify(await discoverRegistrations(sid)) !== JSON.stringify(registrations)) throw new Error(REPAIR);
        checkpoint = 'open-transaction';
        await writeRecord(markerFile, marker);
        for (const lease of leases) if ((await lease.send({phase: 'arm'})).status !== 'armed') throw new Error(REPAIR);
        checkpoint = 'deploy-backend';
        for (const lease of leases) if ((await lease.send({phase: 'apply', size: archive?.length, sha256: packaged.archive}, archive)).status !== 'applied') throw new Error(REPAIR);
        checkpoint = 'deploy-host';
        if (!(await exists(previous)) && await exists(root) && !hostApplied) await fs.rename(root, previous);
        if (operation !== 'remove') {
            await fs.mkdir(path.dirname(root), { recursive: true });
            if (!(await exists(root))) await fs.rename(host, root);
            await verifyTree(root, packaged.host);
        }
        marker.phase = 'applied';
        await writeRecord(markerFile, marker);
        checkpoint = 'finalize';
        for (const lease of leases) if ((await lease.send({phase: 'finish'})).status !== 'finalized') throw new Error(REPAIR);
        if (await exists(previous)) {
            await verifyTree(previous, marker.previousHost);
            await fs.rm(previous, { recursive: true });
        }
        checkpoint = 'update-registration';
        if (operation === 'remove') {
            await shortcuts(operation, null, previousEntry);
            await fs.rm(installedFile, { force: true });
        } else {
            checkpoint = 'retain-maintenance-entry';
            const maintenance = await updateMaintenance(prior, pending);
            checkpoint = 'update-registration';
            await shortcuts(operation, chosen ?? selected.present[0], previousEntry);
            checkpoint = 'write-pair-receipt';
            await writeRecord(installedFile, { sid, host: packaged.host, linux: packaged.linux, maintenance, uninstaller: true, affected: marker.affected });
        }
        checkpoint = 'release-wsl-guard';
        for (const lease of leases) if ((await lease.send({phase: 'release'})).status !== 'complete') throw new Error(REPAIR);
        await fs.unlink(markerFile);
        checkpoint = 'complete';
    } finally {
        await Promise.allSettled(leases.map(lease => lease.close()));
    }
}

app.whenReady().then(async () => {
    try {
        if (explicit) await writeRecord(outcomeFile, {status: 'pending', phase: checkpoint});
        await install();
        if (explicit) await writeRecord(outcomeFile, {status: 'complete', phase: checkpoint});
        app.exit(0);
    } catch (error) {
        if (explicit) {
            const reason = error instanceof PackageCheckRefused ? error.phase : undefined;
            await writeRecord(outcomeFile, {status: 'refused', phase: checkpoint, reason}).catch(() => {});
        } else {
            const known = error instanceof PackageCheckRefused || error?.message?.includes('verified') ||
                error?.message?.startsWith('Install a supported');
            dialog.showErrorBox(TITLE, known ? error.message : REPAIR);
        }
        app.exit(1);
    }
});
