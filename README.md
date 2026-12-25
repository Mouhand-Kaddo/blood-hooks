# blood-hooks

One [Blood](https://github.com/anomalyco/blood) binary that hooks **Claude Code**, **Antigravity**, **Codex CLI**, **OpenCode** and **Pi**.

It is a port of [agent-hook](https://github.com/Mouhand-Kaddo/agent-hook), which is written in Rust. The same input should give the same decision, exit status and message, with `agent-hook` replaced by `blood-hooks`.

It needs Blood 0.0.23. Blood is a pre-alpha language and its compiler has known bugs, some of which can produce a wrong program without a warning. Run the tests and the parity check below on every build before you rely on it.

The pre-tool check takes about 0.21 ms from launch to exit on a short command and 0.28 ms on a long chain, against 0.45 ms and 0.49 ms for agent-hook 0.2.0. The binary is 452 KB against 973 KB. `tools/bench.sh` measures both.

It differs from agent-hook on purpose in three places. Two are stricter: a symlink whose target is not valid UTF-8 is refused, and so is a rules file that is not a JSON object. One is looser: a `pkill -f` or `pgrep -f` pattern that starts with a variable, such as `$DIR/run.sh`, is rewritten instead of refused.

## Subcommands

- `pre-tool` checks a tool call before it runs.
  - Rewrites `pkill -f` / `pgrep -f` patterns so they cannot match the calling shell (`manage.py` becomes `[m]anage.py`, and `$DIR/run.sh` becomes `$DIR/[r]un.sh`).
  - Denies recursive deletes (`rm -r`, or `find` with `-delete` or `-exec rm`) of system directories, the home directory, the whole working directory and `trusted_roots`. Asks before one removes any other visible top-level folder in the home directory. A `find` narrowed by a test such as `-name` is allowed.
  - Denies disk formatting, `dd` to block devices, and git commands that lose work: `git push --force` to main/master or deleting them, `git reset --hard`, `git clean -f`, and `git checkout` or `git restore` of the whole tree.
  - Denies running a download unread: `curl … | bash`, `bash <(curl …)`, `bash -c "$(curl …)"`. A download piped into a program that only parses it (`curl … | python3 -c …`) is allowed.
  - Denies the agent's file tools, and common commands such as `cat`, `grep`, `sed`, `cp`, `curl -d @file` and `git add`, access to `.env` files and private keys. Denies writing API keys into files. `.env.*.example` templates and public certificates stay readable, and so does loading a file without showing it (`source .env`, `--env-file .env`).
  - Denies Claude Code's main agent a foreground `sleep` of 30 s or more at the start of a command (`sleep 240; cat out`). Claude is woken when a background task exits, so it should end its turn instead. Background runs, subagents and the other agents are exempt.
  - Denies a `git commit`, `git commit-tree` or `git merge` whose message credits an AI agent (`Co-Authored-By: Claude …`, `Claude-Session:`, `Generated with Claude Code`), typed inline or in the file given to `-F`. Pull request bodies are left alone. It reads the command only, so a script that commits on its own is not seen.
  - Logs each decision to the `audit_log` path in `rules.json`.
- `stop-check` runs when the agent finishes a turn, only in repos under `trusted_roots`.
  - Checks changed files read-only by default using the configured Ruff, Biome, Prettier, ESLint, gofmt, go vet and rustfmt tools. A clean checkout has no files to check. Run the project's verification task before handoff.
  - Checks only the files the session changed, read from the Claude Code or Codex transcript: files its edit tools wrote, and files written while one of its shell commands ran. A command that took over 30 seconds must also name the file, so an edit you make during a long test run is not blamed on it. Subagents count towards their session. Antigravity, OpenCode and Pi give no such record, so there every dirty file is checked.
  - Looks at the repo the session stops in, not at other worktrees it edited.
  - A launcher that knows file ownership can include `"blood_hooks": {"owned_files": ["src/main.rs"]}` in the Stop payload. The key `agent_hook` works too, so launchers written for agent-hook need no change. Use exact repo-relative paths. Only add `"isolated": true` inside that object when the worker has exclusive use of the checkout and files. This enables fixes on the listed dirty files. The stock adapters supply no scope and perform no fixes. Go vet checks the containing package.
  - Reports failed checks and added suppressions. A tool that is not installed is skipped and recorded as `unavailable` in the audit log, without blocking: the agent cannot fix it. Only successful checks with stable inputs are cached. The recursion guard skips the immediate follow-up. Once the agent has answered a report, the same report is not sent again (`answered` in the audit log) until it changes or the check passes.
  - Records Stop outcomes, file count, mode and check timings in microseconds in the configured audit log. Stop records omit paths, file contents and diagnostics.
  - Skips untracked dependency and build folders (`node_modules`, `.venv`, `target`, `dist`, `build`).
- `context-left` tells Claude how much context it has left after each batch of tool calls (`PostToolBatch`, Claude Code 2.1.345 or later).
  - Counts down to the auto-compact window from `CLAUDE_CODE_AUTO_COMPACT_WINDOW` or the user settings, or to the model's context window when neither is set or the model's is smaller.
  - Reads usage from the last recorded reply, so it leaves out the newest tool results. Subagents get their own count. Prints nothing until a reply is recorded, including right after a compaction.
- `issue` stores complaints that agents file about what slowed them down, for you to review and fix later.
  - `issue add` reads `title:`, `happened:`, `reproduce:` and `cost:` from stdin. All four are required, and a report containing an API key is refused.
  - `issue list [--all]`, `issue show ID` and `issue close ID fixed|wontfix WHY` are for the review. Closing needs both the reason and a why.
  - Each issue is a JSON file in `~/.local/share/blood-hooks/issues` (`$XDG_DATA_HOME` is respected) with the repo and commit it came from. Issues filed in a worktree name the main checkout. Each machine keeps its own.
  - Agents file issues because their instructions say so; no hook forces it.
- `statusline` prints the Claude Code status line.

## Limits

This is a safety net for an agent's mistakes, not a sandbox. It reads the command text before it runs, so it cannot see what a script does, what a variable holds (`rm -rf "$DIR"`), what a recursive search turns up (`grep -r KEY .`), or a download that is saved first and run later. Use containers or file permissions against an agent you do not trust.

## Build and test

You need Blood 0.0.23, `clang` and Python 3.12 or later. On 64-bit x86 Linux the build also needs `curl`, `zstd` and `tar`.

```bash
tools/build.sh
blood test
python3 -m unittest discover tests
python3 tests/parity.py
tools/bench.sh
```

- `tools/build.sh [0|1|2|3|s|z]` writes `./blood-hooks`. The optimisation level defaults to `z`, the smallest, which starts as fast as the others. On 64-bit x86 Linux it links statically against musl, because a static binary starts faster. It downloads a pinned musl package, checks its SHA-256 and unpacks it into `.toolchain/`; nothing is installed on the system. `tools/startup.c` skips the Blood runtime's own read of `/proc/self/environ`, which only looks for a thread limit and costs 45 µs per launch. Other machines get a normal build.
- `python3 -m unittest discover tests` runs the built binary from outside. Set `BLOOD_HOOKS_BIN` to test another one.
- `tests/parity.py` sends the cases in `tests/parity_cases.jsonl` to both the Rust binary and this one and reports every difference. Only the wording of JSON parse errors may differ. It expects a release build of agent-hook in `../agent-hook`; `--rust` and `--blood` take other paths.
  - `--transcripts ~/.claude/projects --limit 20000` uses the shell, read and write calls from your Claude Code transcripts instead. The commands are never run. If something differs, the payloads go to a private file in the temporary folder. That file may hold secrets, so delete it when you are done.
- `tools/bench.sh` compares launch time and size with the Rust binary and with a program that does nothing. It takes `--rust`, `--blood` and `--rounds`.

## Install

Download the archive from the [latest release](https://github.com/Mouhand-Kaddo/blood-hooks/releases/latest) (Linux, x86-64 with AVX2, no other requirements) or build it yourself. Copy `blood-hooks` onto `PATH`. `blood-hooks --version` names the commit it was built from, with `-dirty` when tracked files had uncommitted changes. Then:

- **Shared rules:** copy `configs/rules.json` to `~/.config/blood-hooks/rules.json` and list your project folders in `trusted_roots`.
- **Claude Code:** merge `configs/claude-settings.json` into `~/.claude/settings.json`.
- **Antigravity:** copy `configs/antigravity-hooks.json` to `~/.gemini/config/hooks.json`.
- **Codex CLI:** merge `configs/codex-hooks.json` into `~/.codex/hooks.json`.
- **OpenCode:** copy `configs/opencode-blood-hooks.js` to `~/.config/opencode/plugins/blood-hooks.js`.
- **Pi:** copy `configs/pi-blood-hooks.ts` to `~/.pi/agent/extensions/blood-hooks.ts`.

## License

[MIT](LICENSE)
