"""Manages the nested taxonomy of classification buckets.

Top-level buckets are fixed. Sub-buckets are created dynamically by the LLM
and persisted to disk. A consolidation pass can merge semantically similar ones.
"""

import json
from pathlib import Path

from src.models import TOP_LEVEL_BUCKETS


class Taxonomy:
    """
    In-memory taxonomy backed by a JSON file.

    Structure:
    {
        "Technical": ["AI Models", "Agentic", "Cybersecurity", ...],
        "Political":  ["US Elections", "Foreign Policy", ...],
        ...
    }
    """

    def __init__(self, path: Path):
        self._path = path
        self._data: dict[str, list[str]] = self._load()

    def _load(self) -> dict[str, list[str]]:
        if self._path.exists():
            return json.loads(self._path.read_text())
        # Seed with empty sub-bucket lists for each top-level bucket
        return {bucket: [] for bucket in TOP_LEVEL_BUCKETS}

    def save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps(self._data, indent=2))

    def top_levels(self) -> list[str]:
        return TOP_LEVEL_BUCKETS

    def sub_buckets(self, top_level: str) -> list[str]:
        return self._data.get(top_level, [])

    def ensure_sub_bucket(self, top_level: str, sub_bucket: str) -> None:
        """Add a sub-bucket if it doesn't already exist."""
        if top_level not in self._data:
            self._data[top_level] = []
        normalized = sub_bucket.strip().title()
        if normalized not in self._data[top_level]:
            self._data[top_level].append(normalized)
            self.save()

    def all_sub_buckets_for(self, top_level: str) -> list[str]:
        return self._data.get(top_level, [])

    def summary(self) -> str:
        lines = []
        for top, subs in self._data.items():
            lines.append(f"  {top}: {', '.join(subs) if subs else '(empty)'}")
        return "\n".join(lines)
