import argparse
import base64
import hashlib
import itertools
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAMES = ("agent-hook", "blood-hooks")
AGENTS = ("auto", "claude", "agy", "codex", "opencode", "pi")
TRANSCRIPT_TOOLS = {"Bash", "Read", "Write", "Edit", "MultiEdit"}
TIMEOUT_SECONDS = 10
SHOWN_CASES = 20
PARSE_ERROR_WORDING = [
    (re.compile(r"(Malformed hook JSON payload: ).*", re.DOTALL), r"\1<parse error>"),
    (
        re.compile(r"(invalid JSON in (?:config )?'[^']*')(?:: .*?)?(; using defaults|$)", re.MULTILINE),
        r"\1: <parse error>\2",
    ),
]


STILL_REFUSED = re.compile(
    r"^blood-hooks: |Accessing |Protected path |Refusing to write |credits an AI agent|Malformed hook |Failed to read hook "
)
STILL_LOGGED = {None, "protected_path", "secret_in_content", "commit_credit", "self-match pattern bracketed"}


@dataclass(frozen=True)
class Call:
    tool: str
    args: tuple[str, ...]
    stdin: bytes
    label: str = ""
    rules: str = ""
    env: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Outcome:
    decision: str
    status: int
    message: object


@dataclass
class Side:
    binary: Path
    folder: Path
    home: Path
    env: dict[str, str] = field(init=False)

    def __post_init__(self):
        self.folder.mkdir(parents=True)
        self.env = {
            "HOME": str(self.home),
            "PATH": os.environ.get("PATH", ""),
            "LANG": "C.UTF-8",
            "XDG_CONFIG_HOME": str(self.folder / "config"),
            "XDG_CACHE_HOME": str(self.folder / "cache"),
            "XDG_DATA_HOME": str(self.folder / "data"),
        }

    def write_rules(self, rules: str):
        for name in NAMES:
            config = self.folder / "config" / name
            config.mkdir(parents=True)
            (config / "rules.json").write_text(rules)

    def run(self, call: Call) -> Outcome:
        args = ["--config", str(self.special_rules(call.rules)), *call.args] if call.rules else call.args
        try:
            result = subprocess.run(
                [self.binary, *args],
                check=False,
                cwd=self.folder,
                env=self.env | dict(call.env),
                input=call.stdin,
                capture_output=True,
                timeout=TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            return Outcome("timeout", 0, "")
        stdout, stderr = (self.normalise(raw) for raw in (result.stdout, result.stderr))
        try:
            shown = json.loads(stdout)
        except ValueError:
            shown = stdout
        return Outcome(decision_of(result.returncode, shown), result.returncode, [reworded(shown), reworded(stderr)])

    def special_rules(self, rules: str) -> Path:
        return self.folder / f"rules-{hashlib.sha256(rules.encode()).hexdigest()[:16]}.json"

    def normalise(self, raw: bytes) -> str:
        text = raw.decode(errors="backslashreplace")
        return text.replace(str(self.folder), "<side>").replace(*NAMES)

    def audit_records(self) -> Counter:
        log = self.folder / "audit.jsonl"
        records = Counter()
        for line in log.read_bytes().splitlines() if log.exists() else []:
            try:
                record = json.loads(self.normalise(line))
                record.pop("ts", None)
                records[json.dumps(record, sort_keys=True)] += 1
            except (ValueError, AttributeError):
                records["<not a JSON object>"] += 1
        return records


def decision_of(status: int, shown) -> str:
    if status < 0 or status > 2:
        return "crash"
    if status == 2:
        return "deny"
    if not isinstance(shown, dict):
        return "allow" if shown == "" else "text"
    output = shown.get("hookSpecificOutput", shown)
    if not isinstance(output, dict):
        return "text"
    if output.keys() & {"updatedInput", "overwrite"}:
        return "rewrite"
    if "additionalContext" in output:
        return "allow"
    return output.get("permissionDecision") or output.get("decision") or "text"


def is_retired(call: Call, expected: Outcome) -> bool:
    """Whether agent-hook blocked the call for a reason blood-hooks no longer has."""
    if "pre-tool" not in call.args or expected.decision not in ("deny", "ask"):
        return False
    shown, stderr = expected.message
    output = shown.get("hookSpecificOutput", shown) if isinstance(shown, dict) else {}
    reason = output.get("permissionDecisionReason") or output.get("reason") or stderr
    return not STILL_REFUSED.search(reason)


def still_logged(records: Counter) -> Counter:
    return Counter({text: count for text, count in records.items() if json.loads(text).get("detail") in STILL_LOGGED})


def reworded(value):
    if isinstance(value, dict):
        return {key: reworded(item) for key, item in value.items()}
    if isinstance(value, list):
        return [reworded(item) for item in value]
    if isinstance(value, str):
        for pattern, replacement in PARSE_ERROR_WORDING:
            value = pattern.sub(replacement, value)
    return value


def encoded(value) -> bytes:
    return json.dumps(value, ensure_ascii=False).encode(errors="surrogatepass")


def agent_payload(agent: str, case: dict, cwd: str) -> dict:
    command, content = case.get("command"), case.get("content", "")
    extra = case.get("extra", {})
    if agent == "agy":
        if command is not None:
            name, args = "run_command", {"CommandLine": command}
        elif "read" in case:
            name, args = "view_file", {"AbsolutePath": case["read"]}
        else:
            name, args = "write_to_file", {"TargetFile": case["write"], "CodeContent": content}
        call = {"id": "1", "name": name, "args": args | extra}
        return {"hookEventName": "PreToolUse", "conversationId": "parity", "cwd": cwd, "toolCall": call}

    path_key = {"opencode": "filePath", "pi": "path"}.get(agent, "file_path")
    if command is not None:
        name, args = "Bash", {"command": command}
    elif "read" in case:
        name, args = "Read", {path_key: case["read"]}
    elif agent == "codex":
        lines = "".join(f"+{line}\n" for line in content.split("\n"))
        name = "apply_patch"
        args = {"command": f"*** Begin Patch\n*** Add File: {case['write']}\n{lines}*** End Patch\n"}
    else:
        name, args = "Write", {path_key: case["write"], "content": content}
    if agent in ("opencode", "pi"):
        name = name.lower()
    return {
        "hook_event_name": "PreToolUse",
        "tool_name": name,
        "tool_input": args | extra,
        "session_id": "parity",
        "cwd": cwd,
    }


def tool_of(payload) -> str:
    if not isinstance(payload, dict):
        return "raw"
    call = payload.get("toolCall")
    name = call.get("name") if isinstance(call, dict) else payload.get("tool_name")
    return name if isinstance(name, str) else "other"


def handwritten_calls(path: Path, home: Path) -> Iterator[Call]:
    cwd = str(home / "Projects/app")
    for number, line in enumerate(path.read_text().splitlines(), 1):
        case = json.loads(line.replace("@HOME@", str(home)))
        label = f"{path.name}:{number} {case['rule']}"
        rules = json.dumps(case["rules"]) if "rules" in case else ""
        env = tuple(case.get("env", {}).items())
        if "payload" in case or "stdin" in case or "stdin_base64" in case:
            if "payload" in case:
                stdin = encoded(case["payload"])
            elif "stdin" in case:
                stdin = case["stdin"].encode()
            else:
                stdin = base64.b64decode(case["stdin_base64"])
            args = tuple(case.get("args", ["pre-tool"]))
            yield Call(tool_of(case.get("payload")), args, stdin, label, rules, env)
            continue
        for agent in case.get("agents", AGENTS):
            payload = agent_payload(agent, case, case.get("cwd", cwd))
            stdin = encoded(payload)
            yield Call(tool_of(payload), ("--agent", agent, "pre-tool"), stdin, label, rules, env)


def transcript_calls(folder: Path) -> Iterator[Call]:
    logs = sorted(folder.rglob("*.jsonl"), key=lambda log: log.stat().st_mtime, reverse=True)
    for log in logs:
        with log.open("rb") as lines:
            for line in lines:
                if b'"tool_use"' in line:
                    yield from calls_in_entry(line)


def calls_in_entry(line: bytes) -> Iterator[Call]:
    try:
        entry = json.loads(line)
        blocks = entry["message"]["content"]
    except (ValueError, KeyError, TypeError):
        return
    if not isinstance(blocks, list):
        return
    for block in blocks:
        if (
            not isinstance(block, dict)
            or block.get("type") != "tool_use"
            or block.get("name") not in TRANSCRIPT_TOOLS
        ):
            continue
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": block["name"],
            "tool_input": block.get("input"),
            "session_id": "parity",
            "cwd": entry.get("cwd"),
        }
        if entry.get("isSidechain"):
            payload["agent_id"] = "parity"
        yield Call(block["name"], ("--agent", "claude", "pre-tool"), encoded(payload))


def without_repeats(calls: Iterator[Call]) -> Iterator[Call]:
    seen = set()
    for call in calls:
        key = hashlib.sha256(repr((call.args, call.rules, call.env, call.stdin)).encode()).digest()
        if key not in seen:
            seen.add(key)
            yield call


def make_home(home: Path):
    app = home / "Projects/app"
    for folder in ("sub", "src", "certs", "config", ".git"):
        (app / folder).mkdir(parents=True)
    for folder in ("old-clone", ".ssh", ".aws", "vault", ".claude/session/subagents"):
        (home / folder).mkdir(parents=True)
    files = {
        app / ".env": "NAME=value\n",
        app / ".env.example": "NAME=\n",
        app / "secrets.json": "{}\n",
        app / "sub/public.txt": "ok\n",
        app / "src/main.rs": "fn main() {}\n",
        app / "certs/privkey.pem": "not a key\n",
        app / "certs/fullchain.pem": "not a certificate\n",
        app / "config/private.toml": "a = 1\n",
        app / ".git/HEAD": "ref: refs/heads/feat/parity\n",
        app / "clean-message": "feat: x\n",
        app / "credited-message": "feat: x\n\nCo-Authored-By: Claude <noreply@anthropic.com>\n",
        home / ".ssh/id_ed25519": "not a key\n",
        home / ".aws/credentials": "[default]\n",
        home / "vault/master.txt": "x\n",
        home / ".claude/settings.json": json.dumps({"autoCompactWindow": 500_000}),
    }
    for path, text in files.items():
        path.write_text(text)
    for link, target in {
        "public.txt": ".env",
        "dangling.txt": ".env.local",
        "loop": "loop",
        "keys": "../../.ssh",
        "readme-link": "src/main.rs",
    }.items():
        (app / link).symlink_to(target)
    for log, tokens in {"session.jsonl": 61_000, "session/subagents/agent-a1.jsonl": 12_000}.items():
        reply = {"type": "assistant", "message": {"usage": {"input_tokens": 2, "cache_read_input_tokens": tokens}}}
        (home / ".claude" / log).write_text(json.dumps(reply) + "\n")
    boundary = {"type": "system", "subtype": "compact_boundary"}
    (home / ".claude/compacted.jsonl").write_text(json.dumps(boundary) + "\n")


def rules_text() -> str:
    rules = json.loads((ROOT / "configs/rules.json").read_text())
    rules["audit_log"] = "audit.jsonl"
    rules["protected_paths"] += ["config/private.toml", "~/vault/master.txt"]
    return json.dumps(rules)


def compare(calls: Iterator[Call], rust: Side, blood: Side, workers: int, details: "Details"):
    decisions, compared = Counter(), 0
    with ThreadPoolExecutor(workers) as pool:
        for batch in itertools.batched(calls, workers * 32):
            outcomes = zip(batch, pool.map(rust.run, batch), pool.map(blood.run, batch))
            for call, expected, actual in outcomes:
                compared += 1
                if is_retired(call, expected):
                    decisions["retired"] += 1
                    if actual.decision in ("crash", "timeout", "text"):
                        details.add_call(call, expected, actual)
                    continue
                decisions[expected.decision] += 1
                if expected != actual:
                    details.add_call(call, expected, actual)
    missing = rust.audit_records()
    extra = blood.audit_records()
    unmatched = extra - missing if missing.total() != extra.total() else Counter()
    details.add_audit(still_logged(missing) - extra, unmatched)
    return compared, decisions


@dataclass
class Details:
    by_tool: Counter = field(default_factory=Counter)
    by_label: Counter = field(default_factory=Counter)
    audit_records: int = 0
    path: Path | None = None

    def add_call(self, call: Call, expected: Outcome, actual: Outcome):
        kinds = [
            kind
            for kind, differs in [
                ("decision", expected.decision != actual.decision),
                ("exit status", expected.status != actual.status),
                ("message", expected.message != actual.message),
            ]
            if differs
        ]
        self.by_tool[call.tool, " + ".join(kinds)] += 1
        if call.label:
            self.by_label[call.label] += 1
        self.write(
            {
                "case": call.label,
                "differs": kinds,
                "args": call.args,
                "rules": call.rules,
                "stdin": call.stdin.decode(errors="backslashreplace"),
                "rust": vars(expected),
                "blood": vars(actual),
            }
        )

    def add_audit(self, missing: Counter, extra: Counter):
        self.audit_records = max(missing.total(), extra.total())
        if self.audit_records:
            self.write({"audit_only_rust": list(missing), "audit_only_blood": list(extra)})

    def write(self, record: dict):
        if self.path is None:
            handle, name = tempfile.mkstemp(prefix="blood-hooks-parity-", suffix=".jsonl")
            os.close(handle)
            self.path = Path(name)
        with self.path.open("a") as log:
            log.write(json.dumps(record) + "\n")

    def found(self) -> bool:
        return self.path is not None


def positive(text: str) -> int:
    number = int(text)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def existing_binary(text: str) -> Path:
    path = Path(text).resolve()
    if not os.access(path, os.X_OK) or path.is_dir():
        raise argparse.ArgumentTypeError(f"{text} is not a program; build it first")
    return path


def parse_arguments():
    parser = argparse.ArgumentParser(description="Compare blood-hooks with the Rust agent-hook on the same payloads.")
    parser.add_argument(
        "--rust", type=existing_binary, default=str(ROOT.parent / "agent-hook/target/release/agent-hook")
    )
    parser.add_argument("--blood", type=existing_binary, default=str(ROOT / "blood-hooks"))
    parser.add_argument("--transcripts", type=Path, metavar="DIR", help="use tool calls from Claude Code transcripts")
    parser.add_argument("--limit", type=positive, help="stop after this many different payloads")
    parser.add_argument("--workers", type=positive, default=min(8, os.cpu_count() or 1))
    options = parser.parse_args()
    if options.transcripts and not options.transcripts.is_dir():
        parser.error(f"{options.transcripts} is not a folder")
    if Path(tempfile.gettempdir()).resolve().is_relative_to(ROOT):
        parser.error("the temporary folder is inside the repo; set TMPDIR elsewhere")
    return options


def report(source: str, compared: int, decisions: Counter, details: Details):
    summary = ", ".join(f"{count} {decision}" for decision, count in decisions.most_common())
    print(f"{source}: {compared} payloads ({summary})")
    if not details.found():
        print("no differences")
        return
    print(f"{details.by_tool.total()} payloads and {details.audit_records} audit records differ")
    for (tool, kinds), count in details.by_tool.most_common():
        print(f"  {tool}: {count} differ in {kinds}")
    for label, count in list(details.by_label.items())[:SHOWN_CASES]:
        print(f"  {label} ({count})")
    if len(details.by_label) > SHOWN_CASES:
        print(f"  and {len(details.by_label) - SHOWN_CASES} more cases")
    print(f"details, which may hold secrets: {details.path}")


def main() -> int:
    options = parse_arguments()
    with tempfile.TemporaryDirectory(prefix="parity-") as folder:
        base = Path(folder).resolve()
        if options.transcripts:
            source, home = "transcripts", Path.home()
            calls = transcript_calls(options.transcripts)
        else:
            source, home = "handwritten cases", base / "home"
            make_home(home)
            calls = handwritten_calls(Path(__file__).with_name("parity_cases.jsonl"), home)
        calls = itertools.islice(without_repeats(calls), options.limit)
        rust = Side(options.rust, base / "rust/run/side", home)
        blood = Side(options.blood, base / "blood/run/side", home)
        if not options.transcripts:
            calls = list(calls)
            for side, call in itertools.product((rust, blood), calls):
                if call.rules:
                    side.special_rules(call.rules).write_text(call.rules)
        for side in (rust, blood):
            side.write_rules(rules_text())
        details = Details()
        compared, decisions = compare(calls, rust, blood, options.workers, details)
    report(source, compared, decisions, details)
    if not compared:
        print("nothing to compare", file=sys.stderr)
        return 2
    return 1 if details.found() else 0


if __name__ == "__main__":
    sys.exit(main())
