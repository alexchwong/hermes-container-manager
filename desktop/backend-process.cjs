'use strict';

const { spawn } = require('node:child_process');
const { readSessionReadiness } = require('./session-readiness.cjs');

async function startBackend(command, args, { distribution, direct, version, cwd, env, invalidate }) {
    const child = spawn(command, args, {
        cwd, env, windowsHide: true, stdio: ['pipe', 'pipe', 'ignore'],
    });
    let closed = false;
    const stopped = new Promise((resolve) => {
        child.once('close', (code) => {
            closed = true;
            resolve(code);
        });
    });
    let session;
    let lost = false;
    const loseSession = (error) => {
        if (!lost) {
            lost = true;
            session = undefined;
            invalidate(error);
        }
    };
    const startupError = new Promise((_resolve, reject) => {
        child.once('error', () => {
            const error = new Error('The HCM backend could not start. Check the installed package and its Ubuntu prerequisites.');
            loseSession(error);
            reject(error);
        });
    });
    child.stdin.on('error', loseSession);

    function closeInput() {
        child.stdin.end();
        return stopped;
    }

    try {
        const ready = await Promise.race([
            startupError,
            readSessionReadiness(child.stdout, {
                distribution, pid: direct ? child.pid : undefined, version, invalidate: loseSession,
            }),
        ]);
        if (lost) {
            throw new Error('The private HCM backend closed during startup. Reopen HCM.');
        }
        session = ready;
    } catch (error) {
        closeInput();
        throw error;
    }
    return { current: () => session, isStopped: () => closed, closeInput };
}

module.exports = { startBackend };
