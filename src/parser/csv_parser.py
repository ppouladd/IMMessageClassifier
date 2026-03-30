"""Parse iMazing CSV exports into Message objects.

iMazing CSV columns (as of export format observed):
  Chat Session, Message Date, Delivered Date, Read Date, Edited Date,
  Deleted Date, Service, Type, Sender ID, Sender Name, Status,
  Replying to, Subject, Text, Reactions, Attachment, Attachment type

Deduplication: source is a self-conversation (user bookmarks links by
messaging themselves). Every message may appear as both Outgoing and Incoming.
Both directions are read; true duplicates are collapsed by hashing
timestamp + body, so no messages are lost. Rows with empty Text and no
Attachment are also skipped.
"""

import csv
import hashlib
from datetime import datetime
from pathlib import Path

from src.models import Message

_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def parse_csv(path: Path) -> list[Message]:
    """Parse an iMazing CSV export and return deduplicated outgoing messages."""
    messages: list[Message] = []
    seen_ids: set[str] = set()

    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        for row in reader:

            body = row.get("Text", "").strip()
            attachment = row.get("Attachment", "").strip()

            # Skip empty messages
            if not body and not attachment:
                continue

            timestamp = _parse_date(row.get("Message Date", ""))
            if timestamp is None:
                continue

            msg_type = row.get("Type", "").strip()
            is_from_me = msg_type == "Outgoing"
            conversation_id = row.get("Chat Session", "").strip() or None
            sender = row.get("Sender Name", "").strip() or ("Me" if is_from_me else "Unknown")

            msg_id = _make_id(timestamp, body, conversation_id)
            if msg_id in seen_ids:
                continue
            seen_ids.add(msg_id)

            messages.append(
                Message(
                    id=msg_id,
                    timestamp=timestamp,
                    sender=sender,
                    body=body,
                    is_from_me=is_from_me,
                    conversation_id=conversation_id,
                    attachments=[attachment] if attachment else [],
                    urls=[],  # populated later by extractor
                )
            )

    return messages


def _parse_date(value: str) -> datetime | None:
    value = value.strip()
    if not value:
        return None
    try:
        return datetime.strptime(value, _DATE_FORMAT)
    except ValueError:
        return None


def _make_id(timestamp: datetime, body: str, conversation_id: str | None) -> str:
    raw = f"{conversation_id}|{timestamp.isoformat()}|{body}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]
