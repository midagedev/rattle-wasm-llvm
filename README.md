# rattle-wasm-llvm

[![ci](https://github.com/midagedev/rattle-wasm-llvm/actions/workflows/ci.yml/badge.svg)](https://github.com/midagedev/rattle-wasm-llvm/actions/workflows/ci.yml)
[![Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-2b7a78)](LICENSE)

[**Put stones into the water**](https://midagedev.github.io/rattle-wasm-llvm/) · [Just Rattle](#just-rattle-without-webassembly) · [Use](#use) · [How well it works](#how-well-it-works) · [Others](#others)

[![Water flows around stones and swirls behind them, in teal and amber](https://raw.githubusercontent.com/midagedev/rattle-wasm-llvm/media/stream.webp)](https://midagedev.github.io/rattle-wasm-llvm/)

WebAssembly from [Rattle](https://github.com/anthropics/rattle), through LLVM. Rattle has no WebAssembly target; this takes the MIR
that `rattle mir` writes, lowers it to LLVM IR, and lets LLVM and Binaryen do the rest. The result is an ordinary 32-bit module
that browsers and Node load. The [water](examples/stream) above is such a module.

Unofficial, not affiliated with Anthropic, and not proved: nothing shows that the module does what the MIR says, except the tests
below. It works with Rattle at `3237c1496`; the MIR's format can change with any other commit.

It was written for [yeoul](https://github.com/midagedev/yeoul), the terminal engine that
[gadak](https://github.com/midagedev/gadak) ships.

```text
your crate ──rattle mir──▶ MIR ──lower/──▶ LLVM IR ──opt, llc, wasm-ld──▶ wasm64 ──wasm-opt──▶ out.wasm (32-bit)
```

## Just Rattle, without WebAssembly

This repository also has the compiler itself for x86-64 Linux with AVX2, so that nobody has to bootstrap it for hours. In GitHub Actions:

```yaml
- uses: midagedev/rattle-wasm-llvm@main # or a commit
- run: rattle-build main.rs && ./main
```

Elsewhere, unpack [the release](https://github.com/midagedev/rattle-wasm-llvm/releases/tag/rattle-3237c1496), set `RATTLE_HOME` to its folder, and use
[`bin/rattle-build`](bin/rattle-build). It takes `.rs` and `.rt`, and crates of your own as `NAME=ROOT` before the program.

The compiler is byte for byte the one that [several people bootstrapped](https://github.com/anthropics/rattle/issues/13). **No proof is checked** by
`rattle-build`; for proved builds with Bazel see [setup-rattle](https://github.com/CS21B043/setup-rattle), by someone else.

## Use

You need Rattle for Linux on x86-64 ([a release here](https://github.com/midagedev/rattle-wasm-llvm/releases/tag/rattle-3237c1496) has it, and
[`dist/`](dist) how it was made), LLVM 20 or later with its compiler-rt for wasm64 (Debian and Ubuntu:
`libclang-rt-22-dev-wasm64` from apt.llvm.org), Binaryen 120 or later, Python 3, bash and git. CI uses LLVM 22 and Binaryen 134, and
[its workflow](.github/workflows/ci.yml) shows a whole setup.

    ./library.sh lib                    # once: the standard library's MIR
    export LIB=$PWD/lib LLVM=/usr/lib/llvm-22/bin
    ./compile.sh words.wasm --library words=examples/words/words.rs
    node examples/words/words.mjs words.wasm "the cat and the dog"

A library is a crate without a `main` that names its allocator and exports functions:

    #[global_allocator]
    static HEAP: std::alloc::Heap = std::alloc::Heap;

    #[unsafe(no_mangle)]
    pub extern "C" fn twice(n: u32) -> u32 { n * 2 }

and JavaScript calls them:

    import { load } from './module.mjs';
    const { exports, memory } = await load(fetch('out.wasm'));
    exports.twice(21); // 42

[`module.mjs`](module.mjs) says how values cross. A panic is a `RattleError` with the message, and ends that instance: load another.
There are no threads, so the page needs no cross-origin isolation. Without `module.mjs`, the module imports
`rattle.panic(address, length)`, which must throw, and nothing else unless the crate asks for more.

A program with a `main` compiles too, without `--library`, but makes system calls, which something has to answer. `run.mjs` does it
in Node with the host of rattle-wasm, by mikamika06, whose repository is gone; [a copy](https://github.com/midagedev/rattle-wasm) is left.

`compile.sh` and `build.sh` list their options at the top. `INLINE=1500` gives a faster and larger module than the default 600.

## What it does not do

The build fails for these, unless `--traps` asks for a trap in their place:

- threads and coroutines
- most vector operations
- a recursion that nests its type without end (more than 512 levels)
- in an exported or imported signature: structs, slices and 128-bit integers

`mul_add` works in a program and throws in a library. A system call that `module.mjs` doesn't know answers ENOSYS.

## Pointers

Rattle's pointers have 64 bits, and its library relies on it. So LLVM compiles for wasm64, and Binaryen then makes the memory an
ordinary 32-bit one, by dropping the high half of an address at each load and store. No engine needs memory64.

## How well it works

- **Tests.** CI compiles each program in [`tests/programs`](tests/programs), runs it, and compares its output and how it ended with
  what Rattle's own interpreter says. Then it calls a library from JavaScript.
- **The water.** CI compiles [`examples/stream`](examples/stream), a simulation in `f32`, with Rattle and with `rustc`, and both have to
  draw the same pictures to the last bit.
- **A larger check.** yeoul compiles from the same source with `rustc`. Its CI runs both modules on 300 random inputs, the inputs of its
  benchmark and 3,000 random programs of calls, and compares the whole state. They have not differed.
- **Speed.** For that engine, in Node 24 on an Apple M4 Pro, Rattle's module takes 1.22 times as long as `rustc`'s (the geometric mean of
  nine inputs) and is about twice as large: 376 KB, or 120 KB with gzip. One crate, so take it as an example.

## Others

There are other unofficial backends, and one of them may suit you better:

- rattle-wasm by mikamika06, of which [a copy](https://github.com/midagedev/rattle-wasm) is left, runs whole programs in a page, with threads, coroutines and
  files, needs no LLVM, and is checked against many more of Rattle's own tests.
- [by77er/rattle-wasm](https://github.com/by77er/rattle-wasm) comes with a proof.
- [RattleNative/rattle-wasm](https://github.com/RattleNative/rattle-wasm) is made for Cloudflare Workers.

This one is for a library that JavaScript calls, with LLVM's optimizations.

## Contributing

[`CONTRIBUTING.md`](CONTRIBUTING.md). Contributions made with coding agents are welcome.

## Where it comes from

The lowering, `lower/`, began in [punnerud/rattle-macos](https://github.com/punnerud/rattle-macos), Morten Punnerud-Engelstad's port of
Rattle to macOS, where it makes native programs. [NOTICE](NOTICE) says who wrote what. Apache-2.0.
