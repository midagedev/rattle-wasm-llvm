// Copyright 2026 midagedev
// SPDX-License-Identifier: Apache-2.0
//
// node run.mjs [--file NAME=PATH]... [--dir FOLDER]... PROGRAM.wasm [ARGUMENT]...: runs a program that build.sh made.
//
// The system calls are answered by rattle-wasm's host (https://github.com/mikamika06/rattle-wasm, Apache-2.0),
// whose folder is RATTLE_WASM_HOST: the module imports them under the same names.
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';

const folder = pathToFileURL(`${process.env.RATTLE_WASM_HOST}/`);
const { createHost, run } = await import(new URL('host.mjs', folder));
const { makeIo } = await import(new URL('node-io.mjs', folder));

const words = process.argv.slice(2);
const files = {};
const folders = [];
while (words[0]?.startsWith('--')) {
  const option = words.shift();
  if (option === '--dir') folders.push(words.shift());
  else if (option === '--file') {
    const [name, from] = words.shift().split('=');
    files[name] = readFileSync(from);
  } else throw new Error(`unknown option ${option}`);
}
const terminal = { input: Boolean(process.stdin.isTTY), size: null };
const host = createHost(makeIo(terminal), { args: words, env: process.env, stdin: 'block', files, folders });
const module = new WebAssembly.Module(readFileSync(words[0]));
const instance = new WebAssembly.Instance(module, host.imports(module));
const exports = { ...instance.exports, rattle_inputs: { value: instance.exports.rattle_inputs_at() } };
const outcome = run({ exports }, host);
if (outcome.reason !== 'returned' && outcome.reason !== 'exit') process.stderr.write(`rattle: ${outcome.reason}\n`);
process.exitCode = outcome.status;
