'use strict';

if (process.sandboxed !== true || process.contextIsolated !== true) {
    throw new Error('HCM requires a sandboxed, isolated renderer. Repair the installed desktop package.');
}

const { contextBridge, ipcRenderer, webUtils } = require('electron');

window.addEventListener('click', (event) => {
    const link = event.target?.closest?.('a[data-hcm-external]');
    if (!link) return;
    event.preventDefault();
    if (!event.isTrusted || event.button !== 0 || !link.href) return;
    void ipcRenderer.invoke('hcm:open-official-link', link.href).catch(() => {});
}, true);

let dropped;
window.addEventListener('drop', (event) => {
    dropped = undefined;
    if (!event.isTrusted || !event.dataTransfer?.files.length || !webUtils) return;
    const paths = Array.from(event.dataTransfer.files, (file) => webUtils.getPathForFile(file));
    if (paths.length && paths.every(Boolean)) dropped = { paths, time: performance.now() };
}, true);

contextBridge.exposeInMainWorld('hcmDesktop', Object.freeze({
    read: (route) => ipcRenderer.invoke('hcm:read-session', route),
    change: (route, body) => ipcRenderer.invoke('hcm:reviewed-change', route, body),
    pickAppImage: (operation) => ipcRenderer.invoke('hcm:pick-path-input', 'appimage', operation),
    pickPortableZip: (operation) => ipcRenderer.invoke('hcm:pick-path-input', 'portable-zip', operation),
    pickBackupKey: (operation, review) => ipcRenderer.invoke('hcm:pick-path-input', 'backup-key', operation, review),
    discardPathInput: (id) => ipcRenderer.invoke('hcm:discard-path-input', id),
    discardBackupReview: (code) => ipcRenderer.invoke('hcm:discard-backup-review', code),
    pickBackupOutput: (operation) => ipcRenderer.invoke('hcm:pick-backup-output', operation),
    discardBackupOutput: (id) => ipcRenderer.invoke('hcm:discard-backup-output', id),
    readStore: (action, store, path) => ipcRenderer.invoke('hcm:read-store', action, store, path),
    changeStore: (action, store, path, body) => ipcRenderer.invoke('hcm:change-store', action, store, path, body),
    saveStoreFile: (store, path, source) => ipcRenderer.invoke('hcm:save-store-file', store, path, source),
    saveStoreArchive: (store, name, archive, selection) => ipcRenderer.invoke('hcm:save-store-archive', store, name, archive, selection),
    pickStoreFiles: (store, destination, fromDrop = false) => {
        const selection = dropped;
        dropped = undefined;
        if (fromDrop && (!selection || performance.now() - selection.time > 1000)) {
            return Promise.resolve({ status: 'refused', message: 'Drop files from the desktop file manager.' });
        }
        return ipcRenderer.invoke('hcm:pick-store-files', store, destination, fromDrop ? selection.paths : undefined);
    },
    reviewStoreUpload: (id, store, path) => ipcRenderer.invoke('hcm:review-store-upload', id, store, path),
    uploadStoreFile: (id, store, path, approval) => ipcRenderer.invoke('hcm:upload-store-file', id, store, path, approval),
    discardStoreFiles: (ids) => ipcRenderer.invoke('hcm:discard-store-files', ids),
}));
