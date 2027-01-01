'use strict';

const { spawn } = require('node:child_process');
const { createHash } = require('node:crypto');

const LINUX_PARENT = '/usr/lib/hermes-container-manager/backend';
const LINUX_ENTRY = 'import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module("hcm.native_output",run_name="__main__")';
const MAX_RESULT = 512;

function linuxOutput(path, parent, length) {
    const child = spawn('/var/lib/hcm-package/hcm-package-guard',
        ['--', '/usr/bin/python3', '-I', '-c', LINUX_ENTRY, LINUX_PARENT],
        { stdio: ['pipe', 'pipe', 'ignore'] });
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
    const digest = createHash('sha256');
    function write(bytes) {
        return new Promise((resolve, reject) => child.stdin.write(bytes, (error) => error ? reject(error) : resolve()));
    }
    const prelude = write(JSON.stringify({ path, parent, length: String(length), digest: null }) + '\n');
    // The first write may fail while the peer is still preparing the response.
    void prelude.catch(() => {});

    return {
        async write(bytes) {
            await prelude;
            digest.update(bytes);
            await write(bytes);
        },
        async finish() {
            await prelude;
            const expected = digest.digest('hex');
            await write(expected + '\n');
            child.stdin.end();
            const result = await stopped;
            if (result.status !== 'saved') return result;
            return { status: result.digest === expected ? 'saved' : 'uncertain' };
        },
        async abort() {
            if (!child.stdin.writableEnded && !child.stdin.destroyed) child.stdin.end();
            return stopped;
        },
    };
}

module.exports = { linuxOutput };
