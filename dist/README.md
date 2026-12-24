# Rattle for x86-64 Linux, an unofficial package

Anthropic did not make, check or endorse this. It is Rattle at commit 3237c1496bb7566637d2bacf51c67d8c984d4e56 of
https://github.com/anthropics/rattle, with no change.

- `bin/rattle` is the compiler, the file that upstream's `bootstrap.sh` gives, byte for byte. Its SHA-256 is
  f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0, which several people reported from bootstraps of their own
  in https://github.com/anthropics/rattle/issues/13. It needs a processor with AVX2.
- `lib/` has the standard library, compiled by that compiler from that commit. Its proofs were not checked for this.
- `LICENSE` and `NOTICE` are upstream's, and `notices/` has those of everything that is linked into the compiler.

Upstream calls Rattle a research preview, and says not to use it for deployment or on code that may be hostile.

`dist/rattle.sh` of https://github.com/midagedev/rattle-wasm-llvm made this archive.
