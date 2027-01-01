'use strict';

const fs = require('node:fs/promises');
const { constants } = require('node:fs');
const path = require('node:path');
const { createHash, randomUUID } = require('node:crypto');
const { uploadRoute } = require('./store-routes.cjs');

const MAX_UPLOAD = 256 * 1024 * 1024;
const SELECTION_LIMIT = 64;
const SELECTION_MS = 10 * 60 * 1000;

function sameFile(before, after) {
    return before.dev === after.dev && before.ino === after.ino && before.mode === after.mode &&
        before.size === after.size && before.mtimeNs === after.mtimeNs && before.ctimeNs === after.ctimeNs;
}

async function openSelection(filename, expected, maximum = MAX_UPLOAD) {
    const resolved = await fs.realpath(filename);
    const canonical = process.platform === 'win32' ? resolved.toUpperCase() === filename.toUpperCase() : resolved === filename;
    if (!canonical) throw new Error('Choose a regular file without links in its path.');
    const before = await fs.lstat(filename, { bigint: true });
    if (!before.isFile() || before.size > maximum) throw new Error('Choose a regular file within the size limit.');
    const handle = await fs.open(filename, constants.O_RDONLY | (constants.O_NOFOLLOW || 0) | (constants.O_NONBLOCK || 0));
    try {
        const stat = await handle.stat({ bigint: true });
        if (!stat.isFile() || !sameFile(before, stat) || (expected && !sameFile(expected, stat))) {
            throw new Error('The selected file changed. Choose it again before uploading.');
        }
        return { handle, stat };
    } catch (error) {
        await handle.close();
        throw error;
    }
}

async function* readSelectedFile(handle, size) {
    if (size > 0) yield* handle.createReadStream({ start: 0, end: size - 1, autoClose: false });
}

class StoreSelections {
    constructor() {
        this.entries = new Map();
    }

    async select(paths, { session, store, destination }) {
        this.prune(session);
        if (!Array.isArray(paths) || paths.length === 0 || paths.length + this.entries.size > SELECTION_LIMIT) {
            throw new Error('Choose a smaller set of files.');
        }
        const files = [];
        const names = new Set();
        for (const filename of paths) {
            if (typeof filename !== 'string' || !path.isAbsolute(filename)) throw new Error('Choose a local file from the native picker.');
            const name = path.basename(filename);
            const target = destination ? destination + '/' + name : name;
            const key = process.platform === 'win32' ? name.toUpperCase() : name;
            if (!uploadRoute('upload', store, target) || names.has(key)) {
                throw new Error('Choose uniquely named files and a writable destination.');
            }
            names.add(key);
            const { handle, stat } = await openSelection(filename);
            try {
                const size = Number(stat.size);
                const digest = createHash('sha256');
                let length = 0;
                for await (const block of readSelectedFile(handle, size)) {
                    digest.update(block);
                    length += block.length;
                }
                if (length !== size || !sameFile(stat, await handle.stat({ bigint: true }))) {
                    throw new Error('The selected file changed. Choose it again before uploading.');
                }
                files.push({ id: randomUUID(), filename, name, size, stat, digest: digest.digest('hex'),
                    session, store, target, expires: Date.now() + SELECTION_MS, approval: null });
            } finally {
                await handle.close();
            }
        }
        for (const selection of files) this.entries.set(selection.id, selection);
        return files.map(({ id, name }) => ({ id, name }));
    }

    prune(session) {
        const now = Date.now();
        for (const [id, entry] of this.entries) {
            if (entry.session !== session || entry.expires <= now) this.entries.delete(id);
        }
    }

    hasPending(session) {
        this.prune(session);
        return this.entries.size > 0;
    }

    lookup(id, session, store, target) {
        this.prune(session);
        const entry = this.entries.get(id);
        if (!entry || entry.store !== store || entry.target !== target) {
            throw new Error('The file selection expired or changed. Choose the original file again.');
        }
        return entry;
    }

    async consume(id, session, store, target, approval) {
        const entry = this.lookup(id, session, store, target);
        if (!approval || entry.approval !== approval) throw new Error('Review the selected file and destination again.');
        this.entries.delete(id);
        const { handle } = await openSelection(entry.filename, entry.stat);
        return { handle, size: entry.size, digest: entry.digest };
    }

    discard(ids) {
        for (const id of ids) this.entries.delete(id);
    }
}

module.exports = { openSelection, readSelectedFile, sameFile, StoreSelections };
