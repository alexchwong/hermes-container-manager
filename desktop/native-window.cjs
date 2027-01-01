'use strict';

const { BrowserWindow, ipcMain, protocol, session } = require('electron');
const { readFile } = require('node:fs/promises');
const path = require('node:path');
const { sessionRequest } = require('./session-request.cjs');

const ORIGIN = 'hcm://desktop';
const CHANNEL = 'hcm:read-session';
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

protocol.registerSchemesAsPrivileged([{
    scheme: 'hcm',
    privileges: { standard: true, secure: true },
}]);

async function createDesktopWindow(assetsRoot, getSession, refreshStatus) {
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
    window.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
    window.webContents.on('will-navigate', (event) => event.preventDefault());
    window.webContents.on('will-attach-webview', (event) => event.preventDefault());
    window.webContents.on('before-input-event', (event, input) => {
        if (input.key === 'F5' || ((input.control || input.meta) && input.key.toLowerCase() === 'r')) {
            event.preventDefault();
        }
    });
    ipcMain.handle(CHANNEL, async (event, route) => {
        const frame = event.senderFrame;
        if (event.sender !== window.webContents || frame !== window.webContents.mainFrame ||
            frame.url !== ORIGIN + '/' || !STATUS_ROUTES.has(route)) {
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
        } catch (error) {
            if (error.code === 'HCM_SESSION_CHANGED') return unavailable;
            throw error;
        }
    });
    window.once('closed', () => {
        ipcMain.removeHandler(CHANNEL);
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

function keepDesktopWindow(window, mayEnd) {
    window.on('close', (event) => {
        if (!mayEnd()) {
            event.preventDefault();
            window.hide();
        }
    });
}

module.exports = { createDesktopWindow, keepDesktopWindow };
