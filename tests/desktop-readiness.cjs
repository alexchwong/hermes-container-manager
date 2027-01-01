'use strict';

const assert = require('node:assert/strict');
const { PassThrough } = require('node:stream');
const test = require('node:test');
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
