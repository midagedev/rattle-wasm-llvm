#!/bin/bash
# Copyright 2026 midagedev
# SPDX-License-Identifier: Apache-2.0
#
# mir.sh OUT: the MIR of each test, and for a program what upstream's interpreter says about it. Needs `rattle`.
# LIB is the folder that library.sh wrote.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
out=$1
lib=${LIB:?the folder that library.sh wrote}
crates=(core os access heap global alloc std)
names=$(IFS=,; echo "${crates[*]}")
given=() mir=()
for it in "${crates[@]}"; do
  given+=(--interface "$lib/$it.rti" --codegen-interface "$lib/$it.rtc")
  mir+=("$lib/$it.rtm")
done
mkdir -p "$out"
one() {
  local file=$1 name options
  name=$(basename "$file" .rs)
  options=(--library-crates "$names" --crate-name "$name")
  rattle interface "${options[@]}" --output "$out/$name.rti" --codegen-output "$out/$name.rtc" "${given[@]}" "$file"
  rattle mir "${options[@]}" --output "$out/$name.rtm" "${given[@]}" "$file"
  case $name in library*) return ;; esac
  rattle interpret "${options[@]}" --output "$out/$name.outcome" "${mir[@]}" "$out/$name.rtm" > "$out/$name.stdout" 2> "$out/$name.stderr"
}
jobs=()
for file in "$here"/programs/*.rs "$here"/library*.rs; do
  one "$file" &
  jobs+=($!)
done
for job in "${jobs[@]}"; do wait "$job"; done
