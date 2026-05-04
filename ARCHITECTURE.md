# StreamIQ AI — Architecture Guide

> Written for someone with a strong Azure / microservices background who is new to Python, MCP, and AI agents.

---

## The Big Picture

StreamIQ AI is a **recommendation engine** where an AI model (Claude) does the reasoning, and a local tool server (MCP) provides the data. Instead of you writing the filtering logic, you describe the job in plain English and Claude figures out which tools to call and how to combine the results.

| Concept you know | Equivalent here |
|---|---|
| ASP.NET Core Web API | FastAPI (`main.py`) |
| C# DTO / record | Pydantic model (`models/`) |
| Azure Durable Functions orchestrator | `agent/orchestrator.py` |
| Azure Function / microservice endpoint | MCP tool (`@mcp.tool()`) |
| Service Bus / stdin transport | stdio pipe between orchestrator and MCP server |
| Service catalogue / what tools exist | `tools=[]` disables all built-in tools |
| Azure RBAC role assignment (auto-approve) | `allowed_tools` whitelist |
| Managed identity (no interactive login) | `permission_mode="bypassPermissions"` |
| Azure SDK client | `claude_agent_sdk.query()` |
| IAsyncEnumerable / Event Hub consumer | `async for response in query(...)` |

---

## Full Request Flow

```mermaid
sequenceDiagram
    participant Client as curl / Frontend
    participant API as FastAPI<br/>(main.py)
    participant Orch as Orchestrator<br/>(orchestrator.py)
    participant SDK as Claude Agent SDK
    participant Claude as Claude AI<br/>(Anthropic API)
    participant MCP as MCP Server<br/>(mcp_server.py)

    Client->>API: POST /recommendations<br/>{ viewer_id, preferences, prompt }
    API->>API: Validate request (Pydantic)
    API->>Orch: await get_recommendations(...)

    Note over Orch: Build system_prompt with<br/>viewer profile & output schema

    Orch->>SDK: query(prompt, ClaudeAgentOptions)
    SDK->>MCP: spawn as child process<br/>(python mcp_server.py via stdio)
    SDK->>Claude: Send system_prompt + user_prompt

    loop Agent turns (max 5)
        Claude->>SDK: ToolUseBlock: call get_all_content
        SDK->>MCP: Forward tool call via stdio pipe
        MCP->>SDK: Return CONTENT_DB list
        SDK->>Claude: ToolResultBlock: here is the catalogue
        Claude->>SDK: AssistantMessage: TextBlock with JSON array
    end

    SDK-->>Orch: Stream AssistantMessage / ResultMessage
    Orch->>Orch: _extract_json_array() — strip fences, parse JSON
    Orch-->>API: { viewer_id, recommendations, cost, message }

    API->>API: Map dicts → RecommendedContent models
    API-->>Client: 200 OK — RecommendationResult JSON
```

---

## Component Breakdown

### 1. `main.py` — The API Gateway

```
POST /recommendations
       │
       ▼
  Pydantic validation  ──► 422 if schema is wrong
       │
       ▼
  get_recommendations()   (async — non-blocking)
       │
       ▼
  Map result → response model
       │
       ▼
  200 OK
```

FastAPI handles all the HTTP plumbing — routing, JSON parsing, validation, Swagger docs at `/docs`. You just define Python functions and decorate them with `@app.post(...)`.

---

### 2. `agent/orchestrator.py` — The Agent Brain

This is where the AI session lives. There are two key ideas:

#### System Prompt vs User Prompt

| | Equivalent | Purpose |
|---|---|---|
| **System prompt** | App configuration / SLA | Defines Claude's role, the viewer's profile, and the exact JSON schema it must return |
| **User prompt** | The HTTP request body | The actual user question: "Recommend something like Inception" |

#### The Streaming Loop

Claude doesn't return one response — it streams a sequence of **message types**:

```
AssistantMessage
  └── TextBlock        ← plain text or the final JSON answer
  └── ToolUseBlock     ← Claude deciding to call a tool (e.g. get_all_content)
  └── ToolResultBlock  ← the tool's return value fed back to Claude

ResultMessage           ← final envelope: cost, usage, success/error status
SystemMessage           ← internal metadata (session start, etc.)
```

Think of it like reading messages off an Azure Event Hub — you process each event as it arrives rather than waiting for a batch.

#### Why `_extract_json_array()`?

Claude is instructed to return only a JSON array, but in practice it often wraps the output in markdown code fences:

````
```json
[ { "content_id": "3", ... } ]
```
````

`_extract_json_array()` handles three cases in order:
1. Strip fences → try `json.loads()` directly
2. If that fails → use regex to find a `[...]` block anywhere in the text

---

### 3. `agent/mcp_server.py` — The Tool Provider

MCP (Model Context Protocol) is an open standard that lets AI models call your functions in a structured way — like OpenAPI but for AI tools.

#### How it connects

```
orchestrator.py
    │
    │  ClaudeCodeOptions(mcp_servers={
    │      "streamiq-content": {
    │          "type": "stdio",
    │          "command": "python",
    │          "args": ["mcp_server.py"]
    │      }
    │  })
    │
    ▼
Claude Code SDK spawns:  python mcp_server.py
                                │
                         stdin/stdout pipe
                                │
                         FastMCP reads MCP messages,
                         dispatches to @mcp.tool() functions,
                         writes results back
```

No network port, no HTTP — the whole conversation happens through stdin/stdout pipes managed by the SDK.

#### Tool vs Resource

| Decorator | Equivalent | Behaviour |
|---|---|---|
| `@mcp.tool()` | Controller action / Azure Function | AI can **call** it to trigger work or fetch data |
| `@mcp.resource("content://{id}")` | Read-only GET endpoint / Blob URI | AI can **read** it by URI — no side effects |

#### Tool naming convention

When Claude Code registers an MCP server named `"streamiq-content"`, every tool gets a prefixed name:

```
mcp__streamiq-content__get_all_content
mcp__streamiq-content__search_content
```

This prefix must match exactly in `allowed_tools` — otherwise the tools are blocked.

---

### 4. `models/` — The Data Contracts

Pydantic models are Python's equivalent of C# record types or DTOs:

```python
class RecommendationRequest(BaseModel):
    viewer_id: str
    display_name: str
    preferences: ViewerPreferences
    watch_history: List[WatchedContent]
    prompt: str
```

FastAPI reads the incoming JSON body and validates it against this model automatically. Invalid requests get a `422 Unprocessable Entity` response with field-level error details — no manual parsing or `ModelState.IsValid` checks needed.

---

## Key Configuration Options Explained

`claude_agent_sdk` replaces the older `claude_code_sdk`. The options class was renamed from `ClaudeCodeOptions` to `ClaudeAgentOptions` and gained new fields.

```python
ClaudeAgentOptions(
    system_prompt=...,          # Role card — defines persona and output schema

    tools=[],                   # NEW in claude_agent_sdk.
                                # Controls which BUILT-IN tools (Bash, Read, Write, etc.)
                                # are available at all. [] = disable all built-ins so
                                # Claude can only use our MCP tools. Important for
                                # security — prevents Claude reading/writing server files.

    allowed_tools=[             # Auto-approval list — these tools run without prompts.
        "mcp__streamiq-content__get_all_content",   # Format: mcp__<server>__<tool>
        "mcp__streamiq-content__search_content",
    ],
    # Key distinction between tools and allowed_tools:
    #   tools=[]         → built-in tools are disabled entirely (don't exist)
    #   allowed_tools=[…] → these MCP tools execute automatically (no approval needed)

    mcp_servers={               # Service registry — tells the agent where to find tools.
        "streamiq-content": {
            "type": "stdio",    # Transport: spawn a process, use stdin/stdout pipes
            "command": _PYTHON, # Use the same venv Python so packages are available
            "args": [_MCP_SERVER_PATH],
        }
    },

    permission_mode="bypassPermissions",  # No interactive prompts — like managed identity.
                                          # Required when running inside a web server.

    max_turns=5,                # Max round-trips: Claude thinks → calls tool → reads result
                                # Prevents infinite loops if Claude keeps calling tools.

    cwd=...,                    # Working directory for the Claude agent subprocess
)
```

---

## Data Flow Diagram

```mermaid
flowchart TD
    A[HTTP POST /recommendations] --> B[FastAPI - main.py]
    B --> C{Pydantic\nvalidation}
    C -- invalid --> D[422 Unprocessable Entity]
    C -- valid --> E[orchestrator.get_recommendations]

    E --> F[Build system_prompt\nwith viewer profile]
    F --> G[claude_code_sdk.query]

    G --> H[Spawn MCP Server\npython mcp_server.py]
    G --> I[Send prompt to\nClaude API]

    I --> J{Claude decides\nwhat to do}
    J -- calls tool --> K[ToolUseBlock:\nget_all_content]
    K --> H
    H -- returns catalogue --> L[ToolResultBlock:\n10 content items]
    L --> J

    J -- has enough data --> M[AssistantMessage:\nTextBlock with JSON array]
    M --> N[_extract_json_array\nstrip fences, parse JSON]
    N --> O[ResultMessage:\ncost + status]
    O --> P[Return dict to FastAPI]
    P --> Q[Map to RecommendationResult]
    Q --> R[200 OK - JSON response]
```

---

## Folder Structure

```
streamiq-ai/
├── main.py                      # FastAPI app — routes and request/response handling
├── agent/
│   ├── orchestrator.py          # Agent session — builds prompts, streams responses
│   └── mcp_server.py            # MCP tool server — exposes content catalogue to Claude
├── models/
│   ├── recommendation_request.py  # Input DTO (viewer_id, preferences, watch_history)
│   └── recommendation_result.py   # Output DTO (recommendations, cost, message)
└── .env                           # ANTHROPIC_API_KEY (never commit this)
```

---

## Mental Model Summary

```
You write:
  • The API contract (Pydantic models)
  • The tool implementations (MCP server functions)
  • The instructions for the AI (system prompt)

Claude does:
  • Decides which tools to call
  • Interprets the tool results
  • Produces the final structured output

The SDK handles:
  • Spawning the MCP server process
  • Routing tool calls back and forth
  • Streaming the conversation to your code
```
