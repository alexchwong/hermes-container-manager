'use strict';

if (process.sandboxed !== true || process.contextIsolated !== true) {
    throw new Error('HCM requires a sandboxed, isolated renderer. Repair the installed desktop package.');
}

const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('hcmDesktop', Object.freeze({
    read: (route) => ipcRenderer.invoke('hcm:read-session', route),
    change: (route, body) => ipcRenderer.invoke('hcm:reviewed-change', route, body),
    readStore: (action, store, path) => ipcRenderer.invoke('hcm:read-store', action, store, path),
    changeStore: (action, store, path, body) => ipcRenderer.invoke('hcm:change-store', action, store, path, body),
    saveStoreFile: (store, path, source) => ipcRenderer.invoke('hcm:save-store-file', store, path, source),
}));
