'use strict';

const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('hcmDesktop', Object.freeze({
    read: (route) => ipcRenderer.invoke('hcm:read-session', route),
}));
