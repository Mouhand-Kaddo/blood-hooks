#!/usr/bin/env bash
set -euo pipefail

musl_package=musl-1.2.6-2-x86_64.pkg.tar.zst
musl_url="https://archive.archlinux.org/packages/m/musl/$musl_package"
musl_sha256=476173e159e6eafb918bbeb804e322b51d2ad8cdd64ffb577e180d8ebfb3942c

usage() {
    echo "usage: tools/build.sh [0|1|2|3|s|z]"
}

fail() {
    echo "build.sh: $*" >&2
    exit 1
}

fetch_musl() {
    local toolchain=$1
    local marker="$toolchain/musl/$musl_sha256"
    [[ -f $marker ]] && return

    mkdir -p "$toolchain"
    local staging
    staging=$(mktemp -d "$toolchain/staging.XXXXXX")
    curl -fsSL --retry 3 -o "$staging/$musl_package" "$musl_url" || fail "could not download $musl_url"
    echo "$musl_sha256  $staging/$musl_package" | sha256sum --check --quiet || fail "$musl_package has the wrong SHA-256"

    mkdir "$staging/musl"
    zstd -dcq "$staging/$musl_package" | tar -x -C "$staging/musl" usr/lib/musl/lib
    touch "$staging/musl/$musl_sha256"
    rm -rf "$toolchain/musl"
    mv "$staging/musl" "$toolchain/musl"
    rm -rf "$staging"
}

level=${1:-z}
case "$level" in
    -h | --help)
        usage
        exit 0
        ;;
    0 | 1 | 2 | 3 | s | z) ;;
    *)
        usage >&2
        exit 2
        ;;
esac

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$root"

blood=$(command -v blood || echo "$HOME/.blood/bin/blood")
[[ -x $blood ]] || fail "blood is not installed"

if [[ $(uname -s) == Linux && $(uname -m) == x86_64 ]]; then
    fetch_musl "$root/.toolchain"
    export BLOOD_CC="$root/tools/cc-musl"
fi

commit=$(git rev-parse --short=12 HEAD 2>/dev/null || echo unknown)
[[ -z $(git status --porcelain --untracked-files=no 2>/dev/null) ]] || commit+=-dirty

sources="$root/.toolchain/sources"
rm -rf "$sources"
mkdir -p "$sources"
find . -name .toolchain -prune -o -name '*.blood' ! -name '*_tests.blood' -exec cp --parents -t "$sources" {} +
sed -i "s/^\\(priv const COMMIT: str = \\)\"unknown\"/\\1\"$commit\"/" "$sources/main.blood"
(cd "$sources" && "$blood" build --release --opt "$level" --strip-blame -o "$root/blood-hooks")
echo "blood-hooks: $(wc -c <blood-hooks) bytes, -O$level"
