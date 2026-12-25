// @ts-nocheck
import { execFile, execFileSync } from "node:child_process";

const BIN = process.env.BLOOD_HOOKS_BIN || "blood-hooks";
const MONITORED_TOOLS = new Set(["bash", "shell", "write", "edit", "read", "patch", "apply_patch"]);
const SKIPPED = Symbol("blood-hooks-skipped");

function callBloodHooksSync(subcmd, payload, timeout = 4000) {
  try {
    const out = execFileSync(BIN, ["--agent", "pi", subcmd], {
      input: JSON.stringify(payload),
      encoding: "utf8",
      timeout,
      stdio: ["pipe", "pipe", "pipe"],
    }).trim();
    if (!out) {
      return subcmd === "pre-tool"
        ? { decision: "deny", reason: "blood-hooks returned empty pre-tool response" }
        : null;
    }
    return JSON.parse(out);
  } catch (err) {
    if (err?.code === "ENOENT") return SKIPPED;
    if (subcmd === "pre-tool") {
      return { decision: "deny", reason: "blood-hooks failed to evaluate pre-tool check" };
    }
    return null;
  }
}

function callBloodHooksAsync(subcmd, payload, timeout = 30000) {
  return new Promise((resolve) => {
    const child = execFile(
      BIN,
      ["--agent", "pi", subcmd],
      { encoding: "utf8", timeout },
      (err, stdout) => {
        if (err) {
          resolve(null);
          return;
        }
        const trimmed = String(stdout || "").trim();
        try {
          resolve(trimmed ? JSON.parse(trimmed) : null);
        } catch {
          resolve(null);
        }
      }
    );
    if (child.stdin) {
      child.stdin.on("error", () => {});
      child.stdin.end(JSON.stringify(payload));
    }
  });
}

export default function (pi) {
  let stopHookActive = false;

  pi.on("tool_call", (event, ctx) => {
    const tool = String(event?.toolName || event?.tool || "").toLowerCase();
    if (!MONITORED_TOOLS.has(tool)) return;

    const res = callBloodHooksSync("pre-tool", {
      hook_event_name: "PreToolUse",
      tool_name: tool,
      tool_input: event?.input || {},
      cwd: ctx?.cwd || process.cwd(),
    });
    if (res === SKIPPED) return;

    if (res && typeof res === "object" && res.decision === "allow") return;
    if (
      res &&
      typeof res === "object" &&
      res.decision === "rewrite" &&
      typeof res.command === "string" &&
      event?.input
    ) {
      event.input.command = res.command;
      return;
    }
    const reason =
      res && typeof res === "object" && (res.decision === "deny" || res.decision === "ask")
        ? res.reason || "policy violation"
        : "invalid blood-hooks pre-tool verdict";
    return {
      block: true,
      reason: `blood-hooks blocked: ${reason}`,
    };
  });

  pi.on("agent_before_settle", async (event, ctx) => {
    const res = await callBloodHooksAsync(
      "stop-check",
      {
        session_id: ctx?.sessionManager?.getSessionId?.() || "pi",
        stop_hook_active: stopHookActive,
        cwd: ctx?.cwd || process.cwd(),
      },
      30000
    );
    if (res?.decision === "block" && res.reason) {
      stopHookActive = true;
      return {
        entries: [
          ...(event?.entries || []),
          {
            type: "custom_message",
            customType: "blood-hooks-stop-check",
            content: res.reason,
            display: true,
          },
        ],
        continue: true,
      };
    }
    stopHookActive = false;
  });

  pi.on("agent_settled", () => {
    stopHookActive = false;
  });
}
