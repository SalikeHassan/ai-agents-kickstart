import json
import logging
import sys
from datetime import datetime, timezone

logger = logging.getLogger(__name__)


# SDK hook callback — fires before every tool call inside a claude_agent_sdk query() session.
# This is the in-process equivalent of the Claude Code CLI shell hook registered in
# settings.json. The two coexist: main() below handles CLI sessions, log_tool_use handles
# SDK query() sessions.
#
# Signature matches HookCallback: (input_data, tool_use_id, context) → dict
#   input_data  — dict with hook_event_name, tool_name, tool_input, tool_use_id
#   tool_use_id — unique ID for this specific tool call
#   context     — metadata about the running agent session
#
# Return value controls what happens next:
#   {}                              → allow the tool call to proceed (pass-through)
#   {"permissionDecision": "deny"}  → block the tool call entirely
#
# Analogy: think of this like an Azure Policy that intercepts every ARM call —
# it can log, audit, or deny before the operation reaches the resource.
async def log_tool_use(input_data, tool_use_id, context):
    log_entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "event": "pre_tool_use",
        "tool_name": input_data.get("tool_name", "unknown"),
        "tool_input": input_data.get("tool_input", {}),
    }
    logger.info(json.dumps(log_entry))
    return {}  # empty dict = allow the operation


# Claude Code CLI shell hook — used when running Claude Code interactively from the terminal.
# Registered in .claude/settings.json under PreToolUse.
# Reads the event as JSON from stdin (Claude Code writes it), logs to stderr, exits 0.
# Exit 0 = allow; exit non-zero = block. Distinct from the SDK hook above because
# the CLI spawns this as a subprocess rather than calling it as a Python function.
def main():
    try:
        event = json.loads(sys.stdin.read())
    except json.JSONDecodeError:
        sys.exit(0)

    tool_name = event.get("tool_name", "unknown")
    tool_input = event.get("tool_input", {})
    timestamp = datetime.now(timezone.utc).isoformat()

    log_entry = {
        "timestamp": timestamp,
        "event": "Salike Hassan Hooks pre_tool_use",
        "tool_name": tool_name,
        "tool_input": tool_input,
    }

    print(json.dumps(log_entry), file=sys.stderr)

    sys.exit(0)


if __name__ == "__main__":
    main()