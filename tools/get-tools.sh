#!/bin/sh
# SPDX-License-Identifier: MIT
# Builds the two programs tools/build.py runs, oscairn-sign and samplepack, from the commits release.json pins,
# into build/cache/bin. Needs git, python3 and cargo.
set -eu
cd "$(dirname "$0")/.."
mkdir -p build/cache/bin
bin=$PWD/build/cache/bin
get() { # <repository> <its cargo workspace> <cargo package> <program>
    commit=$(python3 -c 'import json, sys; print(json.load(open("release.json"))["tools"][sys.argv[1]])' "$1")
    [ -x "$bin/$4" ] && [ "$(cat "$bin/$4.commit" 2>/dev/null)" = "$commit" ] && return
    src=build/cache/src/$1
    rm -rf "$src"
    git init -q "$src"
    git -C "$src" fetch -q --depth 1 "https://github.com/oscairn/$1.git" "$commit"
    git -C "$src" checkout -q FETCH_HEAD
    (cd "$src/$2" && cargo build --release --locked -p "$3" --bin "$4" --target-dir target)
    cp "$src/$2/target/release/$4" "$bin/$4"
    echo "$commit" > "$bin/$4.commit"
    rm -rf "$src"
}
get oscairn core oscairn-package oscairn-sign
get samplepack . samplepack-cli samplepack
