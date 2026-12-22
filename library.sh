#!/bin/bash
# Copyright 2026 midagedev
# SPDX-License-Identifier: Apache-2.0
#
# library.sh OUT: the MIR of Rattle's standard library, which a release of Rattle doesn't have, and its interfaces.
#
# Needs `rattle`, built from the commit below, and git. It takes about half a minute, once for a version of Rattle.
# Environment: RATTLE_LIB (the folder of the compiler's .rti and .rtc files; default: lib next to the folder of
#   `rattle`), UPSTREAM (a checkout of anthropics/rattle at that commit; default: a clone in OUT).
set -euo pipefail
commit=3237c1496bb7566637d2bacf51c67d8c984d4e56
[ $# = 1 ] || { sed -n '5,9p' "$0" | sed 's/^# \{0,1\}//' >&2; exit 2; }
interfaces=${RATTLE_LIB:-$(dirname "$(command -v rattle)")/../lib}
interfaces=$(cd "$interfaces" && pwd)
mkdir -p "$1"
out=$(cd "$1" && pwd)
upstream=${UPSTREAM:-$out/upstream}
if [ ! -d "$upstream" ]; then
  git init -q "$upstream"
  git -C "$upstream" fetch -q --depth 1 https://github.com/anthropics/rattle "$commit"
  git -C "$upstream" checkout -q FETCH_HEAD
fi
crates=(core os access heap global alloc std)
names=$(IFS=,; echo "${crates[*]}")
given=()
# Relative paths, as they end up in the messages of panics.
cd "$upstream/rattle"
for it in "${crates[@]}"; do
  rattle mir --library-crates "$names" --crate-name "$it" --output "$out/$it.rtm" ${given[@]+"${given[@]}"} "library/$it/src/lib.rt"
  cp "$interfaces/$it.rti" "$interfaces/$it.rtc" "$out/"
  given+=(--interface "$out/$it.rti" --codegen-interface "$out/$it.rtc")
done
