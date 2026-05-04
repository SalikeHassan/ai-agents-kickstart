from pydantic import BaseModel
from typing import List

class RecommendedContent(BaseModel):
    content_id: str
    title: str
    genre: str
    duration_minutes: int
    match_score: float
    reason: str

class RecommendationResult(BaseModel):
    viewer_id: str
    recommendations: List[RecommendedContent]
    total_cost_usd: float = 0.0
    message: str = ""