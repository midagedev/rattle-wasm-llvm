// Copyright 2026 midagedev
// SPDX-License-Identifier: Apache-2.0
//
// Loads a library that build.sh made with --library, in a browser or in Node.
//
//   const { exports, memory } = await load(bytesOrModuleOrResponse, options);
//
// `exports` has each `#[unsafe(no_mangle)] pub extern "C" fn`. An address, a size and any integer of up to 32 bits
// is a number, a bool is 0 or 1, and a u64 or i64 is a BigInt. As WebAssembly has no unsigned integers, a u32 or
// u64 comes out signed: `it >>> 0` and `BigInt.asUintN(64, it)` give what it was.
// `memory.buffer` is a new one after any call that grew the memory, so make a view after the last call before its
// use. `new Uint8Array(memory.buffer, exports.f())` is wrong: it reads `buffer` first.
//
// options:
//   env      the functions that the library declares in `unsafe extern "C"`
//   write    (descriptor, bytes) => {}: what print! and eprint! write; by default nothing is done with it

export class RattleError extends Error {
  // `kind` is 'panic' for a panic and any other abort of Rattle's, 'trap', or 'stack overflow' for the engine's stack.
  constructor(kind, message, cause) {
    super(message, cause ? { cause } : undefined);
    this.name = 'RattleError';
    this.kind = kind;
  }
}

const ENOSYS = 38n;

export async function load(source, { env = {}, write = () => {} } = {}) {
  source = await source;
  let module = source;
  if (!(source instanceof WebAssembly.Module)) {
    module = typeof Response !== 'undefined' && source instanceof Response
      ? await WebAssembly.compileStreaming(source) : await WebAssembly.compile(source);
  }
  let memory;
  let dead = null;
  const bytes = (at, size) => new Uint8Array(memory.buffer, Number(at), Number(size));

  const rattle = {
    // The only import of a library that makes no system calls.
    panic(at, size) { throw new RattleError('panic', new TextDecoder().decode(bytes(at >>> 0, size))); },
    remainder: (a, b) => a % b,
    fused() { throw new RattleError('trap', 'mul_add is not provided'); },
    fused_single() { throw new RattleError('trap', 'mul_add is not provided'); },
  };
  const calls = {
    write(fd, at, size) { write(Number(fd), bytes(at, size).slice()); return size; },
    getrandom(at, size) {
      for (let done = 0; done < Number(size); done += 65536) {
        crypto.getRandomValues(bytes(at + BigInt(done), Math.min(65536, Number(size) - done)));
      }
      return size;
    },
    clock_gettime(clock, at) {
      const now = Number(clock) === 0 ? Date.now() : performance.now();
      const view = new DataView(memory.buffer);
      view.setBigInt64(Number(at), BigInt(Math.floor(now / 1000)), true);
      view.setBigInt64(Number(at) + 8, BigInt(Math.floor((now % 1000) * 1e6)), true);
      return 0n;
    },
  };
  // Any other system call answers that there is none, as an old kernel would, and says so once.
  const sys = {};
  for (const it of WebAssembly.Module.imports(module)) {
    if (it.module !== 'sys') continue;
    sys[it.name] = calls[it.name] ?? (() => {
      if (sys[it.name].warned !== true) console.warn(`rattle: no system call ${it.name} here`);
      sys[it.name].warned = true;
      return -ENOSYS;
    });
  }

  const instance = await WebAssembly.instantiate(module, { rattle, sys, env });
  memory = instance.exports.memory;
  const exports = {};
  for (const [name, call] of Object.entries(instance.exports)) {
    if (typeof call !== 'function') continue;
    exports[name] = (...args) => {
      // A call that ended halfway leaves the library's state and its stack as they were then.
      if (dead) throw new RattleError(dead.kind, `the module stopped earlier: ${dead.message}`, dead);
      try {
        return call(...args);
      } catch (error) {
        if (error instanceof WebAssembly.RuntimeError) dead = new RattleError('trap', error.message, error);
        else if (error instanceof RangeError) dead = new RattleError('stack overflow', error.message, error);
        else dead = error;
        throw dead;
      }
    };
  }
  return { exports, memory, module };
}
