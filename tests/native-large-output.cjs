'use strict';

const assert = require('node:assert/strict');
const { createHash } = require('node:crypto');
const { createReadStream } = require('node:fs');
const { stat } = require('node:fs/promises');
const path = require('node:path');
const { linuxOutput, windowsOutput, windowsOutputParent } = require('../desktop/native-output.cjs');

const blockSize = 1024 ** 2;
const blocks = 257;
const length = blocks * blockSize;

function* fixtureBlocks() {
    for (let index = 0; index < blocks; index++) {
        const block = Buffer.alloc(blockSize, index % 251);
        block.writeUInt32LE(index);
        yield block;
    }
}

async function check(directory, launcher) {
    const filename = path.join(directory, 'native-large-transfer.bin');
    const reviewed = createHash('sha256');
    for (const block of fixtureBlocks()) reviewed.update(block);
    const expected = reviewed.digest('hex');
    let output;
    if (process.platform === 'win32') {
        const parent = await windowsOutputParent(launcher, filename);
        assert.ok(parent, 'The installed Windows launcher did not accept the private NTFS fixture.');
        output = windowsOutput(launcher, filename, parent, length, expected);
    } else {
        assert.equal(process.platform, 'linux');
        const parent = await stat(directory, { bigint: true });
        output = linuxOutput(filename, [String(parent.dev), String(parent.ino)], length, expected);
    }
    try {
        for (const block of fixtureBlocks()) await output.write(block);
        assert.deepEqual(await output.finish(), { status: 'saved' });
        assert.equal((await stat(filename)).size, length);
        const saved = createHash('sha256');
        for await (const bytes of createReadStream(filename)) saved.update(bytes);
        assert.equal(saved.digest('hex'), expected, 'The installed native writer changed the reviewed bytes.');
    } finally {
        await output.abort();
    }
}

const started = Date.now();
const limit = 120000;
const timer = setTimeout(() => {
    console.error(`Native large-file publication timed out after ${Date.now() - started}ms (limit ${limit}ms).`);
    process.exit(1);
}, limit);
check(process.argv[2], process.argv[3]).then(() => {
    console.log('PASS: native output saved and verified all 257 MiB');
}).catch(error => {
    console.error(error.message);
    process.exitCode = 1;
}).finally(() => clearTimeout(timer));
