'use strict';

const { connectPinned } = require('./pinned-connection.cjs');
const { createHash } = require('node:crypto');
const { archiveDigest, archiveRoute, downloadRoute, isStoreRoute, uploadRoute } = require('./store-routes.cjs');
const { readSelectedFile } = require('./store-selection.cjs');

const MAX_REQUEST_BYTES = 8192;
const MAX_HEADER_BYTES = 16384;
const MAX_RESPONSE_BYTES = 8 * 1024 * 1024;
const RESPONSE_TIMEOUT_MS = 30000;
const ROOT_STATUS = /^\/api\/files\/status\?store=(?:library|safe)&path=$/;

function parseHeaders(bytes, limit) {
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
    const large = typeof limit === 'bigint';
    const representation = large ? /^(0|[1-9][0-9]{0,18})$/ : /^(0|[1-9][0-9]{0,9})$/;
    if (!representation.test(length) || headers.has('transfer-encoding')) {
        throw new Error('The private HCM backend sent an unsupported response.');
    }
    const size = large ? BigInt(length) : Number(length);
    if (size > limit) throw new Error('The private HCM backend sent an unsupported response length.');
    return { status: Number(status[1]), length: size, headers };
}

async function readResponse(socket, transfer) {
    let prefix = Buffer.alloc(0);
    let response;
    let observed = typeof transfer?.limit === 'bigint' ? 0n : 0;
    const parts = [];
    let output;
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
            response = parseHeaders(joined.subarray(0, boundary), transfer?.limit ?? MAX_RESPONSE_BYTES);
            const contentType = response.headers.get('content-type');
            if (transfer && response.status === 200) {
                if (contentType !== transfer.mime) {
                    throw new Error('The private HCM backend did not provide the reviewed file.');
                }
                if (transfer.source && response.headers.get('x-hcm-source') !== transfer.source) {
                    const changed = new Error('The reviewed source changed. Refresh File System and select it again.');
                    changed.code = 'HCM_STORE_SOURCE_CHANGED';
                    throw changed;
                }
                const digest = response.headers.get('x-hcm-source');
                if (transfer.requireDigest && (!/^[a-f0-9]{64}$/.test(digest || '') || response.length === 0n)) {
                    throw new Error('The protected ZIP did not provide an exact length and digest.');
                }
                output = transfer.open(response.length, digest);
            } else if (contentType !== 'application/json' || response.length > MAX_RESPONSE_BYTES) {
                throw new Error('The private HCM backend sent an unsupported response.');
            }
            body = joined.subarray(boundary + 4);
            prefix = null;
        }
        observed += typeof observed === 'bigint' ? BigInt(body.length) : body.length;
        if (observed > response.length) {
            throw new Error('The private HCM backend sent more bytes than declared.');
        }
        if (output) await output.write(body);
        else parts.push(body);
    }
    if (!response || observed !== response.length) {
        throw new Error('The private HCM backend response ended early.');
    }
    if (output) {
        transfer.verify();
        return { status: response.status, payload: await output.finish() };
    }
    return { status: response.status, payload: JSON.parse(Buffer.concat(parts).toString('utf8')) };
}

async function sessionRequest(session, route, payload, isCurrent) {
    const hasBody = payload !== undefined;
    const storeRoute = typeof route === 'string' && isStoreRoute(route, hasBody);
    const validRoute = typeof route === 'string' && (storeRoute || /^\/api\/[a-z0-9][a-z0-9/_-]*$/.test(route) ||
        (!hasBody && ROOT_STATUS.test(route)));
    if (!validRoute ||
        typeof session.token !== 'string' || !/^[A-Za-z0-9_-]{43}$/.test(session.token)) {
        throw new Error('The private HCM request is invalid.');
    }
    const body = hasBody ? Buffer.from(JSON.stringify(payload), 'utf8') : null;
    const limit = storeRoute ? (route.startsWith('/api/files/folder?') ? 2048 : 256 * 1024) : MAX_REQUEST_BYTES;
    if (body && body.length > limit) {
        throw new Error('The private HCM request is too large.');
    }
    return exchange(session, route, body, isCurrent);
}

async function exchange(session, route, body, isCurrent, transfer, upload, input) {
    if (typeof session.token !== 'string' || !/^[A-Za-z0-9_-]{43}$/.test(session.token)) {
        throw new Error('The private HCM session is invalid. Reopen HCM.');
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
    }, transfer?.reference ? 2 * 60 * 60 * 1000 : transfer || upload || input ? 30 * 60 * 1000 : RESPONSE_TIMEOUT_MS);
    try {
        verifyCurrent();
        const method = body || upload || input ? 'POST' : 'GET';
        const envelope = [
            method + ' ' + route + ' HTTP/1.0',
            'Host: 127.0.0.1:' + session.port,
            'Origin: hcm://desktop',
            'X-HCM-Token: ' + session.token,
        ];
        if (body) {
            envelope.push('Content-Type: application/json', 'Content-Length: ' + body.length);
        }
        if (upload) {
            envelope.push('Content-Type: application/octet-stream', 'Content-Length: ' + upload.size,
                'X-HCM-Upload-Approval: ' + upload.approval, 'X-HCM-Source-SHA256: ' + upload.digest);
        }
        if (input) {
            const length = input.handle || input.bytes ? BigInt(input.size) : null;
            envelope.push('X-HCM-Transfer-Reference: ' + input.reference, 'X-HCM-Transfer-Direction: import',
                'X-HCM-Transfer-Consumer: ' + input.consumer, 'X-HCM-Transfer-Operation: ' + input.operation);
            if (input.review) envelope.push('X-HCM-Transfer-Review: ' + input.review);
            if (length !== null) {
                envelope.push('Content-Type: application/octet-stream', 'Content-Length: ' + (length + 65n),
                    'X-HCM-Transfer-Length: ' + length, 'X-HCM-Transfer-Name: ' + input.encodedName);
            }
        }
        if (transfer?.reference) {
            envelope.push('X-HCM-Transfer-Reference: ' + transfer.reference,
                'X-HCM-Transfer-Direction: export', 'X-HCM-Transfer-Consumer: portable-zip');
        }
        socket.write(envelope.join('\r\n') + '\r\n\r\n');
        if (body) {
            socket.write(body);
        }
        if (upload) {
            let sent = 0;
            for await (const bytes of readSelectedFile(upload.handle, upload.size)) {
                verifyCurrent();
                await new Promise((resolve, reject) => socket.write(bytes, (error) => error ? reject(error) : resolve()));
                sent += bytes.length;
            }
            if (sent !== upload.size) throw new Error('The exact selected file could not be read.');
        }
        // Never end this side first. The WSL localhost relay then closes the
        // whole connection and the reply is lost. The length frames the body.
        if (input?.bytes) {
            const proof = createHash('sha256').update(input.bytes).digest('hex');
            socket.write(input.bytes);
            socket.write(proof + '\n');
        } else if (input?.handle) {
            const digest = createHash('sha256');
            const length = BigInt(input.size);
            let sent = 0n;
            for await (const bytes of input.handle.createReadStream({ start: 0, autoClose: false })) {
                verifyCurrent();
                sent += BigInt(bytes.length);
                if (sent > length) throw new Error('The selected file grew during transfer.');
                await new Promise((resolve, reject) => socket.write(bytes, (error) => error ? reject(error) : resolve()));
                digest.update(bytes);
            }
            if (sent !== length || !await input.unchanged()) throw new Error('The selected file changed.');
            verifyCurrent();
            socket.write(digest.digest('hex') + '\n');
        }
        return await readResponse(socket, transfer ? { ...transfer, verify: verifyCurrent } : undefined);
    } finally {
        clearTimeout(deadline);
        socket.destroy();
    }
}

async function importAppImage(session, reference, operation, name, selection, isCurrent) {
    if (!/^[a-f0-9]{64}$/.test(reference) || !['install', 'update', 'repair'].includes(operation) ||
        typeof name !== 'string' || !/^HermesBundled-[0-9A-Za-z_.-]+-linux-(?:x86_64|arm64)\.AppImage$/.test(name)) {
        throw new Error('Choose the official Linux AppImage from the reviewed release.');
    }
    return importPathInput(session, reference, 'appimage', operation, name, selection, isCurrent);
}

async function importPortableZip(session, reference, operation, name, selection, isCurrent) {
    if (!/^[a-f0-9]{64}$/.test(reference) || !['portable-inspect', 'portable-restore'].includes(operation) ||
        typeof name !== 'string' || !/^.+\.zip$/i.test(name) || /[\\/:\p{C}]/u.test(name) || Buffer.byteLength(name) > 255) {
        throw new Error('Choose a portable ZIP from the native file picker.');
    }
    return importPathInput(session, reference, 'portable-zip', operation, name, selection, isCurrent);
}

function importPathInput(session, reference, consumer, operation, name, selection, isCurrent) {
    const body = selection.handle || selection.bytes ? null : Buffer.from(JSON.stringify({
        name, path: selection.path, size: String(selection.size), identity: selection.identity,
    }), 'utf8');
    return exchange(session, '/api/transfers/import', body, isCurrent, undefined, undefined, {
        ...selection, reference, consumer, operation, encodedName: Buffer.from(name, 'utf8').toString('base64'),
    });
}

async function importBackupKey(session, reference, operation, name, selection, isCurrent) {
    if (!/^[a-f0-9]{64}$/.test(reference) || !/^[a-f0-9]{64}$/.test(selection.review) ||
        !['portable-inspect', 'portable-restore'].includes(operation) || typeof name !== 'string' ||
        !name || /[\\/:\p{C}]/u.test(name) || Buffer.byteLength(name) > 255) {
        throw new Error('Choose the original backup key for the reviewed ZIP.');
    }
    return importPathInput(session, reference, 'backup-key', operation, name, selection, isCurrent);
}

async function receiveStoreDownload(session, store, relative, source, createOutput, isCurrent) {
    const route = downloadRoute(store, relative);
    if (!route || typeof source !== 'string' || !/^[a-f0-9]{64}$/.test(source)) {
        throw new Error('Review a verified store file before saving a copy.');
    }
    return receiveStoreOutput(session, route, null, { source, mime: 'application/octet-stream', limit: 256 * 1024 * 1024 },
        createOutput, isCurrent);
}

async function receiveStoreArchive(session, store, archive, selection, createOutput, isCurrent) {
    const route = archiveRoute(store, archive);
    if (!route) throw new Error('Review an archive from the current store.');
    let body = null;
    if (archive === undefined) {
        if (!selection || !Array.isArray(selection.items) || selection.items.length < 1 || selection.items.length > 100) {
            throw new Error('Choose between 1 and 100 entries for the ZIP.');
        }
        body = Buffer.from(JSON.stringify(selection), 'utf8');
        if (body.length > 256 * 1024) throw new Error('Choose a smaller selection for the ZIP.');
    }
    return receiveStoreOutput(session, route, body, { digest: archiveDigest(archive), mime: 'application/zip', limit: 272 * 1024 * 1024 },
        createOutput, isCurrent);
}

async function receiveStoreOutput(session, route, body, transfer, createOutput, isCurrent) {
    let output;
    try {
        return await exchange(session, route, body, isCurrent, { ...transfer, open: (length, digest) => {
            output = createOutput(length, transfer.requireDigest ? digest : transfer.digest);
            return output;
        }});
    } catch (error) {
        if (output && (await output.abort()).status === 'occupied') {
            return { status: 409, payload: { status: 'occupied' } };
        }
        throw error;
    } finally {
        await output?.abort();
    }
}

async function receivePortableExport(session, reference, createOutput, isCurrent) {
    if (typeof reference !== 'string' || !/^[a-f0-9]{64}$/.test(reference)) throw new Error('Review the private ZIP export again.');
    return receiveStoreOutput(session, '/api/transfers/export', null, {
        reference, mime: 'application/zip', limit: (1n << 63n) - 1n, requireDigest: true,
    }, createOutput, isCurrent);
}

async function reviewStoreUpload(session, store, relative, isCurrent) {
    const route = uploadRoute('review', store, relative);
    if (!route) throw new Error('Choose a writable store destination.');
    return exchange(session, route, Buffer.alloc(0), isCurrent);
}

async function uploadStoreFile(session, store, relative, approval, selected, isCurrent) {
    const route = uploadRoute('upload', store, relative);
    if (!route || typeof approval !== 'string' || !/^[A-Za-z0-9_-]{43}$/.test(approval) || !/^[a-f0-9]{64}$/.test(selected.digest)) {
        throw new Error('The reviewed upload is unavailable. Choose the file again.');
    }
    return exchange(session, route, null, isCurrent, undefined, { ...selected, approval });
}

module.exports = { importAppImage, importBackupKey, importPortableZip, receivePortableExport, receiveStoreArchive, receiveStoreDownload, reviewStoreUpload, sessionRequest, uploadStoreFile };
