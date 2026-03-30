"""Fully dynamic classifier — LLM determines both top-level and sub-buckets.

Placeholder for Phase 2. The taxonomy is seeded from scratch and grows
entirely from LLM suggestions, with periodic consolidation to prevent drift.
"""

from src.models import Classification, FetchedContent, Message


class DynamicClassifier:
    def classify(
        self,
        message: Message,
        fetched: list[FetchedContent],
    ) -> Classification:
        raise NotImplementedError("Dynamic classifier is planned for Phase 2")
