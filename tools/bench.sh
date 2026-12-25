#!/usr/bin/env bash
set -euo pipefail

usage() {
    echo "usage: tools/bench.sh [--blood PATH] [--rust PATH] [--rounds N]"
}

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
blood="$root/blood-hooks"
rust="$root/../agent-hook/target/release/agent-hook"
rounds=3000

while (($#)); do
    case "$1" in
        -h | --help)
            usage
            exit 0
            ;;
        --blood | --rust | --rounds)
            (($# >= 2)) || { usage >&2; exit 2; }
            declare "${1#--}=$2"
            shift 2
            ;;
        *)
            usage >&2
            exit 2
            ;;
    esac
done

[[ $rounds =~ ^[1-9][0-9]*$ ]] || { usage >&2; exit 2; }
blood=$(realpath -e "$blood")
rust=$(realpath -e "$rust")
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

compiler=${CC:-cc}
"$compiler" -O2 -Wall -Wextra -o "$work/lat" "$root/tools/lat.c"
echo 'int main(void) { return 0; }' >"$work/nothing.c"
if [[ -d $root/.toolchain/musl ]]; then
    "$root/tools/cc-musl" -O2 "$work/nothing.c" -o "$work/nothing"
else
    "$compiler" -O2 -static "$work/nothing.c" -o "$work/nothing"
fi

export XDG_CONFIG_HOME="$work/config" XDG_CACHE_HOME="$work/cache" XDG_DATA_HOME="$work/data"
for name in agent-hook blood-hooks; do
    mkdir -p "$XDG_CONFIG_HOME/$name"
    printf '{"audit_log": "%s/%s.jsonl"}\n' "$work" "$name" >"$XDG_CONFIG_HOME/$name/rules.json"
done

payload() {
    printf '{"hook_event_name":"PreToolUse","tool_name":"Bash","session_id":"bench","cwd":"%s","tool_input":{"command":"%s"}}' "$work" "$(cat)"
}
payload >"$work/short.json" <<'COMMAND'
git status --short && pytest tests/unit/test_parser.py -q
COMMAND
payload >"$work/long.json" <<'COMMAND'
cd src && for f in *.py; do grep -n \"def \" \"$f\" | head -5; done; git diff --stat HEAD~1 -- . | tail -3 && echo \"$(date +%s) done\" > /tmp/bench.log
COMMAND

for case in short long; do
    echo "$case command, $rounds interleaved rounds"
    timeout 25 "$work/lat" "$rounds" "$work/$case.json" \
        -- "empty program" "$work/nothing" \
        -- blood-hooks "$blood" --agent claude pre-tool \
        -- agent-hook "$rust" --agent claude pre-tool
    echo
done

printf '%-16s %9s\n' size bytes
printf '%-16s %9d\n' "empty program" "$(wc -c <"$work/nothing")" blood-hooks "$(wc -c <"$blood")" agent-hook "$(wc -c <"$rust")"
