# Content Fetcher Subagent
# Responsible for one thing only: fetch candidate movies from TMDB via MCP tools.
# Spawned by the orchestrator via the Task tool — runs in its own isolated context.
#
# Analogy: think of this as an Azure Durable Functions Activity Function —
# it does one discrete unit of work and returns a result to the orchestrator.
# It has NO awareness of the parent conversation or the scorer subagent.

import json
import logging
import os
import re
import sys
from dotenv import load_dotenv

from claude_agent_sdk import (
    query,
    ClaudeAgentOptions,
    AssistantMessage,
    # HookMatcher wraps one or more hook callbacks and an optional tool-name filter.
    # Registered under PreToolUse so log_tool_use fires before every MCP tool call.
    HookMatcher,
    ResultMessage,
)
# Shared SDK hook callback — defined once in hooks/logging_hook.py and imported
# by every subagent that needs tool-call observability. Avoids duplicating the
# logging logic across content_fetcher and scorer.
from hooks.logging_hook import log_tool_use

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

load_dotenv()

_MCP_SERVER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mcp_server.py")
_PYTHON = sys.executable


def _extract_json_array(text: str) -> list | None:
    """Same JSON extraction helper as the orchestrator.
    Each subagent is an independent process so it carries its own copy.
    """
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    text = text.strip()

    try:
        parsed = json.loads(text)
        if isinstance(parsed, list):
            return parsed
    except json.JSONDecodeError:
        pass

    match = re.search(r"\[.*?\]", text, re.DOTALL)
    if match:
        try:
            parsed = json.loads(match.group())
            if isinstance(parsed, list):
                return parsed
        except json.JSONDecodeError:
            pass

    return None


async def fetch_candidates(
    favourite_genres: list[str],
    language_preference: str,
    preferred_duration_minutes: int,
) -> list[dict]:
    """Fetch candidate movies from TMDB that loosely match viewer preferences.

    This subagent calls the MCP tools directly and returns a flat list of
    movie dicts. It does NOT score or rank — that is the scorer's job.
    Separation of concerns: fetch vs score are independent, testable units.

    Args:
        favourite_genres:          e.g. ["Sci-Fi", "Action"]
        language_preference:       ISO 639-1 code e.g. "en", "ko"
        preferred_duration_minutes: viewer's ideal runtime e.g. 120
    """

    # --- System prompt ---
    # Subagents don't inherit the parent's system prompt — each gets its own.
    # This one scopes the subagent strictly to fetching, not scoring.
    # We pass viewer preferences here so the subagent can make smart filter
    # choices (e.g. pass genre to search_content rather than fetching everything).
    system_prompt = f"""You are a content fetching agent for StreamIQ.

Your ONLY job is to fetch candidate movies from the MCP tools.
Do NOT score, rank, or recommend — just fetch and return raw movie data.

Viewer preferences to guide your fetch strategy:
- Favourite genres: {favourite_genres}
- Language preference: {language_preference}
- Preferred duration: {preferred_duration_minutes} minutes

Fetch strategy:
1. Call mcp__streamiq-content__get_all_content to get popular movies
2. Also call mcp__streamiq-content__search_content for each favourite genre
   to get genre-specific candidates
3. Deduplicate by content_id — the same movie may appear in multiple results
4. For any candidate where duration_minutes is 0, call
   mcp__streamiq-content__get_content_detail to fill in the runtime
5. Return ALL candidates as a single JSON array — no filtering, no ranking

Return ONLY a JSON array of movie objects. No other text.
Each object must have: content_id, title, genre, duration_minutes, language, rating, overview
"""

    candidates = []

    async for response in query(
        prompt="Fetch candidate movies for recommendation",
        options=ClaudeAgentOptions(
            system_prompt=system_prompt,

            # Subagents get only the tools they need — principle of least privilege.
            # No Bash, no file access, only our three MCP content tools.
            tools=[],
            allowed_tools=[
                "mcp__streamiq-content__get_all_content",
                "mcp__streamiq-content__search_content",
                "mcp__streamiq-content__get_content_detail",
            ],
            mcp_servers={
                "streamiq-content": {
                    "type": "stdio",
                    "command": _PYTHON,
                    "args": [_MCP_SERVER_PATH],
                }
            },
            permission_mode="bypassPermissions",

            # Fetching only needs a few turns:
            # Turn 1 — get_all_content
            # Turn 2 — search_content per genre
            # Turn 3 — get_content_detail for any missing runtimes
            # Turn 4 — return JSON
            max_turns=8,

            # Low effort — this is a data retrieval task, not complex reasoning.
            # Saves tokens vs the scorer which needs deeper analysis.
            effort="low",
            # Load hooks and permissions from .claude/settings.json in the project root.
            # Without this, the spawned Claude Code subprocess only uses global user settings.
            setting_sources=["project"],

            # Register log_tool_use as a PreToolUse SDK hook.
            # matcher=None means "fire on every tool call" — no name filter applied.
            # To scope it to specific tools, pass a regex string e.g. matcher="search.*"
            hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[log_tool_use])]},
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            stderr=lambda line: logger.info("[fetcher MCP stderr] %s", line.rstrip()),
        ),
    ):
        if isinstance(response, AssistantMessage):
            for block in response.content:
                if hasattr(block, "text") and block.text:
                    logger.info("[fetcher] Claude text: %s", block.text[:300])
                    parsed = _extract_json_array(block.text)
                    if parsed is not None:
                        candidates = parsed

                elif hasattr(block, "name") and hasattr(block, "input"):
                    logger.info(
                        "[fetcher] ┌─ Tool call: %s | args: %s",
                        block.name,
                        json.dumps(block.input)[:200],
                    )

                elif hasattr(block, "content") and not hasattr(block, "text"):
                    logger.info(
                        "[fetcher] └─ Tool result: %s",
                        str(block.content)[:200],
                    )

        elif isinstance(response, ResultMessage):
            logger.info(
                "[fetcher] Done: subtype=%s cost=%s",
                response.subtype,
                response.total_cost_usd,
            )

    return candidates