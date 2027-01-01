'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { PassThrough } = require('node:stream');
const test = require('node:test');
const { startBackend } = require('../desktop/backend-process.cjs');
const { readSessionReadiness } = require('../desktop/session-readiness.cjs');

const frame = {
    schema: 1, pid: 123, port: 4321, distribution: null, version: '0.1.0-dev',
    certificateSha256: '0'.repeat(64), token: 'A'.repeat(43),
};

test('accepts a fragmented frame and invalidates on a second frame', async () => {
    const stream = new PassThrough();
    const failures = [];
    const ready = readSessionReadiness(stream, {
        distribution: null, pid: 123, invalidate: (error) => failures.push(error.message),
    });
    const encoded = JSON.stringify(frame);
    stream.write(encoded.slice(0, 10));
    stream.write(encoded.slice(10) + '\n');
    assert.equal((await ready).port, 4321);
    stream.end(encoded + '\n');
    assert.equal(failures.length, 1);
});

test('rejects a wrong child, wrong distro, oversized frame and trailing data', async () => {
    const malformed = [
        JSON.stringify({ ...frame, pid: 999 }) + '\n',
        JSON.stringify({ ...frame, distribution: 'Wrong-Ubuntu' }) + '\n',
        JSON.stringify({ ...frame, version: '0.2.0' }) + '\n',
        'A'.repeat(1025),
        JSON.stringify(frame) + '\n{}\n',
    ];
    for (const value of malformed) {
        const stream = new PassThrough();
        const ready = readSessionReadiness(stream, { distribution: null, pid: 123,
            version: frame.version, invalidate: assert.fail });
        stream.end(value);
        await assert.rejects(ready, /invalid startup message/);
    }
});

test('duplicate readiness closes input so the original backend can settle', { timeout: 5000 }, async (t) => {
    const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'hcm-duplicate-ready-'));
    t.after(() => fs.rm(directory, { recursive: true, force: true }));
    const trigger = path.join(directory, 'send-second-frame');
    const childScript = `
        const [value, trigger] = process.argv.slice(1);
        const frame = { ...JSON.parse(value), pid: process.pid };
        const text = JSON.stringify(frame) + '\\n';
        process.stdin.resume();
        process.stdin.on('end', () => process.exit(0));
        process.stdout.write(text);
        const timer = setInterval(() => {
            if (!require('node:fs').existsSync(trigger)) return;
            clearInterval(timer);
            process.stdout.write(text);
        }, 10);
        setTimeout(() => process.exit(1), 3000).unref();
    `;
    let reportLoss;
    const loss = new Promise((resolve) => { reportLoss = resolve; });
    const backend = await startBackend(process.execPath, ['-e', childScript, JSON.stringify(frame), trigger], {
        direct: true, distribution: null, version: frame.version, invalidate: reportLoss,
    });
    t.after(() => backend.closeInput());
    assert.equal(backend.current().port, frame.port);
    await fs.writeFile(trigger, '');
    assert.match((await loss).message, /invalid startup message/);
    assert.equal(backend.current(), undefined);
    const start = Date.now();
    while (!backend.isStopped() && Date.now() - start < 1500) {
        await new Promise((resolve) => setTimeout(resolve, 10));
    }
    assert.ok(backend.isStopped(), `Backend pipe shutdown exceeded 1500ms (elapsed ${Date.now() - start}ms)`);
    assert.equal(await backend.closeInput(), 0);
});
