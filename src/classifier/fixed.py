"""Fixed top-level + dynamic sub-bucket classifier.

Uses Claude to:
1. Assign each message to one of the fixed top-level buckets.
2. Assign or propose a sub-bucket within that top-level.
"""

import json
import re
from dataclasses import dataclass
from datetime import datetime

import anthropic

from src.classifier.taxonomy import Taxonomy
from src.models import Classification, FetchedContent, Message, TOP_LEVEL_BUCKETS

_MODEL = "claude-sonnet-4-6"

# Pricing per million tokens — update if you change _MODEL
# Haiku:  $0.80 input / $4.00 output
# Sonnet: $3.00 input / $15.00 output
_COST_INPUT_PER_M  = 3.00
_COST_OUTPUT_PER_M = 15.00


@dataclass
class UsageStats:
    input_tokens: int = 0
    output_tokens: int = 0
    calls: int = 0

    @property
    def estimated_cost(self) -> float:
        return (
            self.input_tokens  / 1_000_000 * _COST_INPUT_PER_M +
            self.output_tokens / 1_000_000 * _COST_OUTPUT_PER_M
        )

    def summary(self) -> str:
        return (
            f"{self.calls} calls | "
            f"{self.input_tokens:,} in + {self.output_tokens:,} out tokens | "
            f"~${self.estimated_cost:.4f}"
        )


class FixedClassifier:
    def __init__(self, taxonomy: Taxonomy, api_key: str):
        self._taxonomy = taxonomy
        self._client = anthropic.AsyncAnthropic(api_key=api_key)
        self.usage = UsageStats()

    async def classify(
        self,
        message: Message,
        fetched: list[FetchedContent],
        verbose: bool = False,
    ) -> tuple:
        prompt = _build_prompt(message, fetched, self._taxonomy)

        if verbose:
            fetch_summary = []
            for fc in fetched:
                if fc.error:
                    fetch_summary.append(f"  FAIL {fc.url[:80]} → {fc.error[:60]}")
                else:
                    fetch_summary.append(f"  OK   {fc.url[:80]} ({len(fc.text or '')} chars)")
            if fetch_summary:
                print("\n[fetch results]")
                print("\n".join(fetch_summary))
            else:
                print("\n[no URLs in message]")

        response = await self._client.messages.create(
            model=_MODEL,
            max_tokens=256,
            messages=[{"role": "user", "content": prompt}],
        )

        self.usage.input_tokens  += response.usage.input_tokens
        self.usage.output_tokens += response.usage.output_tokens
        self.usage.calls         += 1

        raw = response.content[0].text.strip()

        if verbose:
            print(f"[llm raw response]\n{raw}\n")

        result = _parse_response(raw, message.id)
        self._taxonomy.ensure_sub_bucket(result.top_level, result.sub_bucket)
        return result, response.usage.input_tokens, response.usage.output_tokens

    async def close(self):
        await self._client.close()


_HINTS_PATH = None  # set by CLI at startup


def set_hints_path(path) -> None:
    global _HINTS_PATH
    _HINTS_PATH = path


def _load_hints() -> str | None:
    if _HINTS_PATH and _HINTS_PATH.exists():
        text = _HINTS_PATH.read_text().strip()
        return text if text else None
    return None


def _build_prompt(
    message: Message,
    fetched: list[FetchedContent],
    taxonomy: Taxonomy,
) -> str:
    top_levels = ", ".join(TOP_LEVEL_BUCKETS)

    url_sections = []
    for fc in fetched:
        if fc.error:
            url_sections.append(f"URL: {fc.url}\n(failed to fetch: {fc.error})")
        else:
            url_sections.append(
                f"URL: {fc.url}\nTitle: {fc.title or 'N/A'}\nContent excerpt:\n{fc.text or 'N/A'}"
            )
    urls_block = "\n\n---\n\n".join(url_sections) if url_sections else "(no URLs)"

    existing_subs = taxonomy.summary()
    hints = _load_hints()
    hints_block = f"\nClassification guidance (follow these rules strictly):\n{hints}\n" if hints else ""

    return f"""You are classifying an iMessage into a topic taxonomy.

Fixed top-level buckets (pick exactly one): {top_levels}

Existing sub-buckets (reuse one if it fits, otherwise propose a new concise one):
{existing_subs}
{hints_block}
Message text:
{message.body}

Linked content:
{urls_block}

Respond with a JSON object only. No markdown, no code fences, no explanation — just the raw JSON:
{{
  "top_level": "<one of the fixed buckets>",
  "sub_bucket": "<existing or new sub-bucket name, title-cased, 1-4 words>",
  "confidence": <0.0 to 1.0>,
  "reasoning": "<one sentence>"
}}"""


def _parse_response(raw: str, message_id: str) -> Classification:
    """Parse LLM response, handling markdown fences if the model adds them."""
    try:
        text = _strip_fences(raw)
        data = json.loads(text)
        return Classification(
            message_id=message_id,
            top_level=data["top_level"],
            sub_bucket=data["sub_bucket"],
            confidence=float(data["confidence"]),
            reasoning=data["reasoning"],
            classified_at=datetime.now(),
        )
    except Exception as exc:
        return Classification(
            message_id=message_id,
            top_level="Technical",
            sub_bucket="Unclassified",
            confidence=0.0,
            reasoning=f"Parse error: {exc} — raw: {raw[:200]}",
            classified_at=datetime.now(),
        )


def _strip_fences(text: str) -> str:
    """Remove markdown code fences (```json ... ``` or ``` ... ```) if present."""
    text = text.strip()
    match = re.match(r"^```(?:json)?\s*([\s\S]*?)\s*```$", text)
    if match:
        return match.group(1).strip()
    return text
