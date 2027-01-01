'use strict';

const { connectPinned } = require('./pinned-connection.cjs');

const MAX_REQUEST_BYTES = 8192;
const MAX_HEADER_BYTES = 16384;
const MAX_RESPONSE_BYTES = 8 * 1024 * 1024;
const RESPONSE_TIMEOUT_MS = 30000;
const ROOT_STATUS = /^\/api\/files\/status\?store=(?:library|safe)&path=$/;

function parseHeaders(bytes) {
    const [statusLine, ...lines] = bytes.toString('latin1').split('\r\n');
    const status = /^HTTP\/1\.0 ([245][0-9]{2}) [\x20-\x7e]+$/.exec(statusLine);
    if (!status) {
        throw new Error('The private HCM backend sent an invalid response status.');
    }
    const headers = new Map();
    for (const line of lines) {
        const parsed = /^([A-Za-z0-9-]+):[ \t]*([^\r\n]*)$/.exec(line);
        if (!parsed) {
            throw new Error('The private HCM backend sent an invalid response header.');
        }
        const name = parsed[1].toLowerCase();
        if (headers.has(name)) {
            throw new Error('The private HCM backend sent duplicate response headers.');
        }
        headers.set(name, parsed[2]);
    }
    const length = headers.get('content-length') ?? '';
    if (!/^(0|[1-9][0-9]{0,7})$/.test(length) || Number(length) > MAX_RESPONSE_BYTES ||
        headers.has('transfer-encoding') || headers.get('content-type') !== 'application/json') {
        throw new Error('The private HCM backend sent an unsupported response.');
    }
    return { status: Number(status[1]), length: Number(length) };
}

async function readResponse(socket) {
    let prefix = Buffer.alloc(0);
    let response;
    let observed = 0;
    const parts = [];
    for await (const bytes of socket) {
        let body = bytes;
        if (!response) {
            const joined = Buffer.concat([prefix, bytes]);
            const boundary = joined.indexOf('\r\n\r\n');
            if (boundary === -1 && joined.length <= MAX_HEADER_BYTES) {
                prefix = joined;
                continue;
            }
            if (boundary < 0 || boundary > MAX_HEADER_BYTES) {
                throw new Error('The private HCM backend response headers are too large.');
            }
            response = parseHeaders(joined.subarray(0, boundary));
            body = joined.subarray(boundary + 4);
            prefix = null;
        }
        observed += body.length;
        if (observed > response.length) {
            throw new Error('The private HCM backend sent more bytes than declared.');
        }
        parts.push(body);
    }
    if (!response || observed !== response.length) {
        throw new Error('The private HCM backend response ended early.');
    }
    return { status: response.status, payload: JSON.parse(Buffer.concat(parts).toString('utf8')) };
}

async function sessionRequest(session, route, payload, isCurrent) {
    const validRoute = typeof route === 'string' && (/^\/api\/[a-z0-9][a-z0-9/_-]*$/.test(route) ||
        (payload === undefined && ROOT_STATUS.test(route)));
    if (!validRoute ||
        typeof session.token !== 'string' || !/^[A-Za-z0-9_-]{43}$/.test(session.token)) {
        throw new Error('The private HCM request is invalid.');
    }
    const body = payload === undefined ? null : Buffer.from(JSON.stringify(payload), 'utf8');
    if (body && body.length > MAX_REQUEST_BYTES) {
        throw new Error('The private HCM request is too large.');
    }
    function verifyCurrent() {
        if (isCurrent && !isCurrent()) {
            const stale = new Error('The private HCM session changed. Review Activity before retrying.');
            stale.code = 'HCM_SESSION_CHANGED';
            throw stale;
        }
    }
    verifyCurrent();
    const socket = await connectPinned(session.port, session.certificateSha256);
    const deadline = setTimeout(() => {
        socket.destroy(new Error('The private HCM request did not finish. Check Activity before retrying.'));
    }, RESPONSE_TIMEOUT_MS);
    try {
        verifyCurrent();
        const method = body ? 'POST' : 'GET';
        const envelope = [
            method + ' ' + route + ' HTTP/1.0',
            'Host: 127.0.0.1:' + session.port,
            'Origin: hcm://desktop',
            'X-HCM-Token: ' + session.token,
        ];
        if (body) {
            envelope.push('Content-Type: application/json', 'Content-Length: ' + body.length);
        }
        socket.write(envelope.join('\r\n') + '\r\n\r\n');
        if (body) {
            socket.write(body);
        }
        return await readResponse(socket);
    } finally {
        clearTimeout(deadline);
        socket.destroy();
    }
}

module.exports = { sessionRequest };
