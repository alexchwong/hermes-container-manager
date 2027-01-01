'use strict';

const { BrowserWindow, dialog, ipcMain, protocol, session } = require('electron');
const { randomBytes } = require('node:crypto');
const { lstat, readFile } = require('node:fs/promises');
const path = require('node:path');
const { importAppImage, importBackupKey, importPortableZip, receiveStoreArchive, receiveStoreDownload, reviewStoreUpload, sessionRequest, uploadStoreFile } = require('./session-request.cjs');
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
const DESKTOP_OPERATIONS = ['install', 'update', 'repair', 'recover'];
const ZIP_OPERATIONS = ['portable-inspect', 'portable-restore'];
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
    'managed/desktop/local', 'prerequisite/result', 'docker/result',
]);
const APPROVAL_ROUTES = new Set(['workflow/apply', 'workflow/cancel', 'docker/apply', 'prerequisite/apply', 'desktop/apply', 'managed/apply']);

function allowedChange(route, body) {
    if (!body || typeof body !== 'object' || Array.isArray(body)) return false;
    const keys = Object.keys(body);
    if (['docker/plan', 'backup/restore-agent', 'backup/restore-review'].includes(route)) return keys.length === 0;
    if (route === 'managed/plan') {
        return ZIP_OPERATIONS.includes(body.operation) && typeof body.source === 'string' && /^[a-f0-9]{48}$/.test(body.source) &&
            keys.every(key => ['operation', 'source', 'reference', 'destinationReference', 'agent'].includes(key));
    }
    if (route === 'desktop/plan') {
        return DESKTOP_OPERATIONS.includes(body.operation) && keys.includes('operation') &&
            (keys.length === 1 || (keys.length === 2 && body.operation !== 'recover' &&
                typeof body.source === 'string' && /^[a-f0-9]{48}$/.test(body.source)));
    }
    if (keys.length !== 1) return false;
    if (route === 'workflow/plan') return keys[0] === 'operation' && body.operation === 'setup';
    if (route === 'prerequisite/plan') return keys[0] === 'kind' && ['bubblewrap', 'xephyr', 'nftables'].includes(body.kind);
    return APPROVAL_ROUTES.has(route) && keys[0] === 'code' && typeof body.code === 'string' && /^[a-f0-9]{64}$/.test(body.code);
}

protocol.registerSchemesAsPrivileged([{
    scheme: 'hcm',
    privileges: { standard: true, secure: true },
}]);

async function createDesktopWindow(assetsRoot, getSession, refreshStatus, startTerminalRequest, startFileActivity) {
    const selections = new StoreSelections();
    let pathInput;
    let choosingPathInput = false;
    const isolated = session.fromPartition('hcm-desktop');
    isolated.setPermissionCheckHandler(() => false);
    isolated.setPermissionRequestHandler((_contents, _permission, accept) => accept(false));
    isolated.on('will-download', (event) => event.preventDefault());
    isolated.webRequest.onBeforeRequest((details, done) => {
        done({ cancel: !details.url.startsWith(ORIGIN + '/') });
    });

    const assets = new Map();
    for (const [url, [filename, type]] of ASSETS) {
        assets.set(url, { body: await readFile(path.join(assetsRoot, filename)), type });
    }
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

    const window = new BrowserWindow({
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
    window.hasPendingFileSelection = () => selections.hasPending(getSession()) ||
        (pathInput?.session === getSession() && pathInput?.expires > Date.now());
    window.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
    window.webContents.on('will-navigate', (event) => event.preventDefault());
    window.webContents.on('will-attach-webview', (event) => event.preventDefault());
    window.webContents.on('before-input-event', (event, input) => {
        if (input.key === 'F5' || ((input.control || input.meta) && input.key.toLowerCase() === 'r')) {
            event.preventDefault();
        }
    });
    function trustedFrame(event) {
        if (window.isDestroyed()) return false;
        const frame = event.senderFrame;
        return event.sender === window.webContents && frame === window.webContents.mainFrame &&
            frame?.url === ORIGIN + '/';
    }
    for (const channel of [CHANNEL, CHANGE, STORE_READ, STORE_CHANGE, STORE_SAVE, STORE_ARCHIVE, STORE_PICK,
        STORE_REVIEW_UPLOAD, STORE_UPLOAD, STORE_DISCARD]) ipcMain.removeHandler(channel);
    ipcMain.handle(CHANNEL, async (event, route) => {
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
    ipcMain.handle(CHANGE, async (event, route, body) => {
        if (!trustedFrame(event) || !allowedChange(route, body)) {
            return { status: 403, payload: { error: 'This change is unavailable in the current HCM desktop session.' } };
        }
        const current = getSession();
        if (!current) return { status: 503, payload: { error: 'The private HCM backend is unavailable. Reopen HCM.' } };
        let localSource;
        if (['desktop/plan', 'managed/plan'].includes(route) && body.source) {
            localSource = pathInput;
            const consumer = route === 'desktop/plan' ? 'appimage' : 'portable-zip';
            if (localSource?.id !== body.source || localSource.session !== current ||
                localSource.consumer !== consumer || localSource.operation !== body.operation || localSource.expires <= Date.now()) {
                return { status: 409, payload: { error: 'Choose the original file again before reviewing.' } };
            }
            body = { ...body, source: localSource.reference };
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
            return result;
        } catch {
            return { status: 503, payload: { error: 'The private HCM response could not be verified. Check Activity before retrying the change.' } };
        } finally {
            complete?.();
        }
    });
    ipcMain.handle(INPUT_PICK, async (event, consumer, operation, review) => {
        const current = getSession();
        const isCurrent = () => current && getSession() === current && trustedFrame(event);
        const appimage = consumer === 'appimage';
        const backupKey = consumer === 'backup-key';
        const backup = pathInput;
        const reviewedBackup = backup?.session === current && backup?.consumer === 'portable-zip' &&
            backup.operation === operation && backup.review === review && backup.expires > Date.now() &&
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
            const stillReviewed = () => isCurrent() && (!backupKey || pathInput === backup && backup.review === review);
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
    ipcMain.handle(INPUT_DISCARD, async (event, id) => {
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
    ipcMain.handle(STORE_READ, async (event, action, store, relative) => {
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
    ipcMain.handle(STORE_CHANGE, async (event, action, store, relative, body) => {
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
            let createOutput;
            if (process.platform === 'win32') {
                const launcher = path.join(path.dirname(process.execPath), 'hcm-desktop.exe');
                const parent = await windowsOutputParent(launcher, selected.filePath);
                if (!parent) return { status: 'refused', message: 'Choose a private destination folder on a supported Windows volume.' };
                createOutput = (length, digest) => windowsOutput(launcher, selected.filePath, parent, length, digest);
            } else {
                const directory = await lstat(path.dirname(selected.filePath), { bigint: true });
                if (!directory.isDirectory()) return { status: 'refused', message: 'Choose a normal local destination folder.' };
                const parent = [String(directory.dev), String(directory.ino)];
                createOutput = (length, digest) => linuxOutput(selected.filePath, parent, length, digest);
            }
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
    ipcMain.handle(STORE_SAVE, (event, store, relative, source) => {
        if (!trustedFrame(event) || !downloadRoute(store, relative) || typeof source !== 'string' || !/^[a-f0-9]{64}$/.test(source)) {
            return { status: 'refused', message: 'Refresh File System and select a verified file before saving.' };
        }
        return saveOutput(event, relative.split('/').at(-1), (current, output, isCurrent) =>
            receiveStoreDownload(current, store, relative, source, output, isCurrent));
    });
    ipcMain.handle(STORE_ARCHIVE, (event, store, name, archive, selection) => {
        if (!trustedFrame(event) || !archiveRoute(store, archive) || typeof name !== 'string' ||
            !/^.+\.zip$/i.test(name) || /[<>"|?*/\\:\p{C}]/u.test(name) || Buffer.byteLength(name) > 255) {
            return { status: 'refused', message: 'Review the store archive and choose a valid ZIP name.' };
        }
        return saveOutput(event, name, (current, output, isCurrent) =>
            receiveStoreArchive(current, store, archive, selection, output, isCurrent));
    });
    ipcMain.handle(STORE_PICK, async (event, store, destination, droppedPaths) => {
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
    ipcMain.handle(STORE_REVIEW_UPLOAD, async (event, id, store, relative) => {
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
    ipcMain.handle(STORE_UPLOAD, async (event, id, store, relative, approval) => {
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
    ipcMain.handle(STORE_DISCARD, (event, ids) => {
        if (trustedFrame(event) && Array.isArray(ids) && ids.length <= 64) selections.discard(ids);
    });
    window.once('closed', () => {
        selections.prune(undefined);
        isolated.protocol.unhandle('hcm');
        isolated.webRequest.onBeforeRequest(null);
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

module.exports = { createDesktopWindow, keepDesktopWindow };
