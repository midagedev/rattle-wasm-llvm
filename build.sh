#!/bin/bash
# Copyright 2026 midagedev
# SPDX-License-Identifier: Apache-2.0
#
# build.sh OUT.wasm [--library] [--traps] CRATE.rtm...: a WebAssembly module from a program's MIR, through LLVM.
#
# The files are what `rattle mir` writes, for each crate of the library and of the program, the program's last.
#   --library  no main: the module exports each `#[unsafe(no_mangle)] pub extern "C" fn`
#   --traps    compile what mir2ll.py can't lower to a trap, instead of refusing the program
# Environment: LLVM (the folder of LLVM's programs, 20 or later; default: from PATH), WASM_OPT (Binaryen's
#   wasm-opt, 120 or later), BUILTINS (compiler-rt's libclang_rt.builtins for wasm64), STACK (bytes, default 1 MiB),
#   MAX_MEMORY (bytes, default 1 GiB), FEATURES, PANIC_MODULE (the module that a library
#   imports `panic` from; default: rattle), INLINE (LLVM's inline threshold), KEEP (a folder for each stage), NAMES
#   (1 keeps the functions' names, for a profile).
#
# Rattle's layouts have pointers of 64 bits, and std relies on it: Weak::new() is the address usize::MAX. So LLVM
# compiles for wasm64, where nothing about them has to change, and Binaryen's memory64-lowering then makes the
# memory an ordinary one, by dropping the high half of an address at each load and store. No engine needs memory64.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
out= library=0 strict=--strict mir=()
for it in "$@"; do
  case $it in
    --library) library=1 ;;
    --traps) strict= ;;
    -*) echo "build.sh: unknown option $it" >&2; exit 2 ;;
    *) if [ -z "$out" ]; then out=$it; else mir+=("$it"); fi ;;
  esac
done
[ ${#mir[@]} -gt 0 ] || { sed -n '5,14p' "$0" | sed 's/^# \{0,1\}//' >&2; exit 2; }
bin=${LLVM:+$LLVM/}
wasm_opt=${WASM_OPT:-wasm-opt}
builtins=${BUILTINS:-$("${bin}clang" -print-resource-dir)/lib/wasi/libclang_rt.builtins-wasm64.a}
[ -f "$builtins" ] || { echo "build.sh: no compiler-rt for wasm64 at $builtins" >&2; exit 2; }
# What rustc's wasm32-unknown-unknown enables too. Every engine since 2021 has them.
features=${FEATURES:-+bulk-memory,+bulk-memory-opt,+mutable-globals,+nontrapping-fptoint,+sign-ext}
work=${KEEP:-$(mktemp -d)}
mkdir -p "$work"
[ -n "${KEEP:-}" ] || trap 'rm -rf "$work"' EXIT

options=(--target wasm64-unknown-unknown "--features=$features" $strict)
c_options=()
if [ $library = 1 ]; then options+=(--library); c_options+=(-DLIBRARY "-DPANIC_MODULE=\"${PANIC_MODULE:-rattle}\""); fi
python3 -I "$here/lower/mir2ll.py" "${options[@]}" -o "$work/program.ll" --report "$work/report.json" "${mir[@]}"
c_features=()
for it in ${features//,/ }; do c_features+=(-Xclang -target-feature -Xclang "$it"); done
"${bin}clang" --target=wasm64-unknown-unknown "${c_features[@]}" ${c_options[@]+"${c_options[@]}"} -O2 -ffreestanding \
  -fno-strict-aliasing -Wall -Wextra -emit-llvm -c "$here/rt.c" -o "$work/rt.bc"
"${bin}llvm-link" "$work/program.ll" "$work/rt.bc" -o "$work/linked.bc"
# One module, where only the exports are visible, so LLVM sees every use of everything else. The names that LLVM
# itself may call stay until the link.
"${bin}opt" -passes='internalize,default<O3>' -inline-threshold="${INLINE:-600}" \
  -internalize-public-api-list=memcmp,bcmp,strlen,__stack_chk_guard,__stack_chk_fail,fmod,fmodf,fma,fmaf,round,roundf "$work/linked.bc" -o "$work/optimized.bc"
"${bin}llc" -O3 -filetype=obj "$work/optimized.bc" -o "$work/program.o"
names=--strip-debug
[ -z "${NAMES:-}" ] || names=
# The stack is below everything else, so an overflow leaves the memory and traps.
"${bin}wasm-ld" -mwasm64 --no-entry --gc-sections $names -O3 --stack-first -z "stack-size=${STACK:-1048576}" \
  --max-memory="${MAX_MEMORY:-1073741824}" "$work/program.o" "$builtins" -o "$work/wide.wasm"
enabled=(--enable-bulk-memory --enable-bulk-memory-opt --enable-mutable-globals --enable-nontrapping-float-to-int
  --enable-sign-ext)
case $features in *simd128*) enabled+=(--enable-simd) ;; esac
"$wasm_opt" "${enabled[@]}" ${NAMES:+-g} --strip-dwarf --enable-memory64 --memory64-lowering --table64-lowering "$work/wide.wasm" -o "$work/narrow.wasm"
"$wasm_opt" "${enabled[@]}" ${NAMES:+-g} ${WASM_OPT_LEVEL:--O3} "$work/narrow.wasm" -o "$out"
