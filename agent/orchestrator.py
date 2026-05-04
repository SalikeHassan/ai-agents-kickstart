# The orchestrator is the brain of the agent system.
# In the subagent architecture, its role shifts from doing work itself to
# COORDINATING two specialist subagents — like an Azure Durable Functions
# orchestrator calling Activity Functions in sequence.
#
# Old flow: Orchestrator → MCP tools directly (single agent)
# New flow: Orchestrator → content_fetcher → scorer → return result
#
# The orchestrator no longer calls any MCP tools itself. It:
#   1. Calls content_fetcher to get candidate movies from TMDB
#   2. Passes those candidates to scorer to get the top 3
#   3. Aggregates cost across both subagents
#   4. Returns the final result to main.py

import logging
from dotenv import load_dotenv

# Subagents — each is an independent async function that runs its own
# claude_agent_sdk query() session with its own context window.
from agent.content_fetcher import fetch_candidates
from agent.scorer import score_and_rank

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

load_dotenv()


async def get_recommendations(
    viewer_id: str,
    display_name: str,
    preferences: dict,
    watch_history: list,
    prompt: str,
) -> dict:
    """Coordinate content_fetcher and scorer subagents to produce recommendations.

    This function is the only entry point called by main.py — the public API
    of the agent layer does not change even though the internals are now split
    across two subagents.
    """

    # Extract preferences once — passed explicitly to each subagent since
    # subagents don't share context with the orchestrator or each other.
    favourite_genres = preferences.get("favourite_genres", [])
    preferred_duration = preferences.get("preferred_duration_minutes", 120)
    language = preferences.get("language_preference", "en")
    watch_history_titles = [w.get("title") for w in watch_history]

    total_cost = 0.0

    # --- Step 1: Fetch candidates ---
    # content_fetcher runs its own agent session, calls MCP tools, and returns
    # a flat list of movie dicts. We await it before proceeding — sequential
    # coordination, same as awaiting an Activity in Durable Functions.
    logger.info("[orchestrator] Starting content_fetcher subagent")
    candidates = await fetch_candidates(
        favourite_genres=favourite_genres,
        language_preference=language,
        preferred_duration_minutes=preferred_duration,
    )
    logger.info("[orchestrator] content_fetcher returned %d candidates", len(candidates))

    # Guard: if the fetcher returned nothing (TMDB down, bad token, etc.)
    # return early rather than passing an empty list to the scorer.
    if not candidates:
        logger.warning("[orchestrator] No candidates returned — aborting scoring")
        return {
            "viewer_id": viewer_id,
            "recommendations": [],
            "total_cost_usd": total_cost,
            "message": "No candidates fetched from content source",
        }

    # --- Step 2: Score and rank ---
    # scorer receives all candidates plus full viewer context.
    # It calls NO MCP tools — pure reasoning on the data we pass in.
    logger.info("[orchestrator] Starting scorer subagent with %d candidates", len(candidates))
    recommendations = await score_and_rank(
        candidates=candidates,
        display_name=display_name,
        favourite_genres=favourite_genres,
        preferred_duration_minutes=preferred_duration,
        language_preference=language,
        watch_history_titles=watch_history_titles,
    )
    logger.info("[orchestrator] scorer returned %d recommendations", len(recommendations))

    # --- Step 3: Aggregate and return ---
    # Cost tracking: in a full implementation you'd sum costs returned from
    # each subagent's ResultMessage. For now the orchestrator itself has no
    # query() call so total_cost comes from subagent logs only.
    # TODO: surface per-subagent cost from fetch_candidates and score_and_rank
    #       return values if cost visibility is needed at the API level.
    message = "success" if recommendations else "Scorer returned no recommendations"

    return {
        "viewer_id": viewer_id,
        "recommendations": recommendations,
        "total_cost_usd": total_cost,
        "message": message,
    }
    
    

#............ Without subagent...........
    # The orchestrator is the brain of the agent system.
# It builds the AI's instructions, connects it to the MCP tools,
# streams the AI's responses turn-by-turn, and extracts the final result.
# Think of it like an Azure Durable Functions orchestrator — it coordinates
# work across multiple steps and waits for each to complete.

# import json
# import logging
# import os
# import re
# import sys
# from dotenv import load_dotenv

# # claude_agent_sdk is the current recommended Python client for running Claude agents.
# # It superseded the older claude_code_sdk package.
# #
# # query()              — starts an agent session and returns an async stream of messages
# # ClaudeAgentOptions  — configuration object (tools, MCP servers, permissions, etc.)
# # AssistantMessage    — a message turn where Claude produces text or calls a tool
# # ResultMessage       — final summary message with cost/usage stats
# from claude_agent_sdk import query, ClaudeAgentOptions, AssistantMessage, ResultMessage

# logging.basicConfig(level=logging.INFO)
# logger = logging.getLogger(__name__)

# # Load ANTHROPIC_API_KEY and other env vars from the .env file
# load_dotenv()

# # Absolute path to the MCP server script so it works regardless of cwd
# _MCP_SERVER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mcp_server.py")

# # sys.executable is the Python binary currently running this code (the venv Python).
# # We reuse it to spawn the MCP server so it has the same packages available.
# _PYTHON = sys.executable


# def _extract_json_array(text: str) -> list | None:
#     """Pull a JSON array out of Claude's text response.

#     Claude sometimes wraps output in markdown code fences (```json ... ```)
#     even when told not to, or adds a sentence before the array.
#     This function handles all three cases:
#       1. Plain JSON array
#       2. Array wrapped in ``` fences
#       3. Array embedded inside a larger text block
#     """
#     text = text.strip()

#     # Remove opening fence: ```json or just ```
#     text = re.sub(r"^```(?:json)?\s*", "", text)
#     # Remove closing fence
#     text = re.sub(r"\s*```$", "", text)
#     text = text.strip()

#     # Case 1 & 2: the whole text is (or was) a JSON array
#     try:
#         parsed = json.loads(text)
#         if isinstance(parsed, list):
#             return parsed
#     except json.JSONDecodeError:
#         pass

#     # Case 3: JSON array is somewhere inside a larger text block
#     # re.DOTALL makes "." match newlines so multi-line arrays are captured
#     match = re.search(r"\[.*?\]", text, re.DOTALL)
#     if match:
#         try:
#             parsed = json.loads(match.group())
#             if isinstance(parsed, list):
#                 return parsed
#         except json.JSONDecodeError:
#             pass

#     return None


# # `async def` is Python's equivalent of C# `async Task<T>` — the function is
# # non-blocking so FastAPI can serve other requests while Claude is thinking.
# async def get_recommendations(viewer_id: str, display_name: str,
#                                preferences: dict, watch_history: list,
#                                prompt: str) -> dict:

#     # --- System prompt ---
#     # This is the "role card" / contract you hand to the AI before the conversation starts.
#     # It defines:
#     #   • Who the AI is (content recommendation engine)
#     #   • Context it needs (viewer profile, watch history)
#     #   • What to do step by step (fetch catalogue → analyse → return JSON)
#     #   • Exact output schema (so we can parse it reliably)
#     # The {{ }} double-braces are Python f-string escaping for literal { } characters.
#     system_prompt = f"""You are a content recommendation engine for StreamIQ.

# Viewer: {display_name} (ID: {viewer_id})
# Preferences:
# - Favourite genres: {preferences.get('favourite_genres', [])}
# - Preferred duration: {preferences.get('preferred_duration_minutes', 120)} minutes
# - Language: {preferences.get('language_preference', 'en')}

# Watch history titles: {[w.get('title') for w in watch_history]}

# Your task:
# 1. Use mcp__streamiq-content__get_all_content tool to fetch the content catalogue
# 2. Analyse which content matches the viewer preferences
# 3. Return exactly 3 recommendations as a JSON array with this structure:
# [
#   {{
#     "content_id": "string",
#     "title": "string",
#     "genre": "string",
#     "duration_minutes": number,
#     "match_score": number between 0 and 1,
#     "reason": "why this matches the viewer"
#   }}
# ]

# Return ONLY the JSON array. No other text.
# """

#     # The user prompt is the actual request message — like the HTTP request body.
#     # The system prompt above is more like the service configuration / SLA.
#     user_prompt = prompt or f"Recommend content for {display_name}"

#     # Accumulators — we build these up as we stream Claude's response turns
#     recommendations = []
#     total_cost = 0.0
#     message = ""

#     # --- Start the agent session ---
#     # query() launches a Claude agent subprocess and returns an async generator.
#     # Each iteration yields one "message" from the conversation stream —
#     # similar to consuming messages from an Azure Event Hub partition.
#     async for response in query(
#         prompt=user_prompt,
#         options=ClaudeAgentOptions(
#             system_prompt=system_prompt,

#             # `tools` (new in claude_agent_sdk) controls which built-in tools
#             # are available to Claude at all — like the service registry.
#             # An empty list [] disables all built-in tools (Bash, Read, Write, etc.)
#             # so Claude can ONLY use our MCP tools. This is important for security:
#             # without it Claude could read/write files on the server.
#             tools=[],

#             # `allowed_tools` controls which tools auto-execute without asking
#             # for permission. Distinct from `tools` above:
#             #   tools=[]         → built-in tools are disabled entirely
#             #   allowed_tools=[…] → these MCP tools run without approval prompts
#             # Format: mcp__<server-name>__<tool-name>
#             allowed_tools=[
#                 "mcp__streamiq-content__get_all_content",
#                 "mcp__streamiq-content__search_content",
#             ],

#             # Register our MCP server so the agent knows where to find the tools.
#             # type "stdio" means the SDK will spawn the script as a child process
#             # and communicate via stdin/stdout pipes — no network port needed.
#             # This is equivalent to registering a microservice in a service registry.
#             mcp_servers={
#                 "streamiq-content": {
#                     "type": "stdio",
#                     "command": _PYTHON,          # which Python binary to use
#                     "args": [_MCP_SERVER_PATH],  # which script to run
#                 }
#             },

#             # Skip interactive permission prompts — essential when running headlessly
#             # inside a web server (no terminal to approve tool calls).
#             # Equivalent to using a managed identity / service principal instead of
#             # interactive browser login in Azure.
#             permission_mode="bypassPermissions",

#             # Maximum number of back-and-forth turns between Claude and the tools.
#             # Each turn = Claude thinks → calls a tool → reads result → thinks again.
#             max_turns=5,

#             # Working directory for the Claude agent subprocess
#             cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
#         )
#     ):
#         # --- Handle each message type from the stream ---

#         if isinstance(response, AssistantMessage):
#             # AssistantMessage is any turn where Claude produces output.
#             # A single turn can contain multiple content blocks:
#             #   • TextBlock       — plain text or the final JSON answer
#             #   • ToolUseBlock    — Claude deciding to call an MCP tool
#             #   • ToolResultBlock — the tool's return value fed back to Claude
#             for block in response.content:
#                 if hasattr(block, "text") and block.text:
#                     logger.info("Assistant text: %s", block.text[:500])
#                     # Try to extract a JSON array from this text block.
#                     # If Claude returned the final recommendations, this captures them.
#                     parsed = _extract_json_array(block.text)
#                     if parsed is not None:
#                         recommendations = parsed
#                         message = "success"

#         elif isinstance(response, ResultMessage):
#             # ResultMessage is the final envelope the SDK sends after the session ends.
#             # It carries cost/usage stats and a status code — like an HTTP 200/500
#             # response at the very end of a long streaming transfer.
#             logger.info("Result: subtype=%s cost=%s", response.subtype, response.total_cost_usd)
#             if response.total_cost_usd is not None:
#                 total_cost = response.total_cost_usd

#             if response.subtype == "error_max_turns":
#                 message = "Hit max turns limit"
#             elif response.subtype == "error_during_execution":
#                 message = "Execution error occurred"
#             elif response.subtype == "success" and not message:
#                 # Only set "success" here if we never got valid JSON above
#                 message = "success"

#     return {
#         "viewer_id": viewer_id,
#         "recommendations": recommendations,
#         "total_cost_usd": total_cost,
#         "message": message
#     }