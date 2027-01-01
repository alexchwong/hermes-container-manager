'use strict';

const { TextDecoder } = require('node:util');

const MAX_READY_BYTES = 1024;
const READY_TIMEOUT_MS = 15000;
const READY_ERROR = 'The private HCM backend sent an invalid startup message. Reopen HCM.';
const CLOSED_ERROR = 'The private HCM backend closed. Reopen HCM when the previous session has stopped.';

function readSessionReadiness(stream, { distribution, pid, version, invalidate }) {
    if (typeof invalidate !== 'function') {
        return Promise.reject(new TypeError('The desktop host must invalidate a lost backend session.'));
    }
    return new Promise((resolve, reject) => {
        let pending = Buffer.alloc(0);
        let accepted = false;
        const timeout = setTimeout(() => {
            fail(new Error('The private HCM backend did not start within 15 seconds. Reopen HCM.'));
        }, READY_TIMEOUT_MS);

        stream.on('data', receive);
        stream.on('error', closed);
        stream.once('close', closed);

        function fail(error) {
            clearTimeout(timeout);
            stream.removeListener('data', receive);
            stream.removeListener('error', closed);
            stream.removeListener('close', closed);
            if (accepted) {
                invalidate(error);
            } else {
                reject(error);
            }
        }

        function closed() {
            fail(new Error(CLOSED_ERROR));
        }

        function receive(chunk) {
            if (accepted || !Buffer.isBuffer(chunk) || chunk.length + pending.length > MAX_READY_BYTES) {
                fail(new Error(READY_ERROR));
                return;
            }
            pending = Buffer.concat([pending, chunk]);
            const newline = pending.indexOf(10);
            if (newline === -1) {
                return;
            }
            try {
                if (newline !== pending.length - 1) {
                    throw new Error(READY_ERROR);
                }
                const frame = new TextDecoder('utf-8', { fatal: true }).decode(pending.subarray(0, newline));
                const ready = JSON.parse(frame);
                if (!ready || ready.schema !== 1 || !Number.isSafeInteger(ready.pid) || ready.pid <= 0 ||
                    (pid !== undefined && ready.pid !== pid) || ready.distribution !== distribution ||
                    typeof ready.version !== 'string' || !/^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9.]+)?$/.test(ready.version) ||
                    (version !== undefined && ready.version !== version) ||
                    !Number.isInteger(ready.port) || ready.port < 1 || ready.port > 65535 ||
                    typeof ready.certificateSha256 !== 'string' || !/^[0-9a-f]{64}$/.test(ready.certificateSha256) ||
                    typeof ready.token !== 'string' || !/^[A-Za-z0-9_-]{43}$/.test(ready.token)) {
                    throw new Error(READY_ERROR);
                }
                const result = Object.freeze({
                    pid: ready.pid, port: ready.port, distribution: ready.distribution, version: ready.version,
                    certificateSha256: ready.certificateSha256, token: ready.token,
                });
                pending = Buffer.alloc(0);
                accepted = true;
                clearTimeout(timeout);
                resolve(result);
            } catch {
                fail(new Error(READY_ERROR));
            }
        }
    });
}

module.exports = { readSessionReadiness };
