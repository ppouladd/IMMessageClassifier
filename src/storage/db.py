"""SQLite storage for classified messages."""

import json
import sqlite3
from pathlib import Path

from src.models import Classification, Message

_SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id              TEXT PRIMARY KEY,
    timestamp       TEXT NOT NULL,
    sender          TEXT NOT NULL,
    body            TEXT NOT NULL,
    is_from_me      INTEGER NOT NULL,
    conversation_id TEXT,
    urls            TEXT,            -- JSON array
    content_excerpt TEXT             -- Titles + text snippets from fetched URLs
);

CREATE TABLE IF NOT EXISTS classifications (
    message_id      TEXT PRIMARY KEY,
    top_level       TEXT NOT NULL,
    sub_bucket      TEXT NOT NULL,
    confidence      REAL NOT NULL,
    reasoning       TEXT,
    classified_at   TEXT NOT NULL,
    FOREIGN KEY (message_id) REFERENCES messages(id)
);
"""

_MIGRATION = """
ALTER TABLE messages ADD COLUMN content_excerpt TEXT;
"""


class MessageDB:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path)
        self._conn.executescript(_SCHEMA)
        self._migrate()
        self._conn.commit()

    def _migrate(self) -> None:
        """Add content_excerpt column to existing databases that predate it."""
        cols = {row[1] for row in self._conn.execute("PRAGMA table_info(messages)")}
        if "content_excerpt" not in cols:
            self._conn.execute("ALTER TABLE messages ADD COLUMN content_excerpt TEXT")
            self._conn.commit()

    def upsert_message(self, msg: Message) -> None:
        self._conn.execute(
            """INSERT OR REPLACE INTO messages
               (id, timestamp, sender, body, is_from_me, conversation_id, urls, content_excerpt)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                msg.id,
                msg.timestamp.isoformat(),
                msg.sender,
                msg.body,
                int(msg.is_from_me),
                msg.conversation_id,
                json.dumps(msg.urls),
                msg.content_excerpt,
            ),
        )
        self._conn.commit()

    def upsert_content_excerpt(self, message_id: str, excerpt: str) -> None:
        """Update just the content_excerpt for an existing message (used by backfill)."""
        self._conn.execute(
            "UPDATE messages SET content_excerpt = ? WHERE id = ?",
            (excerpt, message_id),
        )
        self._conn.commit()

    def messages_missing_excerpt(self) -> list[dict]:
        """Return messages that have URLs but no content_excerpt yet."""
        rows = self._conn.execute(
            """SELECT id, urls FROM messages
               WHERE (content_excerpt IS NULL OR content_excerpt = '')
               AND urls IS NOT NULL AND urls != '[]'"""
        ).fetchall()
        return [{"id": r[0], "urls": json.loads(r[1])} for r in rows]

    def upsert_classification(self, c: Classification) -> None:
        self._conn.execute(
            """INSERT OR REPLACE INTO classifications
               (message_id, top_level, sub_bucket, confidence, reasoning, classified_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                c.message_id,
                c.top_level,
                c.sub_bucket,
                c.confidence,
                c.reasoning,
                c.classified_at.isoformat(),
            ),
        )
        self._conn.commit()

    def messages_in_sub_bucket(
        self, top_level: str | None = None, sub_bucket: str | None = None
    ) -> list[dict]:
        """Return full message rows for reclassification, optionally filtered by bucket."""
        if top_level and sub_bucket:
            rows = self._conn.execute(
                """SELECT m.id, m.timestamp, m.body, m.urls, m.content_excerpt
                   FROM messages m JOIN classifications c ON m.id = c.message_id
                   WHERE c.top_level = ? AND c.sub_bucket = ?
                   ORDER BY m.timestamp""",
                (top_level, sub_bucket),
            ).fetchall()
        elif top_level:
            rows = self._conn.execute(
                """SELECT m.id, m.timestamp, m.body, m.urls, m.content_excerpt
                   FROM messages m JOIN classifications c ON m.id = c.message_id
                   WHERE c.top_level = ?
                   ORDER BY m.timestamp""",
                (top_level,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """SELECT m.id, m.timestamp, m.body, m.urls, m.content_excerpt
                   FROM messages m JOIN classifications c ON m.id = c.message_id
                   ORDER BY m.timestamp""",
            ).fetchall()
        return [
            {
                "id": r[0], "timestamp": r[1], "body": r[2],
                "urls": json.loads(r[3]) if r[3] else [],
                "content_excerpt": r[4],
            }
            for r in rows
        ]

    def get_classification(self, message_id: str) -> dict | None:
        row = self._conn.execute(
            "SELECT top_level, sub_bucket FROM classifications WHERE message_id = ?",
            (message_id,),
        ).fetchone()
        return {"top_level": row[0], "sub_bucket": row[1]} if row else None

    def delete_classification(self, message_id: str) -> None:
        self._conn.execute(
            "DELETE FROM classifications WHERE message_id = ?", (message_id,)
        )
        self._conn.commit()

    def is_classified(self, message_id: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM classifications WHERE message_id = ?", (message_id,)
        ).fetchone()
        return row is not None

    def stats(self) -> dict:
        rows = self._conn.execute(
            "SELECT top_level, sub_bucket, COUNT(*) FROM classifications "
            "GROUP BY top_level, sub_bucket ORDER BY top_level, sub_bucket"
        ).fetchall()
        result: dict[str, dict[str, int]] = {}
        for top, sub, count in rows:
            result.setdefault(top, {})[sub] = count
        return result

    def messages_in_bucket(
        self, top_level: str, sub_bucket: str | None = None
    ) -> list[dict]:
        """Return messages for a top-level bucket, optionally filtered by sub-bucket."""
        if sub_bucket:
            rows = self._conn.execute(
                """SELECT m.id, m.timestamp, m.body, m.urls, m.content_excerpt,
                          c.top_level, c.sub_bucket, c.confidence, c.reasoning
                   FROM messages m JOIN classifications c ON m.id = c.message_id
                   WHERE c.top_level = ? AND c.sub_bucket = ?
                   ORDER BY m.timestamp DESC""",
                (top_level, sub_bucket),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """SELECT m.id, m.timestamp, m.body, m.urls, m.content_excerpt,
                          c.top_level, c.sub_bucket, c.confidence, c.reasoning
                   FROM messages m JOIN classifications c ON m.id = c.message_id
                   WHERE c.top_level = ?
                   ORDER BY m.timestamp DESC""",
                (top_level,),
            ).fetchall()
        return [_row_to_dict(r) for r in rows]

    def find_preceded_by_keyword(self, keyword: str) -> list[dict]:
        """Find messages containing keyword and return each paired with the message before it."""
        pattern = f"%{keyword}%"
        rows = self._conn.execute(
            """
            WITH ordered AS (
                SELECT
                    m.id, m.timestamp, m.body, m.urls, m.content_excerpt,
                    LAG(m.id)        OVER (ORDER BY m.timestamp) AS prev_id,
                    LAG(m.timestamp) OVER (ORDER BY m.timestamp) AS prev_timestamp,
                    LAG(m.body)      OVER (ORDER BY m.timestamp) AS prev_body,
                    LAG(m.urls)      OVER (ORDER BY m.timestamp) AS prev_urls
                FROM messages m
            )
            SELECT
                o.id, o.timestamp, o.body, o.urls, o.content_excerpt,
                o.prev_id, o.prev_timestamp, o.prev_body, o.prev_urls,
                c.top_level, c.sub_bucket, c.confidence, c.reasoning,
                cp.top_level, cp.sub_bucket
            FROM ordered o
            LEFT JOIN classifications c  ON o.id      = c.message_id
            LEFT JOIN classifications cp ON o.prev_id = cp.message_id
            WHERE o.body LIKE ?
            ORDER BY o.timestamp
            """,
            (pattern,),
        ).fetchall()

        results = []
        for r in rows:
            (msg_id, ts, body, urls, excerpt,
             prev_id, prev_ts, prev_body, prev_urls,
             top, sub, conf, reasoning,
             prev_top, prev_sub) = r
            results.append({
                "trigger": {
                    "id": msg_id, "timestamp": ts, "body": body,
                    "urls": json.loads(urls) if urls else [],
                    "top_level": top, "sub_bucket": sub,
                    "confidence": conf, "reasoning": reasoning,
                },
                "preceding": {
                    "id": prev_id, "timestamp": prev_ts, "body": prev_body,
                    "urls": json.loads(prev_urls) if prev_urls else [],
                    "top_level": prev_top, "sub_bucket": prev_sub,
                } if prev_id else None,
            })
        return results

    def search(self, keyword: str) -> list[dict]:
        """Search across message body, reasoning, and fetched URL content."""
        pattern = f"%{keyword}%"
        rows = self._conn.execute(
            """SELECT m.id, m.timestamp, m.body, m.urls, m.content_excerpt,
                      c.top_level, c.sub_bucket, c.confidence, c.reasoning
               FROM messages m JOIN classifications c ON m.id = c.message_id
               WHERE m.body LIKE ?
                  OR c.reasoning LIKE ?
                  OR m.content_excerpt LIKE ?
               ORDER BY m.timestamp DESC""",
            (pattern, pattern, pattern),
        ).fetchall()
        return [_row_to_dict(r) for r in rows]

    def close(self) -> None:
        self._conn.close()


def _row_to_dict(row: tuple) -> dict:
    msg_id, timestamp, body, urls_json, content_excerpt, top_level, sub_bucket, confidence, reasoning = row
    return {
        "id": msg_id,
        "timestamp": timestamp,
        "body": body,
        "urls": json.loads(urls_json) if urls_json else [],
        "content_excerpt": content_excerpt,
        "top_level": top_level,
        "sub_bucket": sub_bucket,
        "confidence": confidence,
        "reasoning": reasoning,
    }
