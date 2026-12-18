from typing import Any, Literal, Optional
from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=3000)
    session_id: str = Field(default="default", min_length=1, max_length=100)
    top_k: int = Field(default=5, ge=1, le=15)
    category: Optional[str] = Field(default=None, max_length=50)


class SourceCitation(BaseModel):
    source_id: int
    source_name: str
    section_path: str
    category: str
    score: float


class ChatResponse(BaseModel):
    message_id: int
    session_id: str
    answer: str
    sources: list[SourceCitation] = []
    suggestions: list[str] = []
    confidence: float = 0.0
    escalated: bool = False
    cached: bool = False
    provider_used: str = ""
    fallback_used: bool = False
    rewritten_query: Optional[str] = None
    latency_ms: int = 0


class FeedbackRequest(BaseModel):
    message_id: int = Field(..., ge=1)
    feedback: Literal[1, -1]


class IngestTextRequest(BaseModel):
    title: str = Field(..., min_length=2, max_length=200)
    content: str = Field(..., min_length=20, max_length=500_000)
    category: str = Field(default="support", min_length=2, max_length=50)


class IngestUrlRequest(BaseModel):
    url: str = Field(..., min_length=10, max_length=2000)
    category: str = Field(default="support", min_length=2, max_length=50)


class IngestResponse(BaseModel):
    source_id: int
    source_name: str
    source_type: str
    category: str
    chunks: int
    chars: int
    replaced: bool = False


class SessionRenameRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=100)


class GapResolveRequest(BaseModel):
    resolved: bool = True
