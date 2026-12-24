#!/bin/bash
# Copyright 2026 midagedev
# SPDX-License-Identifier: Apache-2.0
#
# dist/rattle.sh OUT.tar.gz: the archive of Rattle for x86-64 Linux that the releases here have.
#
# The compiler is not built here, as that takes 32 GB of memory. It is downloaded, and has to be the file that
# upstream's bootstrap gives, byte for byte: https://github.com/anthropics/rattle/issues/13 has the hashes that several
# people got, each from a bootstrap of their own. So it doesn't matter who serves it, and another MIRROR can take over.
# That compiler then compiles its standard library here, from upstream's source, by the steps of bazel/rules.bzl.
#
# It needs x86-64 Linux with AVX2, git, curl, zstd and GNU tar.
set -euo pipefail
commit=3237c1496bb7566637d2bacf51c67d8c984d4e56
compiler=f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0
mirror=${MIRROR:-https://github.com/Abreto/rattle-prebuilt/releases/download/build-3237c1496/rattle-3237c1496-x86_64-linux.tar.zst}
archive=fcec0b030477421eee3fcfed62a8ffec79705e6d007699c8fb0bc8937a4d7d55
[ $# = 1 ] || { sed -n '5,12p' "$0" | sed 's/^# \{0,1\}//' >&2; exit 2; }
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$(dirname "$1")"
out=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

mkdir "$work/given"
curl -fsSL --retry 3 "$mirror" -o "$work/given.tar.zst"
echo "$archive  $work/given.tar.zst" | sha256sum -c --quiet
tar --zstd -xf "$work/given.tar.zst" -C "$work/given"
echo "$compiler  $work/given/rattle" | sha256sum -c --quiet

git init -q "$work/upstream"
git -C "$work/upstream" fetch -q --depth 1 https://github.com/anthropics/rattle "$commit"
git -C "$work/upstream" checkout -q FETCH_HEAD

home=$work/rattle
mkdir -p "$home/bin" "$home/lib"
install -m 755 "$work/given/rattle" "$home/bin/rattle"
cp -r "$work/given/notices" "$home/notices"
cp "$work/upstream/rattle/LICENSE" "$work/upstream/rattle/NOTICE" "$home/"
cp "$here/README.md" "$home/README.md"

crates=(core os access heap global alloc std)
# The crates that a crate uses, as in upstream's library/*/BUILD.bazel, and all below it, each after those that it uses.
uses() {
  case $1 in
    core) ;;
    os | global) echo core ;;
    access) echo core os ;;
    heap) echo core access os ;;
    alloc) echo core global ;;
    std) echo core access alloc global heap os ;;
  esac
}
below() {
  case $1 in
    core) ;;
    heap) echo core os access ;;
    std) echo core os access global alloc heap ;;
    *) uses "$1" ;;
  esac
}
cd "$work/upstream/rattle"
for it in "${crates[@]}"; do
  to=$home/lib/$it
  one=(--library-crates "$it" --crate-name "$it" --threads "$(nproc)")
  root=library/$it/src/lib.rt
  given=() bodies=()
  for other in $(uses "$it"); do given+=(--interface "$home/lib/$other.rti"); done
  for other in $(uses "$it"); do given+=(--codegen-interface "$home/lib/$other.rtc"); done
  for other in $(below "$it"); do bodies+=("$home/lib/$other.rtb"); done
  "$home/bin/rattle" interface "${one[@]}" --output "$to.rti" --codegen-output "$to.rtc" ${given[@]+"${given[@]}"} "$root"
  "$home/bin/rattle" bodies "${one[@]}" --output "$to.rtb" --export-output "$to.rtg" ${given[@]+"${given[@]}"} "$root"
  "$home/bin/rattle" object "${one[@]}" --output "$to.rto" "$to.rtb" ${bodies[@]+"${bodies[@]}"} -O3
  # `rattle build` looks for the code under this name.
  ln -s "$it.rto" "$to.rts"
done

tar --sort=name --owner=0 --group=0 --numeric-owner --mode=go-w --mtime="$(git -C "$work/upstream" log -1 --format=%cI)" \
  -C "$work" -cf - rattle | gzip -n -9 > "$out"
(cd "$home/lib" && sha256sum -- *.rt[a-r])
sha256sum "$out"
