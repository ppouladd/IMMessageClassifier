# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
# Install (use a virtualenv)
pip install -e ".[dev]"

# Run classifier
classify run path/to/export.csv              # fixed mode (default)
classify run path/to/export.csv --dry-run    # parse + fetch URLs, skip LLM
classify run path/to/export.csv --max-cost 1.00  # stop at $1.00 spend
classify run path/to/export.csv --limit 50   # process first 50 only
classify run path/to/export.csv --mode dynamic

# View results
classify stats
classify taxonomy
```

Requires `ANTHROPIC_API_KEY` in `.env` (see `.env.example`).

## Architecture

**Pipeline**: CSV export → parse → extract URLs → fetch+cache URL content → LLM classify → SQLite storage

```
src/
  models.py          # Core dataclasses: Message, FetchedContent, Classification
  cli.py             # Click CLI: run / stats / taxonomy commands
  parser/
    csv_parser.py    # iMazing CSV → list[Message]  ← column mapping TODO
  fetcher/
    extractor.py     # Regex URL extraction from message body
    fetcher.py       # Async httpx fetcher, best-effort HTML→text extraction
    cache.py         # SQLite URL content cache (avoids re-fetching)
  classifier/
    taxonomy.py      # Nested taxonomy: fixed top-level, dynamic sub-buckets, JSON-backed
    fixed.py         # FixedClassifier: Claude Haiku, structured JSON response
    dynamic.py       # DynamicClassifier: Phase 2, not yet implemented
  storage/
    db.py            # SQLite: messages + classifications tables
data/                # Created at runtime, gitignored
  cache.db           # Fetched URL content cache
  messages.db        # Classified messages
  taxonomy.json      # Persisted taxonomy tree
```

## Key Design Points

- **Incremental processing**: `db.is_classified(id)` skips already-processed messages — safe to re-run
- **Caching**: URL content cached by SHA-256 of URL; critical for cost/speed
- **Taxonomy**: `data/taxonomy.json` is the source of truth; `Taxonomy.ensure_sub_bucket()` adds new sub-buckets and saves immediately
- **Fixed top-level buckets**: defined in `src/models.py:TOP_LEVEL_BUCKETS` — `[Technical, Political, Personal, Finance, Entertainment, Science]`
- **CSV parser**: column mapping in `src/parser/csv_parser.py` is a TODO until a real iMazing export sample is available
- **Deduplication**: source is a self-conversation (user bookmarks links by messaging themselves); every message appears as both outgoing and incoming — parser keeps only outgoing (`is_from_me = True`)
- **LLM model**: `claude-haiku-4-5-20251001` for classification (cheap/fast); upgrade to Sonnet for taxonomy consolidation pass
