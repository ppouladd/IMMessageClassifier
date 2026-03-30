"""Core data models shared across the pipeline."""

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class Message:
    """A single iMessage extracted from an iMazing export."""
    id: str                          # Unique identifier (hash of content if no native ID)
    timestamp: datetime
    sender: str
    body: str
    is_from_me: bool
    conversation_id: str | None = None
    attachments: list[str] = field(default_factory=list)
    urls: list[str] = field(default_factory=list)       # Extracted after parsing
    content_excerpt: str | None = None                  # Titles + text from fetched URLs


@dataclass
class FetchedContent:
    """Content fetched from a URL."""
    url: str
    title: str | None
    text: str | None                 # Extracted readable text
    fetched_at: datetime
    status_code: int
    error: str | None = None


@dataclass
class Classification:
    """Result of classifying a single message."""
    message_id: str
    top_level: str                   # e.g. "Technical"
    sub_bucket: str                  # e.g. "AI Models"
    confidence: float                # 0.0 – 1.0
    reasoning: str
    classified_at: datetime = field(default_factory=datetime.now)


# Fixed top-level taxonomy buckets
TOP_LEVEL_BUCKETS = [
    "Technical",
    "Political",
    "Personal",
    "Finance",
    "Entertainment",
    "Science",
]
