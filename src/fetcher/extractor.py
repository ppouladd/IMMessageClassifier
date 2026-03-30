"""Extract URLs from message body text."""

import re

_URL_PATTERN = re.compile(
    r'https?://[^\s<>"\')\]]+',
    re.IGNORECASE,
)


def extract_urls(text: str) -> list[str]:
    """Return all http/https URLs found in the given text."""
    return _URL_PATTERN.findall(text)
