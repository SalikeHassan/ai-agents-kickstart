from pydantic import BaseModel
from typing import List

class ViewerPreferences(BaseModel):
    favourite_genres : List[str] = []
    preferred_duration_minutes: int = 120
    language_preference: str = "en"
    
class WatchedContent(BaseModel):
    content_id : str
    title: str
    genre: str

class RecommendationRequest(BaseModel):
    viewer_id: str
    display_name: str
    preferences: ViewerPreferences
    watch_history: List[WatchedContent]
    prompt: str
