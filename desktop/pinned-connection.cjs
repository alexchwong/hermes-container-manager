'use strict';

const crypto = require('node:crypto');
const tls = require('node:tls');

const HANDSHAKE_TIMEOUT_MS = 10000;

function connectPinned(port, certificateSha256) {
    if (!Number.isInteger(port) || port < 1 || port > 65535 ||
        typeof certificateSha256 !== 'string' || !/^[0-9a-f]{64}$/.test(certificateSha256)) {
        return Promise.reject(new Error('The private HCM session address is invalid. Reopen HCM.'));
    }
    const expected = Buffer.from(certificateSha256, 'hex');
    return new Promise((resolve, reject) => {
        // The certificate is self-signed. No caller can write to the socket
        // until the certificate from the inherited readiness pipe matches.
        const socket = tls.connect({
            host: '127.0.0.1',
            port,
            minVersion: 'TLSv1.2',
            rejectUnauthorized: false,
        });
        const timer = setTimeout(() => {
            const error = new Error('The private HCM connection did not start. Reopen HCM.');
            error.code = 'HCM_HANDSHAKE_TIMEOUT';
            socket.destroy(error);
        }, HANDSHAKE_TIMEOUT_MS);

        socket.once('error', fail);
        socket.once('close', closed);
        socket.once('secureConnect', () => {
            const certificate = socket.getPeerCertificate().raw;
            if (!certificate || !crypto.timingSafeEqual(crypto.createHash('sha256').update(certificate).digest(), expected)) {
                const mismatch = new Error('The private HCM server could not be verified. Reopen HCM.');
                mismatch.code = 'HCM_PIN_MISMATCH';
                socket.destroy(mismatch);
                return;
            }
            cleanup();
            resolve(socket);
        });

        function cleanup() {
            clearTimeout(timer);
            socket.removeListener('error', fail);
            socket.removeListener('close', closed);
        }

        function fail(error) {
            cleanup();
            if (error.code === 'ECONNREFUSED') {
                const unavailable = new Error('The private HCM listener is unavailable. Reopen HCM.');
                unavailable.code = 'HCM_LISTENER_UNAVAILABLE';
                reject(unavailable);
            } else {
                reject(error);
            }
        }

        function closed() {
            fail(new Error('The private HCM connection closed before verification. Reopen HCM.'));
        }
    });
}

module.exports = { connectPinned };
