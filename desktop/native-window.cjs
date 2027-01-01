'use strict';

const { BrowserWindow, dialog, ipcMain, protocol, session, shell } = require('electron');
const { randomBytes } = require('node:crypto');
const { lstat, readFile, realpath, statfs } = require('node:fs/promises');
const path = require('node:path');
const { importAppImage, importBackupKey, importPortableZip, receivePortableExport, receiveStoreArchive, receiveStoreDownload, reviewStoreUpload, sessionRequest, uploadStoreFile } = require('./session-request.cjs');
const { archiveRoute, downloadRoute, storeRoute } = require('./store-routes.cjs');
const { linuxOutput, windowsOutput, windowsOutputParent, windowsReadBackupKey } = require('./native-output.cjs');
const { openSelection, sameFile, StoreSelections } = require('./store-selection.cjs');

const ORIGIN = 'hcm://desktop';
const CHANNEL = 'hcm:read-session';
const CHANGE = 'hcm:reviewed-change';
const STORE_READ = 'hcm:read-store';
const STORE_CHANGE = 'hcm:change-store';
const STORE_SAVE = 'hcm:save-store-file';
const STORE_ARCHIVE = 'hcm:save-store-archive';
const STORE_PICK = 'hcm:pick-store-files';
const STORE_REVIEW_UPLOAD = 'hcm:review-store-upload';
const STORE_UPLOAD = 'hcm:upload-store-file';
const STORE_DISCARD = 'hcm:discard-store-files';
const INPUT_PICK = 'hcm:pick-path-input';
const INPUT_DISCARD = 'hcm:discard-path-input';
const BACKUP_REVIEW_DISCARD = 'hcm:discard-backup-review';
const OUTPUT_PICK = 'hcm:pick-backup-output';
const OUTPUT_DISCARD = 'hcm:discard-backup-output';
const EXTERNAL_OPEN = 'hcm:open-official-link';
const DESKTOP_OPERATIONS = ['install', 'update', 'repair', 'recover'];
const ZIP_OPERATIONS = ['portable-inspect', 'portable-restore'];
const ZIP_EXPORTS = ['portable-export', 'portable-create-export'];
const MANAGED_FIELDS = new Map([
    ['install', []], ['install-after-purge', []], ['inspect-cloud', []], ['inspect-storage', []], ['inspect-recovery', []],
    ...['update', 'repair-service', 'recover-transaction', 'helper-pair', 'helper-unpair', 'portable-create',
        'delete-backups', 'delete-retained', 'delete-all', 'agent-rollback', 'agent-recover'].map(operation =>
        [operation, ['reference']]),
    ...['cloud-provider', 'cloud-provider-online', 'cloud-settings-recover', 'cloud-approve-servers',
        'cloud-withdraw-servers', 'recover-writer', 'recheck'].map(operation => [operation, ['reference', 'environment']]),
    ...['assign-servers', 'system-startup', 'windows-startup'].map(operation => [operation, ['reference', 'assignments']]),
    ...['remove-managed', 'resume-removal'].map(operation => [operation, ['reference', 'removalMode']]),
    ...['reinstall', 'recover-update', 'portable-recover'].map(operation => [operation, ['reference', 'choice']]),
    ['cloud-select-default', ['reference', 'environment', 'profile']],
    ['delete-backup', ['reference', 'backup']], ['agent-upgrade', ['reference', 'agent']],
    ['remove-profile', ['reference', 'environment', 'profile']],
    ['credentials', ['reference', 'environment', 'profile', 'keys']],
    ['dispatch', ['reference', 'environment', 'profiles']],
]);
const ASSETS = new Map([
    ['/', ['manager.html', 'text/html; charset=utf-8']],
    ['/manager.js', ['manager.js', 'text/javascript; charset=utf-8']],
    ['/manager_assignments.js', ['manager_assignments.js', 'text/javascript; charset=utf-8']],
    ['/manager.css', ['manager.css', 'text/css; charset=utf-8']],
    ['/manager_base.css', ['manager_base.css', 'text/css; charset=utf-8']],
]);
const STATUS_ROUTES = new Set([
    'overview', 'discovery', 'inventory', 'report', 'workflow/result',
    'agents/confinement', 'models', 'models/rescan', 'models/startup',
    'models/result', 'service/result', 'maintenance/result', 'desktop/result',
    'files/status?store=library&path=', 'files/status?store=safe&path=',
    'managed/result', 'managed/desktop/cloud',
    'managed/desktop/local', 'agents/dispatch', 'agents/privacy', 'prerequisite/result', 'docker/result',
]);
const APPROVAL_ROUTES = new Set(['workflow/apply', 'workflow/cancel', 'docker/apply', 'prerequisite/apply', 'desktop/apply', 'managed/apply']);

function officialLink(value) {
    if (typeof value !== 'string' || value.length > 256 || /[\\\p{C}]/u.test(value)) return null;
    try {
        const url = new URL(value);
        if (url.protocol !== 'https:' || url.username || url.password || url.port || url.search || url.hash ||
            url.href !== value) return null;
        if (url.hostname === 'github.com' && /^\/alexchwong\/hermes-container-manager\/(?:releases\/tag\/v[0-9]+\.[0-9]+\.[0-9]+|blob\/main\/README\.md)$/.test(url.pathname)) return url.href;
        if (url.hostname === 'lmstudio.ai' && url.pathname === '/docs/app') return url.href;
        if (url.hostname === 'docs.ollama.com' && url.pathname === '/') return url.href;
    } catch {
        return null;
    }
    return null;
}

function allowedChange(route, body) {
    if (!body || typeof body !== 'object' || Array.isArray(body)) return false;
    const keys = Object.keys(body);
    const isReference = (value) => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
    if (route === 'managed/tools/repair') return keys.length === 1 && typeof body.version === 'string' &&
        /^[0-9]+\.[0-9]+\.[0-9]+(?:-dev)?$/.test(body.version);
    if (route === 'native/rescan') return !keys.length;
    if (route === 'review/cancel') return keys.length === 2 &&
        ['managed', 'docker', 'prerequisite', 'service', 'desktop', 'desktop-cleanup', 'maintenance', 'workflow'].includes(body.family) &&
        typeof body.code === 'string' && /^[A-Za-z0-9_-]{32,64}$/.test(body.code);
    const role = ['local', 'cloud'].includes(body.environment);
    if (['docker/plan', 'backup/restore-agent', 'backup/restore-review', 'backup/key-reminded',
        'desktop/older-data-noted', 'windows-helper/open'].includes(route)) return keys.length === 0;
    if (route === 'managed/plan') {
        if (ZIP_EXPORTS.includes(body.operation)) {
            return typeof body.outputReference === 'string' && /^[a-f0-9]{48}$/.test(body.outputReference) &&
                typeof body.reference === 'string' && /^[a-f0-9]{64}$/.test(body.reference) &&
                (body.operation === 'portable-export' ? typeof body.backup === 'string' && /^[a-f0-9]{32}$/.test(body.backup)
                    && keys.length === 4 : keys.length === 3);
        }
        if (ZIP_OPERATIONS.includes(body.operation)) {
            const external = typeof body.source === 'string' && /^[a-f0-9]{48}$/.test(body.source);
            const saved = typeof body.backup === 'string' && /^[a-f0-9]{32}$/.test(body.backup);
            return external !== saved && keys.every(key =>
                ['operation', external ? 'source' : 'backup', 'reference', 'destinationReference', 'agent'].includes(key));
        }
        const fields = MANAGED_FIELDS.get(body.operation);
        return fields !== undefined && keys.every(key => key === 'operation' || fields.includes(key)) &&
            (!keys.includes('reference') || isReference(body.reference)) && (!keys.includes('environment') || role) &&
            (!keys.includes('removalMode') || body.removalMode === 'keep');
    }
    if (route === 'managed/desktop') return role && keys.every(key => key === 'environment' ||
        ['actionReference', 'switchReference'].includes(key) && isReference(body[key]));
    if (['managed/desktop/stop', 'managed/desktop/restart'].includes(route)) return role && keys.length === 2 && isReference(body.reference);
    if (route === 'managed/desktop/reset') return role && keys.length === 2 && body.confirm === true;
    if (route === 'managed/profile-removal') return role && keys.every(key => ['environment', 'profile'].includes(key)) &&
        typeof body.profile === 'string' && /^[a-z][a-z0-9-]{0,63}$/.test(body.profile);
    if (route === 'maintenance/plan') return keys.length === 4 && body.action === 'provider-startup' &&
        typeof body.server === 'string' && typeof body.enable === 'boolean' && isReference(body.reference);
    if (route === 'desktop/plan') {
        return DESKTOP_OPERATIONS.includes(body.operation) && keys.includes('operation') &&
            (keys.length === 1 || (keys.length === 2 && body.operation !== 'recover' &&
                typeof body.source === 'string' && /^[a-f0-9]{48}$/.test(body.source)));
    }
    if (keys.length !== 1) return false;
    if (route === 'workflow/plan') return keys[0] === 'operation' && ['setup', 'upgrade'].includes(body.operation);
    if (route === 'prerequisite/plan') return keys[0] === 'kind' && ['bubblewrap', 'xephyr', 'nftables'].includes(body.kind);
    if (route === 'versions/check') return keys[0] === 'app' && ['hcm', 'managed-agent', 'desktop-linux', 'desktop-windows'].includes(body.app);
    if (['desktop/cleanup/plan', 'models/default-test', 'managed/check-cloud'].includes(route)) return keys[0] === 'reference' && isReference(body.reference);
    if (route === 'desktop/cleanup/apply') return typeof body.code === 'string' && /^[A-Za-z0-9_-]{43}$/.test(body.code);
    if (route === 'maintenance/apply') return typeof body.code === 'string' && /^[a-f0-9]{32}$/.test(body.code);
    return APPROVAL_ROUTES.has(route) && keys[0] === 'code' && typeof body.code === 'string' && /^[a-f0-9]{64}$/.test(body.code);
}

protocol.registerSchemesAsPrivileged([{
    scheme: 'hcm',
    privileges: { standard: true, secure: true },
}]);

async function createDesktopWindow(assetsRoot, getSession, refreshStatus, startTerminalRequest, startFileActivity) {
    const selections = new StoreSelections();
    let pathInput;
    let backupOutput;
    let backupReview;
    let choosingPathInput = false;
    const assets = new Map();
    for (const [url, [filename, type]] of ASSETS) {
        assets.set(url, { body: await readFile(path.join(assetsRoot, filename)), type });
    }
    const isolated = session.fromPartition('hcm-desktop');
    isolated.setPermissionCheckHandler(() => false);
    isolated.setPermissionRequestHandler((_contents, _permission, accept) => accept(false));
    const denyDownload = event => event.preventDefault();
    isolated.on('will-download', denyDownload);
    isolated.webRequest.onBeforeRequest((details, done) => {
        done({ cancel: !details.url.startsWith(ORIGIN + '/') });
    });

    isolated.protocol.handle('hcm', (request) => {
        const url = new URL(request.url);
        const asset = request.method === 'GET' && url.host === 'desktop' && !url.search && !url.hash
            ? assets.get(url.pathname) : undefined;
        if (!asset) {
            return new Response(null, { status: 404 });
        }
        return new Response(asset.body, {
            headers: {
                'Content-Type': asset.type,
                'Cache-Control': 'no-store',
                'X-Content-Type-Options': 'nosniff',
                'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
            },
        });
    });

    const channels = [];
    const dispose = () => {
        for (const channel of channels.splice(0)) ipcMain.removeHandler(channel);
        selections.prune(undefined);
        isolated.protocol.unhandle('hcm');
        isolated.webRequest.onBeforeRequest(null);
        isolated.removeListener('will-download', denyDownload);
    };
    let window;
    try {
        window = new BrowserWindow({
            show: false,
            width: 1200,
            height: 820,
            webPreferences: {
                session: isolated,
                preload: path.join(__dirname, 'preload.cjs'),
                sandbox: true,
                contextIsolation: true,
                nodeIntegration: false,
                webSecurity: true,
                spellcheck: false,
                devTools: false,
            },
        });
        window.once('closed', dispose);
        window.hasPendingFileSelection = () => selections.hasPending(getSession()) ||
            (pathInput?.session === getSession() && pathInput?.expires > Date.now()) ||
            (backupOutput?.session === getSession() && (backupOutput.started || backupOutput.expires > Date.now()));
        window.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
        window.webContents.on('will-navigate', (event) => event.preventDefault());
        window.webContents.on('will-attach-webview', (event) => event.preventDefault());
        window.webContents.on('before-input-event', (event, input) => {
            if (input.key === 'F5' || ((input.control || input.meta) && input.key.toLowerCase() === 'r')) {
                event.preventDefault();
            }
        });
    } catch (error) {
        if (window) window.destroy();
        else dispose();
        throw error;
    }
    function trustedFrame(event) {
        if (window.isDestroyed()) return false;
        const frame = event.senderFrame;
        return event.sender === window.webContents && frame === window.webContents.mainFrame &&
            frame?.url === ORIGIN + '/';
    }
    function handle(channel, listener) {
        try {
            ipcMain.handle(channel, listener);
            channels.push(channel);
        } catch (error) {
            window.destroy();
            throw error;
        }
    }
    handle(CHANNEL, async (event, route) => {
        const frame = event.senderFrame;
        if (!trustedFrame(event) || !STATUS_ROUTES.has(route)) {
            return { status: 403, payload: { error: 'This request is unavailable in the current HCM session.' } };
        }
        const current = getSession();
        const unavailable = { status: 503, payload: { error: 'The private HCM backend is unavailable. Reopen HCM.' } };
        if (!current) return unavailable;
        if (refreshStatus && ['overview', 'discovery'].includes(route)) {
            try {
                await refreshStatus(route);
            } catch (error) {
                return { status: 503, payload: { error: error.message } };
            }
        }
        const isCurrent = () => getSession() === current && !window.isDestroyed() && frame === window.webContents.mainFrame;
        if (!isCurrent()) return unavailable;
        try {
            const result = await sessionRequest(current, '/api/' + route, undefined, isCurrent);
            return isCurrent() ? result : unavailable;
        } catch {
            return unavailable;
        }
    });
    handle(CHANGE, async (event, route, body) => {
        if (!trustedFrame(event) || !allowedChange(route, body)) {
            return { status: 403, payload: { error: 'This change is unavailable in the current HCM desktop session.' } };
        }
        const current = getSession();
        if (!current) return { status: 503, payload: { error: 'The private HCM backend is unavailable. Reopen HCM.' } };
        let localSource;
        let localOutput;
        if (['desktop/plan', 'managed/plan'].includes(route) && body.source) {
            localSource = pathInput;
            const consumer = route === 'desktop/plan' ? 'appimage' : 'portable-zip';
            if (localSource?.id !== body.source || localSource.session !== current ||
                localSource.consumer !== consumer || localSource.operation !== body.operation || localSource.expires <= Date.now()) {
                return { status: 409, payload: { error: 'Choose the original file again before reviewing.' } };
            }
            body = { ...body, source: localSource.reference };
        }
        if (route === 'managed/plan' && body.outputReference) {
            localOutput = backupOutput;
            if (localOutput?.id !== body.outputReference || localOutput.session !== current ||
                localOutput.operation !== body.operation || localOutput.expires <= Date.now()) {
                return { status: 409, payload: { error: 'Choose a new portable ZIP destination before reviewing.' } };
            }
            body = { ...body, outputReference: localOutput.reference };
        }
        let writing;
        if (route === 'managed/apply' && backupOutput?.session === current && backupOutput.code === body.code) {
            writing = backupOutput;
            try {
                if (writing.started || writing.expires <= Date.now()) throw new Error();
                await checkUnusedDestination(writing.path, writing.size);
            } catch {
                return { status: 409, payload: { error: 'The ZIP destination or free space changed. Choose a new destination.' } };
            }
        }
        const complete = route.endsWith('/apply') ? startTerminalRequest?.() : undefined;
        try {
            const result = await sessionRequest(current, '/api/' + route, body,
                () => getSession() === current && !window.isDestroyed() && trustedFrame(event));
            if (localSource && result.status === 200) {
                if (result.payload.source !== localSource.reference || pathInput !== localSource) {
                    return { status: 409, payload: { error: 'The selected file changed. Review it again.' } };
                }
                localSource.review = result.payload.code;
                result.payload.source = localSource.id;
            }
            if (localOutput && result.status === 200) {
                if (result.payload.outputReference !== localOutput.reference || backupOutput !== localOutput) {
                    return { status: 409, payload: { error: 'The ZIP destination changed. Review the export again.' } };
                }
                const size = result.payload.outputSize ?? '0';
                if (!/^(0|[1-9][0-9]{0,18})$/.test(size) || BigInt(size) >= (1n << 63n)) {
                    return { status: 409, payload: { error: 'The reviewed portable ZIP length is unsupported.' } };
                }
                localOutput.size = BigInt(size);
                localOutput.code = result.payload.code;
                result.payload.outputReference = localOutput.id;
            }
            if (route === 'managed/plan' && result.status === 200 && result.payload?.nativeBackup) {
                backupReview = { code: result.payload.code, operation: body.operation, session: current };
            }
            if (writing && result.status === 202) {
                writing.started = true;
                void receiveExport(writing, () => current === getSession() && trustedFrame(event));
            }
            return result;
        } catch {
            return { status: 503, payload: { error: 'The private HCM response could not be verified. Check Activity before retrying the change.' } };
        } finally {
            complete?.();
        }
    });
    async function checkUnusedDestination(filename, size) {
        const directory = path.dirname(filename);
        const resolved = await realpath(directory);
        const same = process.platform === 'win32' ? directory.toUpperCase() === resolved.toUpperCase() : directory === resolved;
        if (!same) throw new Error('Choose a destination folder without links.');
        try {
            await lstat(filename);
            throw new Error('Choose a new ZIP name.');
        } catch (error) {
            if (error.code !== 'ENOENT') throw error;
        }
        const free = await statfs(directory, { bigint: true });
        if (free.bavail * free.bsize < size + 64n * 1024n ** 2n) throw new Error('Free space for the ZIP before retrying.');
    }
    async function nativeDestination(filename) {
        if (process.platform === 'win32') {
            const launcher = path.join(path.dirname(process.execPath), 'hcm-desktop.exe');
            const parent = await windowsOutputParent(launcher, filename);
            if (!parent) throw new Error('Choose a private destination on a supported Windows volume.');
            return (length, digest) => windowsOutput(launcher, filename, parent, length, digest);
        }
        const directory = await lstat(path.dirname(filename), { bigint: true });
        if (!directory.isDirectory() || directory.uid !== BigInt(process.getuid()) || directory.mode & 0o022n) {
            throw new Error('Choose a private destination folder owned by your account.');
        }
        const parent = [String(directory.dev), String(directory.ino)];
        return (length, digest) => linuxOutput(filename, parent, length, digest);
    }
    handle(OUTPUT_PICK, async (event, operation) => {
        const current = getSession();
        if (!current || !trustedFrame(event) || !ZIP_EXPORTS.includes(operation) || backupOutput?.started) return { status: 'refused' };
        const complete = startFileActivity?.();
        if (startFileActivity && !complete) return { status: 'refused' };
        try {
            const selected = await dialog.showSaveDialog(window, { defaultPath: 'Hermes-backup.zip',
                filters: [{name: 'Portable backup', extensions: ['zip']}] });
            if (selected.canceled) return { status: 'cancelled' };
            const file = selected.filePath;
            if (!file || !path.isAbsolute(file) || !/\.zip$/i.test(file) ||
                getSession() !== current || !trustedFrame(event)) return { status: 'refused' };
            await checkUnusedDestination(file, 0n);
            const output = await nativeDestination(file);
            backupOutput = { id: randomBytes(24).toString('hex'), reference: randomBytes(32).toString('hex'),
                session: current, operation, expires: Date.now() + 600000, path: file, output, size: 0n };
            return { status: 'selected', id: backupOutput.id, name: path.basename(file) };
        } catch {
            return { status: 'refused', message: 'Choose an unused ZIP name in a private folder with enough free space.' };
        } finally {
            complete?.();
        }
    });
    handle(OUTPUT_DISCARD, async (event, id) => {
        const entry = backupOutput;
        if (!trustedFrame(event) || entry?.id !== id || entry.started) return;
        backupOutput = undefined;
        try {
            await sessionRequest(entry.session, '/api/transfers/discard', { reference: entry.reference },
                () => getSession() === entry.session && trustedFrame(event));
        } catch {
            // An expired or disconnected review cannot start a portable export.
        }
    });
    async function receiveExport(entry, isCurrent) {
        const complete = startFileActivity?.();
        let status = 'uncertain';
        try {
            const response = await receivePortableExport(entry.session, entry.reference, entry.output, isCurrent);
            const result = response?.payload?.status;
            status = result === 'saved' || result === 'uncertain' ? result : 'refused';
        } catch {
            status = 'uncertain';
        } finally {
            try {
                await sessionRequest(entry.session, '/api/transfers/published', { reference: entry.reference, status },
                    () => getSession() === entry.session);
            } catch {
                // The saved receipt and any complete destination remain available.
            } finally {
                if (backupOutput === entry) backupOutput = undefined;
                complete?.();
            }
        }
    }
    handle(INPUT_PICK, async (event, consumer, operation, review) => {
        const current = getSession();
        const isCurrent = () => current && getSession() === current && trustedFrame(event);
        const appimage = consumer === 'appimage';
        const backupKey = consumer === 'backup-key';
        const backup = backupReview;
        const reviewedBackup = backup?.session === current &&
            backup.operation === operation && backup.code === review &&
            typeof review === 'string' && /^[a-f0-9]{64}$/.test(review);
        const supported = appimage ? operation !== 'recover' && DESKTOP_OPERATIONS.includes(operation) :
            ZIP_OPERATIONS.includes(operation) && (consumer === 'portable-zip' || backupKey && reviewedBackup);
        if (!isCurrent() || choosingPathInput || !supported) return { status: 'refused' };
        const complete = startFileActivity?.();
        if (startFileActivity && !complete) return { status: 'refused', message: 'Finish the pending session change first.' };
        choosingPathInput = true;
        let handle;
        let keyBytes;
        try {
            const filters = appimage ? [{ name: 'Official Linux AppImage', extensions: ['AppImage'] }] :
                backupKey ? [{ name: 'Private backup key', extensions: ['json'] }] : [{ name: 'Portable backup', extensions: ['zip'] }];
            const selected = await dialog.showOpenDialog(window, {
                properties: ['openFile'], filters,
            });
            if (selected.canceled) return { status: 'cancelled' };
            const filename = selected.filePaths[0];
            if (!isCurrent() || !filename || !path.isAbsolute(filename)) return { status: 'refused' };
            const name = path.basename(filename);
            const maximum = appimage ? 2n * 1024n ** 3n : backupKey ? 1024n : (1n << 63n) - 1n;
            let selection;
            if (process.platform === 'win32' && backupKey) {
                const launcher = path.join(path.dirname(process.execPath), 'hcm-desktop.exe');
                keyBytes = await windowsReadBackupKey(launcher, filename);
                if (!keyBytes) return { status: 'refused', message: 'Choose the original key file with a private owner-only Windows file ACL.' };
                selection = { bytes: keyBytes, size: BigInt(keyBytes.length) };
            } else if (process.platform === 'win32') {
                const opened = await openSelection(filename, null, maximum);
                handle = opened.handle;
                selection = { handle, size: opened.stat.size,
                    unchanged: async () => sameFile(opened.stat, await handle.stat({ bigint: true })) &&
                        sameFile(opened.stat, await lstat(filename, { bigint: true })) };
            } else {
                const info = await lstat(filename, { bigint: true });
                if (!info.isFile()) return { status: 'refused', message: 'Choose a regular file.' };
                selection = { path: filename, size: info.size,
                    identity: [info.dev, info.ino, info.mode, info.size, info.mtimeNs, info.ctimeNs].map(String) };
            }
            if (selection.size <= 0n || selection.size > maximum) {
                return { status: 'refused', message: 'Choose a nonempty file within the supported size.' };
            }
            const reference = randomBytes(32).toString('hex');
            const receive = appimage ? importAppImage : backupKey ? importBackupKey : importPortableZip;
            const stillReviewed = () => isCurrent() && (!backupKey || backupReview === backup && backup.code === review);
            const result = await receive(current, reference, operation, name, { ...selection, review }, stillReviewed);
            if (result.status !== 201 || result.payload.status !== 'selected' || !isCurrent()) {
                return { status: 'refused', message: 'The selected file could not be verified. Check available space and choose it again.' };
            }
            if (backupKey) return { status: 'selected', id: randomBytes(24).toString('hex'), name };
            pathInput = { id: randomBytes(24).toString('hex'), reference, session: current, consumer, operation, expires: Date.now() + 600000 };
            return { status: 'selected', id: pathInput.id, name };
        } catch {
            return { status: 'refused', message: 'Choose a matching regular file from a normal local folder.' };
        } finally {
            keyBytes?.fill(0);
            if (handle) await handle.close().catch(() => {});
            choosingPathInput = false;
            complete?.();
        }
    });
    handle(INPUT_DISCARD, async (event, id) => {
        const current = getSession();
        if (!trustedFrame(event) || !pathInput || id !== pathInput.id || current !== pathInput.session) return;
        const entry = pathInput;
        pathInput = undefined;
        try {
            await sessionRequest(current, '/api/transfers/discard', { reference: entry.reference },
                () => getSession() === current && trustedFrame(event));
        } catch {
            // The transfer expires and is released with its private backend session.
        }
    });
    handle(EXTERNAL_OPEN, async (event, value) => {
        const target = officialLink(value);
        if (!trustedFrame(event) || !window.isFocused() || !target) return false;
        try {
            await shell.openExternal(target);
            return true;
        } catch {
            return false;
        }
    });
    handle(BACKUP_REVIEW_DISCARD, async (event, code) => {
        const current = getSession();
        if (!trustedFrame(event) || backupReview?.session !== current || backupReview?.code !== code) return;
        backupReview = undefined;
        try {
            await sessionRequest(current, '/api/transfers/discard', { reference: code },
                () => getSession() === current && trustedFrame(event));
        } catch {
            // The owner can start a fresh review in the same session.
        }
    });
    handle(STORE_READ, async (event, action, store, relative) => {
        const route = storeRoute(action, store, relative);
        if (!route || !trustedFrame(event)) {
            return { status: 403, payload: { error: 'Choose a valid file or folder in the current HCM store.' } };
        }
        const current = getSession();
        const isCurrent = () => current && getSession() === current && !window.isDestroyed() && trustedFrame(event);
        const unavailable = { status: 503, payload: { error: 'The private file service is unavailable. Refresh File System or check Managed Hermes.' } };
        if (!isCurrent()) return unavailable;
        try {
            const result = await sessionRequest(current, route, undefined, isCurrent);
            return isCurrent() ? result : unavailable;
        } catch {
            return unavailable;
        }
    });
    handle(STORE_CHANGE, async (event, action, store, relative, body) => {
        const route = storeRoute(action, store, relative, true);
        if (!route || !trustedFrame(event) || !body || typeof body !== 'object' || Array.isArray(body)) {
            return { status: 403, payload: { error: 'Choose a supported change in the current HCM store.', outcome: 'refused' } };
        }
        const current = getSession();
        if (!current) return { status: 503, payload: { error: 'The private file service is unavailable.', outcome: 'refused' } };
        const complete = startFileActivity?.();
        if (startFileActivity && !complete) {
            return { status: 409, payload: { error: 'Finish the pending HCM session change before changing files.', outcome: 'refused' } };
        }
        try {
            return await sessionRequest(current, route, body,
                () => getSession() === current && trustedFrame(event));
        } catch {
            return { status: 502, payload: { error: 'The file change could not be verified. Refresh the store before retrying.', uncertain: true } };
        } finally {
            complete?.();
        }
    });
    async function saveOutput(event, name, receive) {
        const current = getSession();
        const isCurrent = () => current && getSession() === current && trustedFrame(event);
        if (!isCurrent()) return { status: 'refused', message: 'Reopen HCM and review the file before saving.' };
        let complete;
        try {
            complete = startFileActivity?.();
            if (startFileActivity && !complete) return { status: 'refused', message: 'Finish the pending HCM session change before saving.' };
            const selected = await dialog.showSaveDialog(window, { defaultPath: name });
            if (selected.canceled) return { status: 'cancelled' };
            if (!isCurrent() || !selected.filePath || !path.isAbsolute(selected.filePath)) {
                return { status: 'refused', message: 'The session or destination changed. Review the file and choose a destination again.' };
            }
            const createOutput = await nativeDestination(selected.filePath);
            const result = await receive(current, createOutput, isCurrent);
            if (result.status === 200 && result.payload.status === 'saved') {
                return { status: 'saved', name: path.basename(selected.filePath) };
            }
            if (result.payload.status === 'occupied') return { status: 'refused', message: 'Choose a new name. The existing file was preserved.' };
            if (result.payload.status === 'uncertain') return { status: 'uncertain', message: 'Inspect the selected folder before retrying the save.' };
            return { status: 'refused', message: result.payload.error || 'Choose a supported destination and review the file again.' };
        } catch (error) {
            if (error.code === 'HCM_STORE_SOURCE_CHANGED') {
                return { status: 'refused', message: 'The reviewed source changed. Refresh File System and select it again.' };
            }
            return { status: 'uncertain', message: 'The save could not be verified. Inspect the selected folder before retrying.' };
        } finally {
            complete?.();
        }
    }
    handle(STORE_SAVE, (event, store, relative, source) => {
        if (!trustedFrame(event) || !downloadRoute(store, relative) || typeof source !== 'string' || !/^[a-f0-9]{64}$/.test(source)) {
            return { status: 'refused', message: 'Refresh File System and select a verified file before saving.' };
        }
        return saveOutput(event, relative.split('/').at(-1), (current, output, isCurrent) =>
            receiveStoreDownload(current, store, relative, source, output, isCurrent));
    });
    handle(STORE_ARCHIVE, (event, store, name, archive, selection) => {
        if (!trustedFrame(event) || !archiveRoute(store, archive) || typeof name !== 'string' ||
            !/^.+\.zip$/i.test(name) || /[<>"|?*/\\:\p{C}]/u.test(name) || Buffer.byteLength(name) > 255) {
            return { status: 'refused', message: 'Review the store archive and choose a valid ZIP name.' };
        }
        return saveOutput(event, name, (current, output, isCurrent) =>
            receiveStoreArchive(current, store, archive, selection, output, isCurrent));
    });
    handle(STORE_PICK, async (event, store, destination, droppedPaths) => {
        if (!trustedFrame(event) || !['imports', 'safe'].includes(store) || typeof destination !== 'string' ||
            (store === 'imports' && !destination)) return { status: 'refused', message: 'Choose a writable store folder.' };
        const current = getSession();
        const isCurrent = () => current && getSession() === current && trustedFrame(event);
        if (!isCurrent()) return { status: 'refused', message: 'Reopen HCM and select the files again.' };
        const complete = startFileActivity?.();
        if (startFileActivity && !complete) return { status: 'refused', message: 'Finish the pending HCM session change before choosing files.' };
        try {
            let paths = droppedPaths;
            if (paths === undefined) {
                const selected = await dialog.showOpenDialog(window, { properties: ['openFile', 'multiSelections'] });
                if (selected.canceled) return { status: 'cancelled' };
                paths = selected.filePaths;
            }
            if (!isCurrent()) return { status: 'refused', message: 'The session changed. Select the files again.' };
            const files = await selections.select(paths, { session: current, store, destination });
            if (!isCurrent()) {
                selections.discard(files.map((file) => file.id));
                return { status: 'refused', message: 'The session changed. Select the files again.' };
            }
            return { status: 'selected', files };
        } catch {
            return { status: 'refused', message: 'Choose uniquely named readable files of at most 256 MiB in a stable location.' };
        } finally {
            complete?.();
        }
    });
    handle(STORE_REVIEW_UPLOAD, async (event, id, store, relative) => {
        const current = getSession();
        const isCurrent = () => current && getSession() === current && trustedFrame(event);
        try {
            if (!isCurrent()) throw new Error();
            const selected = selections.lookup(id, current, store, relative);
            selected.approval = null;
            const result = await reviewStoreUpload(current, store, relative, isCurrent);
            if (result.status === 200 && isCurrent()) {
                const unchanged = selections.lookup(id, current, store, relative);
                unchanged.approval = result.payload.approval;
            }
            return result;
        } catch {
            return { status: 409, payload: { outcome: 'refused', error: 'The file selection changed. Choose the files and destination again.' } };
        }
    });
    handle(STORE_UPLOAD, async (event, id, store, relative, approval) => {
        const current = getSession();
        const isCurrent = () => current && getSession() === current && trustedFrame(event);
        if (!isCurrent()) return { status: 403, payload: { outcome: 'refused', error: 'Reopen HCM and select the files again.' } };
        const complete = startFileActivity?.();
        if (startFileActivity && !complete) {
            return { status: 409, payload: { outcome: 'refused', error: 'Finish the pending HCM session change before uploading.' } };
        }
        let selected;
        try {
            selected = await selections.consume(id, current, store, relative, approval);
            return await uploadStoreFile(current, store, relative, approval, selected, isCurrent);
        } catch {
            return selected ? { status: 502, payload: { uncertain: true, error: 'The upload could not be verified. Refresh the destination before retrying.' } }
                : { status: 409, payload: { outcome: 'refused', error: 'The selected file or approval changed. Choose the file and review it again.' } };
        } finally {
            if (selected) await selected.handle.close().catch(() => {});
            complete?.();
        }
    });
    handle(STORE_DISCARD, (event, ids) => {
        if (trustedFrame(event) && Array.isArray(ids) && ids.length <= 64) selections.discard(ids);
    });
    try {
        await window.loadURL(ORIGIN + '/');
        if (!await window.webContents.executeJavaScript("typeof globalThis.hcmDesktop?.read === 'function'")) {
            throw new Error('The sandboxed HCM interface did not start. Repair the installed desktop package.');
        }
        window.show();
        return window;
    } catch (error) {
        window.destroy();
        throw error;
    }
}

function keepDesktopWindow(window, mayEnd, mayHide = () => true) {
    window.on('close', (event) => {
        if (!mayEnd()) {
            event.preventDefault();
            if (mayHide()) window.hide();
        }
    });
}

module.exports = { createDesktopWindow, keepDesktopWindow, officialLink };
