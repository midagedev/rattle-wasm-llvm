// node compare.mjs RATTLE.wasm RUSTC.wasm: the same stream in both, which has to look the same to the last bit, and the time.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { Stream, stones } from './stream.mjs';

const all = await Promise.all(process.argv.slice(2, 4).map((file) => Stream.open(readFileSync(file), 400, 180)));
const times = all.map(() => 0);
for (const it of all) stones(it);
for (let round = 0; round < 60; round++) {
  if (round === 20) for (const it of all) it.put(300, 90, 12);
  if (round === 40) for (const it of all) it.put(300, 90, 7, false);
  const pictures = all.map((it, at) => {
    const start = performance.now();
    it.steps(20);
    if (round >= 10) times[at] += performance.now() - start;
    return Buffer.from(it.draw());
  });
  assert.ok(pictures[0].equals(pictures[1]), `round ${round}: the pictures differ`);
}
const [rattle, rustc] = times.map((it) => it / 1000);
console.log(`the same picture 60 times; a step takes ${rattle.toFixed(2)} ms with Rattle, ${rustc.toFixed(2)} with rustc: ${(rattle / rustc).toFixed(2)} times`);
