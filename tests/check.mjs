// Copyright 2026 midagedev
// SPDX-License-Identifier: Apache-2.0
//
// node check.mjs OUT: builds what mir.sh wrote to OUT, runs each program and compares its output and how it
// ended with the interpreter's. Then it calls the library's functions. Needs what build.sh and run.mjs need, and LIB,
// the folder that library.sh wrote.
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { existsSync, readdirSync, readFileSync, rmSync } from 'node:fs';
import { availableParallelism } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { load, RattleError } from '../module.mjs';

const out = process.argv[2];
const tool = (name) => fileURLToPath(new URL(`../${name}`, import.meta.url));
const lib = process.env.LIB;
const crates = ['core', 'os', 'access', 'heap', 'global', 'alloc', 'std'].map((name) => join(lib, `${name}.rtm`));
let failures = 0;

async function test(name, body) {
  try {
    await body();
    console.log(`ok    ${name}`);
  } catch (error) {
    failures += 1;
    console.log(`FAIL  ${name}: ${error.stack}`);
  }
}

function build(name, ...options) {
  const wasm = join(out, `${name}.wasm`);
  rmSync(wasm, { force: true });
  const made = spawn(tool('build.sh'), [wasm, ...options, ...crates, join(out, `${name}.rtm`)], { stdio: ['ignore', 'ignore', 'pipe'] });
  let errors = '';
  made.stderr.setEncoding('utf8').on('data', (text) => { errors += text; });
  return new Promise((resolve, reject) => {
    made.on('error', reject).on('close', (status) => resolve({ wasm, status, errors }));
  });
}

// Everything is built first, a few at a time.
const programs = readdirSync(out).filter((it) => it.endsWith('.outcome')).map((it) => it.slice(0, -'.outcome'.length)).sort();
const waiting = [...programs.map((name) => [name]), ['library', '--library'], ['library_refused', '--library']];
const built = {};
await Promise.all(Array.from({ length: availableParallelism() }, async () => {
  for (let it = waiting.shift(); it; it = waiting.shift()) built[it[0]] = await build(...it);
}));

for (const name of programs) {
  await test(name, () => {
    const { wasm, status, errors } = built[name];
    assert.equal(status, 0, errors);
    const ran = spawnSync(process.execPath, [tool('run.mjs'), wasm], { maxBuffer: 1 << 28 });
    const text = (kind) => readFileSync(join(out, `${name}.${kind}`));
    assert.ok(ran.stdout.equals(text('stdout')), 'another output than the interpreter\'s');
    const outcome = text('outcome').toString().trim();
    if (outcome.startsWith('returned')) assert.equal(`returned ${ran.status}`, outcome);
    else {
      assert.equal(ran.status, 132, `${ran.status} for ${outcome}`);
      // The interpreter of some versions of Rattle adds a line of its own.
      const message = text('stderr').toString().replace(/^error: the program was stopped, since it aborted: .*\n?$/m, '');
      assert.notEqual(message, '');
      assert.ok(ran.stderr.toString().startsWith(message), `${ran.stderr} instead of ${message}`);
    }
  });
}

const asked = [];
const env = { ask(...all) { asked.push(all); return -7; } };
const { wasm, status, errors } = built.library;
assert.equal(status, 0, errors);
const fresh = () => load(readFileSync(wasm), { env });

await test('library: state between the calls, and memory that grows', async () => {
  const { exports: it, memory } = await fresh();
  const [one, two] = [it.counter_new(), it.counter_new()];
  const words = Uint32Array.from({ length: 300000 }, (_, i) => i % 50000);
  for (let round = 0; round < 3; round++) {
    const at = it.counter_input(one, words.length);
    new Uint32Array(memory.buffer, at, words.length).set(words);
    assert.equal(it.counter_add(one), 50000);
  }
  assert.equal(it.counter_of(one, 49999), 18n);
  assert.equal(it.counter_of(one, 50000), 0n);
  assert.equal(it.counter_add(two), 0);
  it.counter_free(one);
  it.counter_free(two);
  const size = memory.buffer.byteLength;
  for (let round = 0; round < 50; round++) {
    const again = it.counter_new();
    new Uint32Array(memory.buffer, it.counter_input(again, words.length), words.length).set(words);
    it.counter_add(again);
    it.counter_free(again);
  }
  assert.ok(memory.buffer.byteLength <= size, 'freed memory is used again');
});

await test('library: arguments and results of each width', async () => {
  const { exports: it } = await fresh();
  assert.equal(it.widths(255, -128, 65535, -32768, -5n, -2.9, true), 255n - 128000n + 65535n - 32768000n - 5n - 2n + 1n);
  assert.equal(it.widths(256 + 1, 255, 65536 + 2, 65535, 0n, 0, false), 1n - 1000n + 2n - 1000n);
  assert.equal(it.negative(0), -1);
  assert.equal(it.negative(-32768), 32767);
  assert.equal(BigInt.asUintN(64, it.largest()), (1n << 64n) - 1n);
  assert.deepEqual([it.not(0), it.not(1), it.not(true), it.not(2)], [1, 0, 0, 0]);
  assert.deepEqual([it.shifted(31) >>> 0, it.no_place()], [2 ** 31, -1]);
  assert.equal(it.asks(4294967295), -7);
  assert.deepEqual(asked.at(-1), [-1, 1n << 40n, -2, 1, 0.5]);
});

await test('library: a panic is an error with its message, and ends the module', async () => {
  const { exports: it } = await fresh();
  assert.equal(it.pick(2), 3);
  const wrong = (error) => error instanceof RattleError && error.kind === 'panic' && /index/.test(error.message);
  assert.throws(() => it.pick(3), wrong);
  assert.throws(() => it.pick(2), /stopped earlier/);
  assert.equal((await fresh()).exports.pick(0), 1);
});

await test('library: a size that does not fit into 32 bits is an error', async () => {
  const { exports: it } = await fresh();
  assert.throws(() => it.shifted(32), (error) => error.kind === 'trap');
});

await test('library: a stack that is full is an error too', async () => {
  const { exports: it } = await fresh();
  assert.equal(it.deep(100n), 5050n);
  assert.throws(() => it.deep(100000000n), RattleError);
});

await test('library: nothing but the engine\'s memory, and no imports that were not asked for', async () => {
  const names = WebAssembly.Module.imports(new WebAssembly.Module(readFileSync(wasm))).map((it) => `${it.module}.${it.name}`);
  assert.deepEqual(names.sort(), ['env.ask', 'rattle.panic']);
});

await test('library: a signature without a meaning is refused', () => {
  const made = built.library_refused;
  assert.notEqual(made.status, 0);
  assert.match(made.errors, /pair/);
  assert.ok(!existsSync(made.wasm));
});

process.exitCode = failures ? 1 : 0;
