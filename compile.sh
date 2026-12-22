#!/bin/bash
# Copyright 2026 midagedev
# SPDX-License-Identifier: Apache-2.0
#
# compile.sh OUT.wasm [--library] [--traps] NAME=ROOT...: a WebAssembly module from source, Rattle's part and LLVM's.
#
# Each NAME=ROOT is a crate and its root file, with those that it uses before it: `util=util/src/lib.rs app=src/main.rs`.
# Environment: LIB (the folder that library.sh wrote), and what build.sh reads. The two parts can also run on different
# machines: `rattle mir` writes the files that build.sh takes.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
out= options=() roots=()
for it in "$@"; do
  case $it in
    -*) options+=("$it") ;;
    *) if [ -z "$out" ]; then out=$it; else roots+=("$it"); fi ;;
  esac
done
[ ${#roots[@]} -gt 0 ] || { sed -n '5,9p' "$0" | sed 's/^# \{0,1\}//' >&2; exit 2; }
lib=${LIB:?compile.sh: LIB is the folder that library.sh wrote}
crates=(core os access heap global alloc std)
names=$(IFS=,; echo "${crates[*]}")
given=() mir=()
for it in "${crates[@]}"; do
  given+=(--interface "$lib/$it.rti" --codegen-interface "$lib/$it.rtc")
  mir+=("$lib/$it.rtm")
done
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
for it in "${roots[@]}"; do
  name=${it%%=*} root=${it#*=}
  [ "$name" != "$it" ] || { echo "compile.sh: NAME=ROOT, not $it" >&2; exit 2; }
  one=(--library-crates "$names" --crate-name "$name")
  rattle interface "${one[@]}" --output "$work/$name.rti" --codegen-output "$work/$name.rtc" "${given[@]}" "$root"
  rattle mir "${one[@]}" --output "$work/$name.rtm" "${given[@]}" "$root"
  given+=(--interface "$work/$name.rti" --codegen-interface "$work/$name.rtc")
  mir+=("$work/$name.rtm")
done
"$here/build.sh" "$out" ${options[@]+"${options[@]}"} "${mir[@]}"
