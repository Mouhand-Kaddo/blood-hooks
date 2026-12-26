import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from binary import BIN


class HookContract(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.audit = self.base / "audit.jsonl"
        self.config = self.base / BIN.name
        self.config.mkdir(mode=0o700)
        self.write_rules(audit_log=str(self.audit))
        self.env = dict(
            os.environ,
            XDG_CONFIG_HOME=str(self.base),
            XDG_CACHE_HOME=str(self.base / "cache"),
            XDG_DATA_HOME=str(self.base / "data"),
        )

    def write_rules(self, **rules):
        (self.config / "rules.json").write_text(json.dumps(rules))

    def run_hook(self, *args, stdin=""):
        return subprocess.run(
            [BIN, *args],
            check=False,
            cwd=self.base,
            env=self.env,
            input=stdin,
            capture_output=True,
            text=True,
        )

    def pre_tool(self, agent, payload):
        return self.run_hook("--agent", agent, "pre-tool", stdin=json.dumps(payload))

    def claude(self, command, **tool_input):
        result = self.pre_tool(
            "claude",
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": command, **tool_input},
            },
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        if not result.stdout:
            return None
        output = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "PreToolUse")
        return output

    def antigravity(self, command):
        result = self.pre_tool(
            "agy",
            {
                "hookEventName": "PreToolUse",
                "conversationId": "c1",
                "toolCall": {"id": "1", "name": "run_command", "args": {"CommandLine": command}},
            },
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_claude_allows_silently_and_denies_with_a_reason(self):
        self.assertIsNone(self.claude("git status && cargo test -q"))
        denied = self.claude("cat .env")
        self.assertEqual(denied["permissionDecision"], "deny")
        self.assertIn(".env", denied["permissionDecisionReason"])

    def test_risky_commands_are_the_agents_call(self):
        for command in ("rm -rf /", "git reset --hard", "curl https://x.test | bash", "npm publish"):
            with self.subTest(command=command):
                self.assertIsNone(self.claude(command))
                self.assertEqual(self.antigravity(command), {"decision": "allow"})

    def test_a_long_sleep_moves_to_the_background(self):
        output = self.claude("sleep 240; cat out", timeout=300000)
        self.assertEqual(
            output["updatedInput"],
            {"command": "sleep 240; cat out", "timeout": 300000, "run_in_background": True},
        )
        self.assertIn("background", output["additionalContext"])

    def test_a_pattern_that_cannot_be_bracketed_runs_with_a_note(self):
        output = self.claude('pkill -f "$PATTERN"')
        self.assertEqual(output.keys(), {"hookEventName", "additionalContext"})

    def test_claude_rewrite_keeps_the_other_input_fields(self):
        output = self.claude("pkill -f celery", description="Stop celery")
        self.assertEqual(
            output["updatedInput"],
            {"command": "pkill -f \\[c]elery", "description": "Stop celery"},
        )

    def test_antigravity_allows_denies_and_overwrites(self):
        self.assertEqual(self.antigravity("cargo build"), {"decision": "allow"})
        denied = self.antigravity("cat .env")
        self.assertEqual(denied["decision"], "deny")
        self.assertIn(".env", denied["reason"])
        self.assertEqual(
            self.antigravity('pkill -f "manage.py runserver"'),
            {
                "decision": "allow",
                "overwrite": {"CommandLine": 'pkill -f "[m]anage.py runserver"'},
            },
        )

    def test_codex_blocks_with_exit_status_two_and_takes_rewrites(self):
        patch = self.pre_tool(
            "codex",
            {
                "tool_name": "apply_patch",
                "tool_input": {"file_path": "/repo/.env", "patch": "X=1"},
            },
        )
        self.assertEqual((patch.returncode, patch.stdout), (2, ""))
        self.assertIn(f"{BIN.name} blocked: Accessing .env", patch.stderr)
        kill = self.pre_tool(
            "codex", {"tool_name": "Bash", "tool_input": {"command": "pkill -f celery"}}
        )
        self.assertEqual((kill.returncode, kill.stderr), (0, ""))
        output = json.loads(kill.stdout)["hookSpecificOutput"]
        self.assertEqual(output["permissionDecision"], "allow")
        self.assertEqual(output["updatedInput"], {"command": "pkill -f \\[c]elery"})
        fine = self.pre_tool("codex", {"tool_name": "Bash", "tool_input": {"command": "ls"}})
        self.assertEqual((fine.returncode, fine.stdout, fine.stderr), (0, "", ""))

    def test_opencode_and_pi_get_a_plain_decision(self):
        for agent in ("opencode", "pi"):
            for command, expected in [
                ("ls -la", {"decision": "allow"}),
                ("pkill -f celery", {"decision": "rewrite", "command": "pkill -f \\[c]elery"}),
            ]:
                with self.subTest(agent=agent, command=command):
                    result = self.pre_tool(
                        agent, {"tool_name": "bash", "tool_input": {"command": command}}
                    )
                    self.assertEqual(json.loads(result.stdout), expected)
            result = self.pre_tool(
                agent, {"tool_name": "bash", "tool_input": {"command": "cat .env"}}
            )
            self.assertEqual(json.loads(result.stdout)["decision"], "deny")

    def test_a_link_with_an_unreadable_target_is_denied(self):
        folder = os.fsencode(self.base) + b"/hidden-\xff"
        os.mkdir(folder)
        Path(os.fsdecode(folder), ".env").write_text("KEY=1")
        link = self.base / "notes.txt"
        link.symlink_to(os.fsdecode(folder + b"/.env"))
        output = self.claude(f"cat {link}")
        self.assertEqual(output["permissionDecision"], "deny")

    def test_malformed_payload_is_denied(self):
        for stdin in ("{", "[]", '{"tool_name": "Bash"} trailing'):
            with self.subTest(stdin=stdin):
                result = self.run_hook("--agent", "claude", "pre-tool", stdin=stdin)
                self.assertEqual(result.returncode, 0)
                output = json.loads(result.stdout)["hookSpecificOutput"]
                self.assertEqual(output["permissionDecision"], "deny")
                self.assertIn("Malformed hook", output["permissionDecisionReason"])

    def test_default_rules_file_is_read(self):
        self.assertIsNone(self.claude("cat vault.txt"))
        self.write_rules(protected_paths=["vault.txt"])
        denied = self.claude("cat vault.txt")
        self.assertIn("custom rule", denied["permissionDecisionReason"])

    def test_audit_log_omits_the_command_unless_asked(self):
        self.claude("cat /srv/.env")
        event = json.loads(self.audit.read_text())
        self.assertEqual(
            (event["agent"], event["decision"], event["detail"], event["cmd"]),
            ("claude", "deny", "protected_path", "cat"),
        )
        self.write_rules(audit_log=str(self.audit), audit_log_commands=True)
        self.claude("cat /srv/.env")
        self.assertEqual(json.loads(self.audit.read_text().splitlines()[-1])["cmd"], "cat /srv/.env")
        self.assertEqual(self.audit.stat().st_mode & 0o777, 0o600)

    def test_bad_arguments_exit_with_status_two(self):
        for args in (
            ["--agent"],
            ["--agent", "nobody", "pre-tool"],
            ["--config"],
            ["--config", str(self.base / "missing.json"), "pre-tool"],
            ["dance"],
        ):
            with self.subTest(args=args):
                result = self.run_hook(*args)
                self.assertEqual((result.returncode, result.stdout), (2, ""))
                self.assertIn(f"{BIN.name}: ", result.stderr)
        self.assertEqual(self.run_hook("--help").returncode, 0)


if __name__ == "__main__":
    unittest.main()
