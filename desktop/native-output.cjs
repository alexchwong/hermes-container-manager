'use strict';

const { spawn } = require('node:child_process');
const { createHash } = require('node:crypto');

const LINUX_PARENT = '/usr/lib/hermes-container-manager/backend';
const LINUX_ENTRY = 'import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module("hcm.native_output",run_name="__main__")';
const MAX_RESULT = 512;

function privateOutput(command, args) {
    const diagnostic = process.env.HCM_NATIVE_OUTPUT_DIAGNOSTICS === '1';
    const child = spawn(command, args, { stdio: ['pipe', 'pipe', diagnostic ? 'pipe' : 'ignore'], windowsHide: true });
    if (diagnostic) {
        let pending = '';
        child.stderr.setEncoding('utf8');
        child.stderr.on('data', (chunk) => {
            const lines = (pending + chunk).split(/\r?\n/);
            pending = lines.pop().slice(-160);
            for (const line of lines) if (/^HCM output: [a-z-]{1,32} [0-9]{1,6}$/.test(line)) process.stderr.write(line + '\n');
        });
        child.stderr.on('error', () => {});
    }
    child.stdin.on('error', () => {});
    child.stdout.on('error', () => {});
    let response = Buffer.alloc(0);
    child.stdout.on('data', (bytes) => {
        if (response && response.length + bytes.length <= MAX_RESULT) response = Buffer.concat([response, bytes]);
        else response = null;
    });
    const stopped = new Promise((resolve) => {
        child.once('error', () => resolve({ status: 'refused' }));
        child.once('close', (code) => {
            try {
                const result = response && JSON.parse(response.toString('utf8'));
                if (code === 0 && result?.status === 'saved' && /^[a-f0-9]{64}$/.test(result.digest)) {
                    resolve({ status: 'saved', digest: result.digest });
                } else if (code === 0 && result?.status === 'ready' && /^(?:[0-9]{1,10}:){2}[0-9]{1,10}$/.test(result.parent)) {
                    resolve({ status: 'ready', parent: result.parent });
                } else if (['refused', 'occupied', 'uncertain'].includes(result?.status)) {
                    resolve({ status: result.status });
                } else {
                    resolve({ status: 'uncertain' });
                }
            } catch {
                resolve({ status: 'uncertain' });
            }
        });
    });
    return {
        stopped,
        write: (bytes) => new Promise((resolve, reject) => child.stdin.write(bytes, (error) => error ? reject(error) : resolve())),
        end: () => {
            if (!child.stdin.writableEnded && !child.stdin.destroyed) child.stdin.end();
        },
    };
}

function streamingOutput(call, header, reviewedDigest) {
    const digest = createHash('sha256');
    const prelude = call.write(header);
    // The first write may fail while the peer is still preparing the response.
    void prelude.catch(() => {});

    return {
        async write(bytes) {
            await prelude;
            digest.update(bytes);
            await call.write(bytes);
        },
        async finish() {
            await prelude;
            const expected = digest.digest('hex');
            if (reviewedDigest && expected !== reviewedDigest) {
                call.end();
                await call.stopped;
                return { status: 'refused', error: 'The downloaded archive did not match its reviewed digest.' };
            }
            await call.write(expected + '\n');
            call.end();
            const result = await call.stopped;
            if (result.status !== 'saved') return result;
            return { status: result.digest === expected ? 'saved' : 'uncertain' };
        },
        async abort() {
            call.end();
            return call.stopped;
        },
    };
}

function linuxOutput(path, parent, length, digest) {
    const call = privateOutput('/var/lib/hcm-package/hcm-package-guard',
        ['--', '/usr/bin/python3', '-I', '-c', LINUX_ENTRY, LINUX_PARENT]);
    return streamingOutput(call, JSON.stringify({ path, parent, length: String(length), digest: digest || null }) + '\n', digest);
}

async function windowsOutputParent(launcher, path) {
    const call = privateOutput(launcher, ['--inspect-save-parent']);
    try {
        await call.write(Buffer.from(path, 'utf8').toString('base64') + '\n');
    } catch {
        return null;
    } finally {
        call.end();
    }
    const result = await call.stopped;
    return result.status === 'ready' ? result.parent : null;
}

function windowsOutput(launcher, path, parent, length, digest) {
    const call = privateOutput(launcher, ['--publish-store-file']);
    return streamingOutput(call, [Buffer.from(path, 'utf8').toString('base64'), parent, length].join('\t') + '\n', digest);
}

function windowsReadBackupKey(launcher, path) {
    return new Promise((resolve) => {
        const child = spawn(launcher, ['--read-backup-key'], { stdio: ['pipe', 'pipe', 'ignore'], windowsHide: true });
        const buffer = Buffer.alloc(1024);
        let length = 0;
        let valid = true;
        const deadline = setTimeout(() => child.kill(), 10000);
        child.on('error', () => { valid = false; });
        child.stdin.on('error', () => { valid = false; });
        child.stdout.on('error', () => { valid = false; });
        child.stdout.on('data', (bytes) => {
            if (valid && length + bytes.length <= buffer.length) {
                bytes.copy(buffer, length);
                length += bytes.length;
            } else {
                valid = false;
            }
            bytes.fill(0);
        });
        child.once('close', (status) => {
            clearTimeout(deadline);
            if (valid && status === 0 && length > 0) {
                resolve(buffer.subarray(0, length));
            } else {
                buffer.fill(0);
                resolve(null);
            }
        });
        child.stdin.end(Buffer.from(path, 'utf8').toString('base64') + '\n');
    });
}

module.exports = { linuxOutput, windowsOutput, windowsOutputParent, windowsReadBackupKey };
