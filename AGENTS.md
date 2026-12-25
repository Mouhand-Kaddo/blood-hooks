# blood-hooks

A Blood port of `../agent-hook` (Rust). The Rust version stays as it is and is the reference for behaviour: same input, same decision, same exit status, same message, with `agent-hook` replaced by `blood-hooks` in messages, config, cache and data paths.

## Commands

- `blood test FILE_tests.blood` while working, `blood check` and `blood lint` before finishing.
- `tools/build.sh` makes the release binary, `./blood-hooks`.
- `blood guide list` names the language guides. Read `language`, `ownership`, `effects`, `naming`, `style`, `traps` and `perf` before writing Blood, and look signatures up with `blood map --sig 'std.json.Doc.*'`.

## Style

- No comments. Names and structure explain the code. `///` docs only where a signature cannot say it.
- Blood's own naming: the path is the first word (`shell.parse`, not `shell.parse_shell`), full words, `as_`/`to_`/`into_`/`from_`.
- Every exported item is `pub`, everything else `priv`. Match every variant of a closed enum. Use enums over flags, `Option` over sentinels.
- Services (`std.sys.Fs`, `std.sys.Env`, ...) come in through `needs`. Only `main` and tests `provide` them. No FFI outside `host.blood`.
- Tests sit beside the code in `*_tests.blood`, use in-memory layers where they can, and test behaviour.

## Speed and size

The hook runs before every tool call. `pre-tool` is the hot path.

- Take `let bytes: [u8] = text` once and index that. Borrow (`view`, `[T]`, `get_view`) and clone only what outlives its source.
- Check cheaply first: skip a whole analysis when a short substring search rules it out.
- No regex package, no threads. JSON goes through `blood_hooks.json`, not `std.json`; use `to_table` for several lookups in one object.
- Prefer one shared function over several specialised ones: generic instantiations and inlining cost size.

## Safety

This guards against destructive commands. Never index without knowing the bound, because a trap ends the process and the agent then runs the command unchecked. Compiler bugs to stay clear of: `v[i] + f()?` can skip the bounds check (anomalyco/blood#3996), and `f(v, g(mut v))` can show `f` the changed `v` (#917). Bind each part with `let` first.
