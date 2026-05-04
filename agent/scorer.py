# Scorer Subagent
# Receives a list of candidate movies and viewer preferences,
# scores each candidate, and returns exactly 3 recommendations.
#
# This subagent is purely analytical — it calls NO MCP tools and makes NO
# HTTP requests. All the data it needs is passed in via its prompt.
# Analogy: a pure-function Activity in Azure Durable Functions — input in,
# scored output out, no side effects.

import json
import logging
import os
import re
from dotenv import load_dotenv

from claude_agent_sdk import (
    query,
    ClaudeAgentOptions,
    AssistantMessage,
    # HookMatcher wraps one or more hook callbacks and an optional tool-name filter.
    # Registered under PreToolUse so log_tool_use fires before every tool call.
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


def _extract_json_array(text: str) -> list | None:
    """Same JSON extraction helper — each subagent is independent."""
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


async def score_and_rank(
    candidates: list[dict],
    display_name: str,
    favourite_genres: list[str],
    preferred_duration_minutes: int,
    language_preference: str,
    watch_history_titles: list[str],
) -> list[dict]:
    """Score candidate movies against viewer preferences and return top 3.

    Receives the raw candidate list from content_fetcher and applies
    preference-weighted scoring. No MCP calls — pure reasoning on provided data.

    Args:
        candidates:                 Raw movie list from content_fetcher
        display_name:               Viewer's name for personalised reasoning
        favourite_genres:           e.g. ["Sci-Fi", "Action"]
        preferred_duration_minutes: Viewer's ideal runtime
        language_preference:        ISO 639-1 code
        watch_history_titles:       Titles already watched — avoid recommending these
    """

    # Serialise candidates into the prompt directly.
    # Since subagents don't share context, the full dataset must be embedded here.
    # This is the key architectural difference vs the single-agent approach:
    # instead of Claude fetching data mid-conversation, we pre-load it.
    candidates_json = json.dumps(candidates, indent=2)

    system_prompt = f"""You are a content scoring agent for StreamIQ.

You will receive a list of candidate movies and viewer preferences.
Your job is to score each candidate and return exactly the top 3 recommendations.

Viewer: {display_name}
Preferences:
- Favourite genres: {favourite_genres}
- Preferred duration: {preferred_duration_minutes} minutes
- Language preference: {language_preference}

Watch history (already seen — do NOT recommend these):
{watch_history_titles}

Scoring criteria — compute a match_score between 0.0 and 1.0 for each candidate:
- Genre match:    +0.5 if genre is in favourite_genres, +0.2 if adjacent genre
- Duration match: +0.3 if within 20 minutes of preferred_duration_minutes,
                  +0.1 if within 40 minutes
- Language match: +0.2 if matches language_preference
- Quality boost:  rating (0–1 float) adds up to +0.1 to the final score
- Already watched: score = 0.0 (exclude entirely)

Return ONLY a JSON array of exactly 3 items. No other text.
Each item must follow this exact schema:
[
  {{
    "content_id": "string",
    "title": "string",
    "genre": "string",
    "duration_minutes": number,
    "match_score": number between 0 and 1,
    "reason": "one sentence explaining why this matches {display_name}'s preferences"
  }}
]
"""

    user_prompt = f"""Here are the candidate movies to score:

{candidates_json}

Score each one against the viewer preferences and return the top 3 as a JSON array."""

    recommendations = []

    async for response in query(
        prompt=user_prompt,
        options=ClaudeAgentOptions(
            system_prompt=system_prompt,

            # Scorer needs NO tools — all data is already in the prompt.
            # Disabling tools entirely keeps the context lean and turns fast.
            tools=[],
            allowed_tools=[],

            permission_mode="bypassPermissions",

            # Scoring is a single reasoning turn:
            # Turn 1 — analyse candidates → return ranked JSON
            # We set max_turns=3 as a safety buffer only.
            max_turns=3,

            # High effort — this is the analytical core of the system.
            # We want thorough reasoning on genre/duration/language matching.
            effort="high",
            # Load hooks and permissions from .claude/settings.json in the project root.
            # Without this, the spawned Claude Code subprocess only uses global user settings.
            setting_sources=["project"],

            # cwd must point to the project root so the subprocess finds .claude/settings.json.
            # __file__ is scorer.py inside agent/, so two dirname() calls walk up to the root.
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),

            # Register log_tool_use as a PreToolUse SDK hook.
            # matcher=None means "fire on every tool call" — no name filter applied.
            # To scope it to specific tools, pass a regex string e.g. matcher="search.*"
            hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[log_tool_use])]},
        ),
    ):
        if isinstance(response, AssistantMessage):
            for block in response.content:
                if hasattr(block, "text") and block.text:
                    logger.info("[scorer] Claude text: %s", block.text[:500])
                    parsed = _extract_json_array(block.text)
                    if parsed is not None:
                        recommendations = parsed

        elif isinstance(response, ResultMessage):
            logger.info(
                "[scorer] Done: subtype=%s cost=%s",
                response.subtype,
                response.total_cost_usd,
            )

    return recommendations