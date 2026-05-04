# MCP = Model Context Protocol.
# Think of it as an OpenAPI/gRPC contract that lets an AI model call your functions.
# Instead of HTTP, the transport here is stdio (stdin/stdout) — Claude Code spawns
# this script as a child process and talks to it through pipes, similar to how
# Azure Functions communicate via Service Bus queues but fully in-process.

import logging
import os
import sys
import httpx
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

# --- Why file logging instead of stderr ---
# The MCP server is a grandchild process:
#   uvicorn → Claude Agent SDK → Claude CLI → mcp_server.py
#
# Its stderr never reaches your terminal automatically — the CLI captures it
# and may or may not forward it upward. Writing to a file bypasses that chain
# entirely. Think of it like writing to Azure Blob Storage instead of relying
# on stdout in a containerised app: the log is always there regardless of
# how the process tree is wired.
#
# stdout is still OFF-LIMITS — the MCP JSON-RPC protocol uses it, so any
# text written there would corrupt the message stream.

_LOG_FILE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),  # project root
    "mcp_server.log",
)

_fmt = logging.Formatter(
    fmt="%(asctime)s [MCP] %(levelname)s  %(message)s",
    datefmt="%H:%M:%S",
)

# FileHandler — always works, survives any subprocess piping configuration.
# Open in append mode ("a") so logs accumulate across multiple requests.
_file_handler = logging.FileHandler(_LOG_FILE, mode="a")
_file_handler.setFormatter(_fmt)

# StreamHandler to stderr — best-effort; visible only if the CLI forwards it.
_stderr_handler = logging.StreamHandler(sys.stderr)
_stderr_handler.setFormatter(_fmt)

logging.basicConfig(level=logging.INFO, handlers=[_file_handler, _stderr_handler])
logger = logging.getLogger(__name__)

# Load TMDB_READ_ACCESS_TOKEN from .env
# This must be called before any tool runs, since tools are invoked by the SDK
# as a child process — the .env values are not inherited from the parent process.
load_dotenv()

# FastMCP is the framework that handles the MCP protocol boilerplate —
# analogous to ASP.NET Core handling HTTP plumbing so you just write controllers.
# The string "streamiq-content" is the server name; Claude Code uses it to
# prefix tool names: mcp__streamiq-content__get_all_content
mcp = FastMCP("streamiq-content")

# --- TMDB API config ---
# All TMDB v3 endpoints live under this base URL.
# We use the Read Access Token as a Bearer header — more secure than appending
# api_key=xxx to the URL (which would appear in logs and network traces).
_TMDB_BASE = "https://api.themoviedb.org/3"
_TMDB_TOKEN = os.getenv("TMDB_READ_ACCESS_TOKEN", "")

# Reusable headers dict — equivalent to setting DefaultRequestHeaders in
# HttpClient in .NET so every call automatically carries the auth header.
_HEADERS = {
    "Authorization": f"Bearer {_TMDB_TOKEN}",
    "accept": "application/json",
}

# TMDB returns a numeric genre_id, not a string name.
# This map lets us convert genre names coming from the AI ("Sci-Fi", "Action")
# into the IDs TMDB expects in its ?with_genres= filter.
# Full list: https://api.themoviedb.org/3/genre/movie/list
_GENRE_MAP = {
    "action": 28,
    "adventure": 12,
    "animation": 16,
    "comedy": 35,
    "crime": 80,
    "documentary": 99,
    "drama": 18,
    "fantasy": 14,
    "horror": 27,
    "mystery": 9648,
    "romance": 10749,
    "sci-fi": 878,
    "science fiction": 878,
    "thriller": 53,
    "western": 37,
}


def _normalize(movie: dict) -> dict:
    """Convert a raw TMDB movie dict into our internal content schema.

    TMDB returns snake_case keys with TMDB-specific field names.
    We normalise to the same schema our orchestrator and subagents expect —
    same idea as mapping an EF Core entity to a DTO in .NET.

    TMDB fields used:
      id              → content_id (cast to str so it matches our mock schema)
      title           → title
      genre_ids       → genre  (first genre id resolved to a name, or "Unknown")
      runtime         → duration_minutes (only present in detail endpoint)
      original_language → language
      vote_average    → rating (0–10 float)
      overview        → overview (plot summary for Claude to reason about)
    """
    # Reverse lookup: genre_id → genre name, using the first genre_id in the list.
    # genre_ids is present on search/discover results; runtime is only on detail calls.
    genre_id = movie.get("genre_ids", [None])[0]
    genre_name = next(
        (name.title() for name, gid in _GENRE_MAP.items() if gid == genre_id),
        "Unknown"
    )

    return {
        "content_id": str(movie.get("id", "")),
        "title": movie.get("title", ""),
        "genre": genre_name,
        # runtime is None on list endpoints — detail endpoint fills this in.
        # We default to 0 so downstream code can filter safely with > 0 checks.
        "duration_minutes": movie.get("runtime") or 0,
        "language": movie.get("original_language", "en"),
        # vote_average is a 0–10 float; map it to a 0–1 match_score range
        # so it fits the schema our orchestrator expects.
        "rating": round(movie.get("vote_average", 0) / 10, 2),
        "overview": movie.get("overview", ""),
    }


def _get(path: str, params: dict = None) -> dict:
    """Thin synchronous wrapper around httpx for TMDB GET requests.

    FastMCP tool functions are synchronous (not async), so we use httpx in
    blocking mode here — equivalent to HttpClient.GetAsync().Result in .NET
    (acceptable inside a subprocess, not in an async web server).

    Raises httpx.HTTPStatusError on 4xx/5xx so the MCP framework surfaces
    the error back to Claude as a tool failure message.
    """
    url = f"{_TMDB_BASE}{path}"
    safe_params = params or {}

    # Log outbound HTTP request — equivalent to logging the SQL query before executing it.
    # Helps diagnose wrong filters being sent (e.g. genre_id missing, wrong language code).
    logger.info("  TMDB ──► GET %s | params: %s", path, safe_params)

    response = httpx.get(
        url,
        headers=_HEADERS,
        params=safe_params,
        timeout=10.0,   # seconds — fail fast rather than hanging the agent loop
    )
    response.raise_for_status()
    data = response.json()

    # Log the raw response summary — not the full body (can be large) but enough to
    # confirm the API returned data. `total_results` is TMDB's own pagination count;
    # `results` is the current page. For detail endpoints there is no `results` key.
    result_count = len(data.get("results", [data]))  # detail endpoint returns a single dict
    logger.info(
        "  TMDB ◄── %s %s | total_results: %s | page_results: %d",
        response.status_code,
        response.reason_phrase,
        data.get("total_results", "n/a"),
        result_count,
    )

    return data


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

@mcp.tool()
def get_all_content() -> list:
    """Fetch the current popular movies from TMDB as the content catalogue.

    Returns up to 20 movies from TMDB's /movie/popular endpoint —
    replacing the static in-memory CONTENT_DB from the mock implementation.
    Claude calls this first to get candidate content before scoring.
    """
    logger.info("TOOL get_all_content | called with no filters")

    data = _get("/movie/popular", {"language": "en-US", "page": 1})

    # data["results"] is a list of TMDB movie dicts.
    # We normalise each one to our internal schema before returning.
    results = [_normalize(m) for m in data.get("results", [])]

    # Log the first 3 titles so you can confirm the right movies came back
    # without printing the full list (20 items × multiple fields = noisy).
    preview = [r["title"] for r in results[:3]]
    logger.info(
        "TOOL get_all_content | returning %d movies | first 3: %s",
        len(results),
        preview,
    )

    return results


@mcp.tool()
def search_content(genre: str = "", max_duration: int = 0, language: str = "en") -> list:
    """Search TMDB for movies matching genre, duration, and language filters.

    Uses TMDB's /discover/movie endpoint which supports server-side filtering —
    more efficient than fetching everything and filtering in Python (same idea
    as pushing WHERE clauses into SQL rather than filtering in application code).

    Args:
        genre:        Genre name string e.g. "Sci-Fi", "Action", "Drama".
                      Matched case-insensitively against _GENRE_MAP.
        max_duration: Maximum runtime in minutes. 0 means no limit.
                      TMDB filter: with_runtime.lte
        language:     ISO 639-1 language code e.g. "en", "ko", "ja".
                      TMDB filter: with_original_language
    """
    logger.info(
        "TOOL search_content | genre=%r  max_duration=%d  language=%r",
        genre, max_duration, language,
    )

    params = {
        "language": "en-US",    # response language (titles, overviews)
        "sort_by": "popularity.desc",
        "page": 1,
    }

    # Only add filters to the request if values were actually provided.
    # Sending genre_id=None or runtime.lte=0 would break the TMDB query.
    if genre:
        genre_id = _GENRE_MAP.get(genre.lower())
        if genre_id:
            params["with_genres"] = genre_id
            logger.info("  genre %r resolved to TMDB genre_id=%d", genre, genre_id)
        else:
            logger.warning("  genre %r not found in _GENRE_MAP — no genre filter applied", genre)

    if max_duration > 0:
        # TMDB discover filter: only return movies with runtime ≤ max_duration
        params["with_runtime.lte"] = max_duration

    if language and language != "en":
        # Filter by original language — useful for Korean, Japanese content etc.
        params["with_original_language"] = language

    data = _get("/discover/movie", params)
    results = [_normalize(m) for m in data.get("results", [])]

    preview = [r["title"] for r in results[:3]]
    logger.info(
        "TOOL search_content | returning %d movies | first 3: %s",
        len(results),
        preview,
    )

    return results


@mcp.tool()
def get_content_detail(content_id: str) -> dict:
    """Fetch full details for a single movie by its TMDB ID.

    The list endpoints (popular, discover) do not include runtime — only the
    detail endpoint does. Claude should call this when it needs duration_minutes
    to score a candidate against the viewer's preferred_duration_minutes.

    Args:
        content_id: TMDB movie ID as a string e.g. "550" for Fight Club.
    """
    logger.info("TOOL get_content_detail | content_id=%r", content_id)

    # /movie/{id} returns the full movie object including runtime, budget,
    # tagline, production companies — much richer than the list endpoints.
    data = _get(f"/movie/{content_id}")
    result = _normalize(data)

    logger.info(
        "TOOL get_content_detail | returning: title=%r  genre=%r  duration=%d min  rating=%s",
        result.get("title"),
        result.get("genre"),
        result.get("duration_minutes", 0),
        result.get("rating"),
    )

    return result


# @mcp.resource() exposes data by URI — read-only, not callable like a tool.
# Think of it as a GET endpoint or Azure Blob Storage URI; the AI can read
# it but cannot trigger side effects through it.
@mcp.resource("content://{content_id}")
def get_content_by_id(content_id: str) -> dict:
    """Get a specific content item by TMDB ID via the resource protocol."""
    return get_content_detail(content_id)


if __name__ == "__main__":
    # mcp.run() starts the stdio transport loop — reads MCP messages from stdin,
    # dispatches to the registered tools/resources, writes responses to stdout.
    # Claude Code SDK spawns this process and keeps the pipe open for the
    # lifetime of the agent session.
    mcp.run()
