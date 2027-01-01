'use strict';

if (process.sandboxed !== true || process.contextIsolated !== true) {
    throw new Error('HCM requires a sandboxed, isolated renderer. Repair the installed desktop package.');
}

const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('hcmDesktop', Object.freeze({
    read: (route) => ipcRenderer.invoke('hcm:read-session', route),
    change: (route, body) => ipcRenderer.invoke('hcm:reviewed-change', route, body),
}));
