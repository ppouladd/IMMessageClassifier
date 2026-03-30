"""SQLite-backed cache for fetched URL content.

Avoids re-fetching the same URL across runs and keeps costs down.
"""

import hashlib
import sqlite3
from datetime import datetime
from pathlib import Path

from src.models import FetchedContent

_SCHEMA = """
CREATE TABLE IF NOT EXISTS url_cache (
    url_hash    TEXT PRIMARY KEY,
    url         TEXT NOT NULL,
    title       TEXT,
    text        TEXT,
    status_code INTEGER NOT NULL,
    error       TEXT,
    fetched_at  TEXT NOT NULL
);
"""


class URLCache:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path)
        self._conn.execute(_SCHEMA)
        self._conn.commit()

    def get(self, url: str) -> FetchedContent | None:
        h = _hash(url)
        row = self._conn.execute(
            "SELECT url, title, text, status_code, error, fetched_at FROM url_cache WHERE url_hash = ?",
            (h,),
        ).fetchone()
        if row is None:
            return None
        url_, title, text, status_code, error, fetched_at = row
        return FetchedContent(
            url=url_,
            title=title,
            text=text,
            status_code=status_code,
            error=error,
            fetched_at=datetime.fromisoformat(fetched_at),
        )

    def set(self, content: FetchedContent) -> None:
        h = _hash(content.url)
        self._conn.execute(
            """INSERT OR REPLACE INTO url_cache
               (url_hash, url, title, text, status_code, error, fetched_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (h, content.url, content.title, content.text,
             content.status_code, content.error, content.fetched_at.isoformat()),
        )
        self._conn.commit()

    def diagnose_bad_twitter(self) -> list[dict]:
        """Return entries that would be deleted by delete_bad_twitter, with reasons."""
        rows = self._conn.execute(
            """SELECT url, status_code, LENGTH(text) as text_len,
               text IS NULL                                          as is_null,
               status_code != 200                                    as bad_status,
               text LIKE '%JavaScript is not available%'             as js_error,
               (LENGTH(text) < 800 AND text LIKE '%Sign in to X%')  as signin_x,
               (LENGTH(text) < 800 AND text LIKE '%Log in to X%')   as login_x
               FROM url_cache
               WHERE (url LIKE '%twitter.com%' OR url LIKE '%x.com%' OR url LIKE '%t.co%')
               AND (
                   text IS NULL
                   OR status_code != 200
                   OR text LIKE '%JavaScript is not available%'
               )"""
        ).fetchall()
        results = []
        for url, status_code, text_len, is_null, bad_status, js_error, signin_x, login_x in rows:
            reasons = []
            if is_null:      reasons.append("text=NULL")
            if bad_status:   reasons.append(f"status={status_code}")
            if js_error:     reasons.append("js-disabled-page")
            if signin_x:     reasons.append("sign-in-wall(X)")
            if login_x:      reasons.append("login-wall(X)")
            results.append({"url": url, "text_len": text_len, "reasons": reasons})
        return results

    def delete_bad_twitter(self) -> int:
        """Delete failed or low-quality Twitter/X cache entries so they are re-fetched."""
        cursor = self._conn.execute(
            """DELETE FROM url_cache
               WHERE (url LIKE '%twitter.com%' OR url LIKE '%x.com%' OR url LIKE '%t.co%')
               AND (
                   text IS NULL
                   OR status_code != 200
                   OR text LIKE '%JavaScript is not available%'
               )"""
        )
        self._conn.commit()
        return cursor.rowcount

    def close(self) -> None:
        self._conn.close()


def _hash(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()
