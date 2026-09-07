// Dump the engine's own alpha templates as raw float32 for the Python locator.
import { writeFile } from 'node:fs/promises';
import { getEmbeddedAlphaMap } from './node_modules/@pilio/gemini-watermark-remover/src/core/embeddedAlphaMaps.js';

const outDir = process.argv[2] ?? '.';
for (const key of [48, 96, '36-v2', '96-20260520']) {
    try {
        const map = getEmbeddedAlphaMap(key);
        const name = `${outDir}/alpha_${String(key)}.f32`;
        await writeFile(name, Buffer.from(map.buffer, map.byteOffset, map.byteLength));
        let min = Infinity, max = -Infinity;
        for (const v of map) { if (v < min) min = v; if (v > max) max = v; }
        console.log(name, 'n=' + map.length, 'min=' + min.toFixed(4), 'max=' + max.toFixed(4));
    } catch (error) {
        console.log(key, 'ERROR', error.message);
    }
}
