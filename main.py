# Entry point for the FastAPI application.
# FastAPI is Python's equivalent of ASP.NET Core Web API — it handles routing,
# request validation, serialisation, and OpenAPI docs automatically.

import os
from fastapi import FastAPI, HTTPException
from dotenv import load_dotenv

# Pydantic models — equivalent to C# DTOs / record types with built-in validation
from models.recommendation_request import RecommendationRequest
from models.recommendation_result import RecommendationResult, RecommendedContent

# The orchestrator is our agent layer — it calls Claude and coordinates MCP tools
from agent.orchestrator import get_recommendations

# Reads key=value pairs from a .env file into environment variables.
# Equivalent to Azure App Configuration / Key Vault references in local dev.
load_dotenv()

# Create the FastAPI app — this is the ASGI application object uvicorn serves.
# The title and description power the auto-generated Swagger UI at /docs.
app = FastAPI(
    title="StreamIQ AI",
    description="Claude-powered content recommendation engine",
    version="1.0.0"
)


@app.get("/health")
async def health():
    # Simple liveness probe — equivalent to an Azure App Service health check endpoint.
    return {"status": "healthy", "service": "streamiq-ai"}


# response_model tells FastAPI to validate and serialise the return value
# against RecommendationResult — like applying [ProducesResponseType] in ASP.NET Core.
@app.post("/recommendations", response_model=RecommendationResult)
async def recommend(request: RecommendationRequest):
    # FastAPI automatically deserialises the JSON body into RecommendationRequest
    # and returns a 422 Unprocessable Entity if validation fails — no manual parsing needed.

    if not os.getenv("ANTHROPIC_API_KEY"):
        # Fail fast if the API key is missing — equivalent to throwing a
        # ConfigurationException before any work begins.
        raise HTTPException(
            status_code=500,
            detail="ANTHROPIC_API_KEY not configured"
        )

    # Hand off to the orchestrator — this is where the AI agent does its work.
    # `await` suspends this coroutine until the agent finishes, freeing the event
    # loop to handle other incoming requests in the meantime (non-blocking I/O).
    result = await get_recommendations(
        viewer_id=request.viewer_id,
        display_name=request.display_name,
        preferences=request.preferences.model_dump(),   # Pydantic model → plain dict
        watch_history=[w.model_dump() for w in request.watch_history],
        prompt=request.prompt
    )

    # Convert each raw dict from the agent into a typed RecommendedContent model.
    # The `if isinstance(item, dict)` guard skips any malformed items safely.
    recommendations = [
        RecommendedContent(**item)
        for item in result.get("recommendations", [])
        if isinstance(item, dict)
    ]

    return RecommendationResult(
        viewer_id=result["viewer_id"],
        recommendations=recommendations,
        total_cost_usd=result.get("total_cost_usd", 0.0),
        message=result.get("message", "")
    )
