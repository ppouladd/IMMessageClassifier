"""Main CLI entry point.

Usage:
  classify run path/to/export.csv
  classify run path/to/export.csv --dry-run
  classify run path/to/export.csv --max-cost 1.00
  classify run path/to/export.csv --limit 20
  classify stats
  classify taxonomy
"""

import asyncio
import os
from pathlib import Path

import click
from dotenv import load_dotenv
from rich.console import Console
from rich.table import Table

load_dotenv()

DATA_DIR = Path("data")
CACHE_DB = DATA_DIR / "cache.db"
MESSAGES_DB = DATA_DIR / "messages.db"
TAXONOMY_FILE = DATA_DIR / "taxonomy.json"
HINTS_FILE = DATA_DIR / "hints.txt"

console = Console()


@click.group()
def main():
    """iMessage classifier — categorize messages by topic using LLM analysis."""


@main.command()
@click.argument("csv_path", type=click.Path(exists=True, path_type=Path))
@click.option("--mode", default="fixed", type=click.Choice(["fixed", "dynamic"]),
              help="Classification mode (default: fixed)")
@click.option("--limit", default=0, help="Process only N messages (0 = all)")
@click.option("--dry-run", is_flag=True,
              help="Parse and fetch URLs but skip LLM calls — shows what would be processed")
@click.option("--max-cost", default=0.0, type=float,
              help="Stop when estimated LLM cost exceeds this amount in USD (0 = no limit)")
@click.option("--verbose", is_flag=True,
              help="Print URL fetch results and raw LLM responses for debugging")
def run(csv_path: Path, mode: str, limit: int, dry_run: bool, max_cost: float, verbose: bool):
    """Parse CSV_PATH and classify all messages."""
    from src.parser.csv_parser import parse_csv
    from src.fetcher.cache import URLCache
    from src.fetcher.fetcher import ContentFetcher
    from src.fetcher.extractor import extract_urls
    from src.classifier.taxonomy import Taxonomy
    from src.classifier.fixed import FixedClassifier, set_hints_path
    from src.storage.db import MessageDB

    set_hints_path(HINTS_FILE)

    if dry_run:
        console.print("[yellow]DRY RUN — LLM calls will be skipped[/yellow]")

    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key and not dry_run:
        console.print("[red]ANTHROPIC_API_KEY not set in environment.[/red]")
        raise SystemExit(1)

    console.print(f"[bold]Parsing[/bold] {csv_path}…")
    messages = parse_csv(csv_path)
    if limit:
        messages = messages[:limit]
    console.print(f"Found [cyan]{len(messages)}[/cyan] outgoing messages.")

    cache = URLCache(CACHE_DB)
    fetcher = ContentFetcher(cache)
    taxonomy = Taxonomy(TAXONOMY_FILE)
    db = MessageDB(MESSAGES_DB)

    classifier = None
    if not dry_run:
        if mode == "fixed":
            classifier = FixedClassifier(taxonomy=taxonomy, api_key=api_key)
        else:
            from src.classifier.dynamic import DynamicClassifier
            classifier = DynamicClassifier()

    async def _run():
        skipped = 0
        dry_run_count = 0
        for i, msg in enumerate(messages, 1):
            if not dry_run and db.is_classified(msg.id):
                skipped += 1
                continue

            msg.urls = extract_urls(msg.body)
            fetched = await fetcher.fetch_many(msg.urls)
            msg.content_excerpt = _build_excerpt(fetched)

            if dry_run:
                dry_run_count += 1
                url_summary = f"{len(msg.urls)} URL(s)" if msg.urls else "no URLs"
                console.print(
                    f"[{i}/{len(messages)}] {msg.timestamp:%Y-%m-%d}  "
                    f"[dim]{url_summary}[/dim]  {msg.body[:80]!r}"
                )
                continue

            classification, in_tok, out_tok = await classifier.classify(msg, fetched, verbose=verbose)
            cost_so_far = classifier.usage.estimated_cost

            db.upsert_message(msg)
            db.upsert_classification(classification)

            console.print(
                f"[{i}/{len(messages)}] "
                f"[green]{classification.top_level}[/green] → "
                f"[yellow]{classification.sub_bucket}[/yellow]  "
                f"({classification.confidence:.0%})  "
                f"[dim]{in_tok}+{out_tok} tok | running ~${cost_so_far:.4f}[/dim]"
            )

            if classifier.usage.calls % 100 == 0:
                console.print(
                    f"\n[bold cyan]── 100-message checkpoint ──[/bold cyan]\n"
                    f"  Processed : {classifier.usage.calls:,} messages\n"
                    f"  Tokens    : {classifier.usage.input_tokens:,} in + {classifier.usage.output_tokens:,} out\n"
                    f"  Cost so far : [cyan]~${cost_so_far:.4f}[/cyan]\n"
                )

            if max_cost > 0 and cost_so_far >= max_cost:
                console.print(
                    f"[red]Cost cap ${max_cost:.2f} reached — stopping.[/red]"
                )
                break

        if skipped:
            console.print(f"[dim]Skipped {skipped} already-classified messages.[/dim]")

        return dry_run_count

    try:
        to_process = asyncio.run(_run())
    except KeyboardInterrupt:
        console.print("\n[yellow]Interrupted — progress saved.[/yellow]")
        if not dry_run and classifier:
            console.print(f"[bold]Usage so far:[/bold] {classifier.usage.summary()}")
        asyncio.run(fetcher.close_twitter())
        cache.close()
        db.close()
        return

    asyncio.run(fetcher.close_twitter())

    if dry_run:
        # Estimate cost: ~1,500 input + ~100 output tokens per message (Haiku)
        est_input  = to_process * 1_500
        est_output = to_process * 100
        est_cost   = est_input / 1_000_000 * 0.80 + est_output / 1_000_000 * 4.00
        console.print(
            f"\n[bold]Dry run summary:[/bold] {to_process} messages would be sent to LLM\n"
            f"  Estimated tokens : {est_input:,} input + {est_output:,} output\n"
            f"  Estimated cost   : [cyan]~${est_cost:.2f}[/cyan]  "
            f"[dim](based on Haiku $0.80/M in, $4.00/M out)[/dim]"
        )
    elif classifier:
        console.print(f"\n[bold]Usage:[/bold] {classifier.usage.summary()}")

    cache.close()
    db.close()
    console.print("[bold green]Done.[/bold green]")


@main.command()
def stats():
    """Show classification statistics."""
    from src.storage.db import MessageDB
    db = MessageDB(MESSAGES_DB)
    data = db.stats()
    db.close()

    if not data:
        console.print("No classifications yet. Run [bold]classify run[/bold] first.")
        return

    table = Table(title="Classification Summary")
    table.add_column("Top Level", style="green")
    table.add_column("Sub-Bucket", style="yellow")
    table.add_column("Count", justify="right")

    for top, subs in sorted(data.items()):
        for sub, count in sorted(subs.items()):
            table.add_row(top, sub, str(count))

    console.print(table)


@main.command()
def taxonomy():
    """Show the current taxonomy tree."""
    from src.classifier.taxonomy import Taxonomy
    t = Taxonomy(TAXONOMY_FILE)
    console.print("[bold]Current Taxonomy:[/bold]")
    console.print(t.summary())


@main.command()
def browse():
    """Interactive terminal browser — navigate taxonomy and read messages."""
    if not MESSAGES_DB.exists():
        console.print("No data yet. Run [bold]classify run[/bold] first.")
        return
    from src.viewer.browse import run_browser
    run_browser(MESSAGES_DB)


@main.command()
@click.argument("keyword")
@click.option("--top", default=None, help="Filter by top-level bucket")
@click.option("--no-open", is_flag=True, help="Generate HTML but do not open it in the browser")
def search(keyword: str, top: str | None, no_open: bool):
    """Search messages by keyword across body, reasoning and article content."""
    if not MESSAGES_DB.exists():
        console.print("No data yet. Run [bold]classify run[/bold] first.")
        return

    from src.storage.db import MessageDB
    db = MessageDB(MESSAGES_DB)
    results = db.search(keyword)
    db.close()

    if top:
        results = [r for r in results if r["top_level"].lower() == top.lower()]

    if not results:
        console.print(f"No messages found matching [bold]{keyword!r}[/bold].")
        return

    console.print(f"Found [cyan]{len(results)}[/cyan] results for [bold]{keyword!r}[/bold]")

    html_path = DATA_DIR / f"search_{keyword.lower().replace(' ', '_')}.html"
    _write_search_html(html_path, keyword, results)
    console.print(f"Results saved to [bold]{html_path}[/bold]")

    if not no_open:
        import subprocess
        subprocess.run(["open", str(html_path)])


@main.command()
@click.option("--top", default=None, help="Top-level bucket to target (default: all)")
@click.option("--sub", default=None, help="Sub-bucket to target (default: all)")
@click.option("--max-cost", default=0.0, type=float,
              help="Stop when estimated cost exceeds this amount in USD (0 = no limit)")
@click.option("--limit", default=0, help="Process only N messages (0 = all)")
def reclassify(top: str, sub: str, max_cost: float, limit: int):
    """Re-run classification on messages in a specific bucket (default: Technical/Unclassified)."""
    import csv
    import os
    from datetime import datetime as dt
    from src.fetcher.cache import URLCache
    from src.fetcher.fetcher import ContentFetcher
    from src.classifier.taxonomy import Taxonomy
    from src.classifier.fixed import FixedClassifier, set_hints_path
    from src.storage.db import MessageDB

    set_hints_path(HINTS_FILE)

    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        console.print("[red]ANTHROPIC_API_KEY not set.[/red]")
        raise SystemExit(1)

    db = MessageDB(MESSAGES_DB)
    rows = db.messages_in_sub_bucket(top, sub)
    if limit:
        rows = rows[:limit]
    if not rows:
        target = f"{top} → {sub}" if top or sub else "all messages"
        console.print(f"No messages found for [bold]{target}[/bold].")
        db.close()
        return

    target_label = (
        f"[green]{top}[/green] → [yellow]{sub}[/yellow]" if top and sub
        else f"[green]{top}[/green]" if top
        else "[bold]all messages[/bold]"
    )
    console.print(
        f"Reclassifying [cyan]{len(rows)}[/cyan] messages from "
        f"{target_label} using [bold]{_current_model()}[/bold]…"
    )

    # Prepare reclassification log file
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    log_path = DATA_DIR / f"reclassify_{dt.now().strftime('%Y%m%d_%H%M%S')}.csv"
    log_file = log_path.open("w", newline="", encoding="utf-8")
    log_writer = csv.writer(log_file)
    log_writer.writerow([
        "message_id", "timestamp", "body_preview",
        "orig_top_level", "orig_sub_bucket",
        "new_top_level", "new_sub_bucket", "new_confidence", "new_reasoning",
    ])

    cache = URLCache(CACHE_DB)
    fetcher = ContentFetcher(cache)
    taxonomy = Taxonomy(TAXONOMY_FILE)
    classifier = FixedClassifier(taxonomy=taxonomy, api_key=api_key)

    async def _run():
        for i, row in enumerate(rows, 1):
            from src.models import Message
            from datetime import datetime
            msg = Message(
                id=row["id"],
                timestamp=datetime.fromisoformat(row["timestamp"]),
                sender="Me",
                body=row["body"],
                is_from_me=True,
                urls=row["urls"],
                content_excerpt=row["content_excerpt"],
            )
            fetched = await fetcher.fetch_many(msg.urls)
            original = db.get_classification(msg.id)
            orig_top = original["top_level"] if original else "?"
            orig_sub = original["sub_bucket"] if original else "?"
            db.delete_classification(msg.id)
            classification, in_tok, out_tok = await classifier.classify(msg, fetched)
            db.upsert_classification(classification)
            cost_so_far = classifier.usage.estimated_cost

            # Write log row
            log_writer.writerow([
                msg.id,
                row["timestamp"][:19],
                msg.body[:120].replace("\n", " "),
                orig_top, orig_sub,
                classification.top_level, classification.sub_bucket,
                f"{classification.confidence:.2f}",
                classification.reasoning,
            ])
            log_file.flush()

            console.print(
                f"[{i}/{len(rows)}] "
                f"[dim]{orig_top} → {orig_sub}[/dim] ⟶  "
                f"[green]{classification.top_level}[/green] → "
                f"[yellow]{classification.sub_bucket}[/yellow]  "
                f"({classification.confidence:.0%})  "
                f"[dim]{in_tok}+{out_tok} tok | running ~${cost_so_far:.4f}[/dim]"
            )
            if max_cost > 0 and cost_so_far >= max_cost:
                console.print(f"[red]Cost cap ${max_cost:.2f} reached — stopping.[/red]")
                break

    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        console.print("\n[yellow]Interrupted — progress saved.[/yellow]")
    finally:
        log_file.close()

    asyncio.run(fetcher.close_twitter())
    console.print(f"\n[bold]Usage:[/bold] {classifier.usage.summary()}")
    console.print(f"[bold]Log:[/bold] {log_path}")
    cache.close()
    db.close()
    console.print("[bold green]Done.[/bold green]")


@main.command("taxonomy-add")
@click.option("--top", required=True, help="Top-level bucket")
@click.option("--sub", required=True, help="Sub-bucket name to add")
def taxonomy_add(top: str, sub: str):
    """Pre-seed a sub-bucket into the taxonomy so the LLM reuses it."""
    from src.classifier.taxonomy import Taxonomy
    from src.models import TOP_LEVEL_BUCKETS
    if top not in TOP_LEVEL_BUCKETS:
        console.print(f"[red]Unknown top-level bucket '{top}'. Valid: {', '.join(TOP_LEVEL_BUCKETS)}[/red]")
        return
    t = Taxonomy(TAXONOMY_FILE)
    t.ensure_sub_bucket(top, sub)
    console.print(f"Added [green]{top}[/green] → [yellow]{sub}[/yellow]")


@main.command()
def hints():
    """Show or edit the classification hints file (data/hints.txt)."""
    if HINTS_FILE.exists():
        console.print(f"[bold]Current hints ({HINTS_FILE}):[/bold]\n")
        console.print(HINTS_FILE.read_text())
    else:
        console.print(f"[dim]No hints file yet. Create {HINTS_FILE} with plain-English rules.[/dim]")
    console.print(f"\nEdit with:  [bold]open {HINTS_FILE}[/bold]  or any text editor.")


@main.command()
@click.argument("url")
def test_fetch(url: str):
    """Fetch a single URL with Playwright and print everything we get — for debugging."""
    from src.fetcher.twitter import TwitterFetcher

    async def _run():
        tf = TwitterFetcher()
        await tf.start()
        result = await tf.fetch(url)
        await tf.close()
        return result

    console.print(f"Fetching [bold]{url}[/bold] via Playwright…")
    result = asyncio.run(_run())
    console.print(f"\nstatus_code : {result.status_code}")
    console.print(f"error       : {result.error}")
    console.print(f"title       : {result.title}")
    console.print(f"text length : {len(result.text) if result.text else 0}")
    console.print(f"\ntext preview:\n{result.text[:500] if result.text else '(empty)'}")


@main.command()
@click.option("--clean", is_flag=True, help="Delete bad/stale Twitter cache entries before re-fetching.")
@click.option("--diagnose", is_flag=True, help="Show which cache entries would be deleted by --clean, then exit.")
def refetch_twitter(clean: bool, diagnose: bool):
    """Re-fetch Twitter/X URLs via Playwright and update the cache."""
    import json
    from src.fetcher.cache import URLCache
    from src.fetcher.fetcher import ContentFetcher, _domain, _is_good_cache
    from src.storage.db import MessageDB

    cache = URLCache(CACHE_DB)
    if diagnose:
        entries = cache.diagnose_bad_twitter()
        if not entries:
            console.print("No entries would be deleted.")
        else:
            console.print(f"[bold]{len(entries)}[/bold] entries would be deleted by --clean:\n")
            for e in entries:
                console.print(f"  [dim]{', '.join(e['reasons'])}[/dim]  len={e['text_len']}  {e['url'][:100]}")
        cache.close()
        return
    if clean:
        deleted = cache.delete_bad_twitter()
        console.print(f"Cleared [cyan]{deleted}[/cyan] bad Twitter/X cache entries.")

    # Collect all Twitter/X URLs from messages
    db = MessageDB(MESSAGES_DB)
    rows = db._conn.execute(
        "SELECT urls FROM messages WHERE urls IS NOT NULL AND urls != '[]'"
    ).fetchall()
    db.close()

    twitter_urls = []
    for (urls_json,) in rows:
        for url in json.loads(urls_json):
            if _domain(url) in ("twitter.com", "x.com", "t.co"):
                twitter_urls.append(url)

    twitter_urls = list(dict.fromkeys(twitter_urls))  # deduplicate

    if not twitter_urls:
        cache.close()
        console.print("No Twitter/X URLs found in messages.")
        return

    console.print(f"Re-fetching [cyan]{len(twitter_urls)}[/cyan] Twitter/X URLs via Playwright…")
    console.print("[dim]This will take a while — Playwright launches a real browser with human-like delays.[/dim]")

    fetcher = ContentFetcher(cache)

    failures = []  # collect (url, reason, text_preview) for end-of-run report

    async def _run():
        await fetcher.start_twitter()
        ok = 0
        try:
            for i, url in enumerate(twitter_urls, 1):
                cached_before = cache.get(url)
                if cached_before is None:
                    from_cache = False
                    cache_detail = "no entry"
                elif not _is_good_cache(cached_before):
                    from_cache = False
                    cache_detail = f"rejected: status={cached_before.status_code} len={len(cached_before.text) if cached_before.text else 0}"
                else:
                    from_cache = True
                    cache_detail = ""
                result = await fetcher.fetch(url)
                success = bool(result.text and len(result.text) > 5)
                status = "[green]OK[/green]" if success else "[red]FAIL[/red]"
                if not from_cache and success:
                    cached_after = cache.get(url)
                    if cached_after is None:
                        cache_detail += f" → NOT stored! result.url={result.url!r} same={result.url == url}"
                source = "[dim]cached[/dim]" if from_cache else f"[yellow]fetched({cache_detail})[/yellow]"
                if success:
                    reason = ""
                elif result.error:
                    reason = f"  [dim]↳ {result.error}[/dim]"
                elif result.text:
                    reason = f"  [dim]↳ only {len(result.text)} chars: {result.text[:80]!r}[/dim]"
                else:
                    reason = f"  [dim]↳ no text extracted (status={result.status_code}, title={result.title!r})[/dim]"
                console.print(f"  [{i}/{len(twitter_urls)}] {status} {source}  {url[:80]}{reason}")
                if success:
                    ok += 1
                elif not from_cache:
                    failures.append({
                        "url": url,
                        "error": result.error,
                        "title": result.title,
                        "status_code": result.status_code,
                        "text_len": len(result.text) if result.text else 0,
                        "text_preview": result.text[:200] if result.text else None,
                    })
        finally:
            try:
                await fetcher.close_twitter()
            except Exception:
                pass
        return ok

    try:
        ok = asyncio.run(_run())
    except KeyboardInterrupt:
        console.print("\n[yellow]Interrupted — partial progress saved to cache.[/yellow]")
        ok = 0

    cache.close()
    console.print(f"\n[bold]Done:[/bold] {ok}/{len(twitter_urls)} fetched successfully via Playwright.")

    if failures:
        console.print(f"\n[bold red]Failed fetches ({len(failures)}):[/bold red]")
        for f in failures:
            console.print(f"\n  [bold]{f['url']}[/bold]")
            console.print(f"    status_code  : {f['status_code']}")
            console.print(f"    title        : {f['title']!r}")
            console.print(f"    error        : {f['error']!r}")
            console.print(f"    text_len     : {f['text_len']} chars")
            if f['text_preview']:
                console.print(f"    text_preview : {f['text_preview']!r}")

    console.print("\nRun [bold]classify backfill[/bold] to update search excerpts.")


def _current_model() -> str:
    from src.classifier.fixed import _MODEL
    return _MODEL


@main.command()
def backfill():
    """Populate content_excerpt for existing messages from the URL cache."""
    if not MESSAGES_DB.exists():
        console.print("No data yet. Run [bold]classify run[/bold] first.")
        return

    from src.fetcher.cache import URLCache
    from src.storage.db import MessageDB

    db = MessageDB(MESSAGES_DB)
    cache = URLCache(CACHE_DB)

    missing = db.messages_missing_excerpt()
    if not missing:
        console.print("All messages already have content excerpts.")
        db.close()
        cache.close()
        return

    import httpx
    from src.fetcher.fetcher import _domain

    def _cache_lookup(url: str):
        """Look up a URL in cache; for t.co links also try the resolved URL."""
        fc = cache.get(url)
        if fc is not None:
            return fc
        if _domain(url) == "t.co":
            try:
                resp = httpx.head(url, follow_redirects=True, timeout=5.0)
                resolved = str(resp.url)
                if resolved != url:
                    return cache.get(resolved)
            except Exception:
                pass
        return None

    total_messages = db._conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    already_have = total_messages - len(missing)
    console.print(f"Total messages : [cyan]{total_messages}[/cyan]")
    console.print(f"Already filled : [green]{already_have}[/green]")
    console.print(f"Need backfill  : [yellow]{len(missing)}[/yellow]")

    # Count total unique URLs across missing messages
    all_urls = [url for row in missing for url in row["urls"]]
    unique_urls = list(dict.fromkeys(all_urls))
    console.print(f"Unique URLs    : [cyan]{len(unique_urls)}[/cyan]  (across {len(missing)} messages)\n")

    filled = 0
    no_cache = 0
    for i, row in enumerate(missing, 1):
        urls = row["urls"]
        fetched = [fc for url in urls if (fc := _cache_lookup(url)) is not None]
        excerpt = _build_excerpt(fetched)
        hit = len(fetched)
        total = len(urls)
        if excerpt:
            db.upsert_content_excerpt(row["id"], excerpt)
            filled += 1
            console.print(f"  [{i}/{len(missing)}] [green]filled[/green]  {hit}/{total} URLs cached")
        else:
            no_cache += 1
            console.print(f"  [{i}/{len(missing)}] [dim]no content[/dim]  {hit}/{total} URLs cached  "
                          f"[dim]{urls[0][:80] if urls else ''}[/dim]")

    db.close()
    cache.close()
    console.print(f"\nDone — filled [green]{filled}[/green] / {len(missing)} messages "
                  f"([dim]{no_cache} had no cached content[/dim])")


@main.command()
@click.argument("keyword", default="Must")
@click.option("--no-open", is_flag=True, help="Generate HTML but do not open it in the browser")
def preceded_by(keyword: str, no_open: bool):
    """Find messages containing KEYWORD, show the preceding message, and open as HTML reading list.

    Example: classify preceded-by Must
    """
    if not MESSAGES_DB.exists():
        console.print("No data yet. Run [bold]classify run[/bold] first.")
        return

    from src.storage.db import MessageDB
    db = MessageDB(MESSAGES_DB)
    results = db.find_preceded_by_keyword(keyword)
    db.close()

    if not results:
        console.print(f"No messages found containing [bold]{keyword!r}[/bold].")
        return

    console.print(f"Found [cyan]{len(results)}[/cyan] messages containing [bold]{keyword!r}[/bold]")

    # Generate HTML report
    html_path = DATA_DIR / f"reading_list_{keyword.lower().replace(' ', '_')}.html"
    _write_reading_list_html(html_path, keyword, results)
    console.print(f"Reading list saved to [bold]{html_path}[/bold]")

    if not no_open:
        import subprocess
        subprocess.run(["open", str(html_path)])


def _write_search_html(path: Path, keyword: str, results: list) -> None:
    from html import escape

    def url_links(urls: list) -> str:
        if not urls:
            return "<span class='no-url'>no links</span>"
        return " ".join(
            f'<a href="{escape(u)}" target="_blank" rel="noopener">{escape(u[:80])}{"…" if len(u) > 80 else ""}</a>'
            for u in urls
        )

    def highlight(text: str, kw: str) -> str:
        import re
        escaped = escape(text)
        pattern = re.compile(re.escape(kw), re.IGNORECASE)
        return pattern.sub(lambda m: f'<mark>{escape(m.group())}</mark>', escaped)

    cards = []
    for i, r in enumerate(results, 1):
        cards.append(f"""
        <div class="card" id="item-{i}">
          <div class="card-meta">
            <span class="card-num">#{i}</span>
            <span class="date">{escape(r['timestamp'][:10])}</span>
            <span class="bucket">{escape(r['top_level'] or '?')} › {escape(r['sub_bucket'] or '?')}</span>
          </div>
          <div class="msg-body">{highlight(r['body'], keyword)}</div>
          <div class="msg-links">{url_links(r['urls'])}</div>
        </div>""")

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Search — "{escape(keyword)}"</title>
  <style>
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
            background: #f5f5f7; color: #1d1d1f; padding: 2rem 1rem; }}
    h1 {{ font-size: 1.6rem; font-weight: 700; margin-bottom: 0.25rem; }}
    .subtitle {{ color: #6e6e73; font-size: 0.9rem; margin-bottom: 2rem; }}
    .card {{ background: white; border-radius: 12px; padding: 1.25rem 1.5rem;
             margin-bottom: 1rem; box-shadow: 0 1px 4px rgba(0,0,0,0.08); }}
    .card-meta {{ display: flex; align-items: center; gap: 0.6rem;
                  flex-wrap: wrap; margin-bottom: 0.6rem; }}
    .card-num {{ font-size: 0.75rem; font-weight: 700; color: #aeaeb2; }}
    .date {{ font-size: 0.8rem; color: #6e6e73; }}
    .bucket {{ font-size: 0.8rem; color: #6e6e73; background: #f5f5f7;
               padding: 2px 8px; border-radius: 4px; }}
    .msg-body {{ font-size: 0.95rem; line-height: 1.5; margin-bottom: 0.6rem;
                 white-space: pre-wrap; word-break: break-word; }}
    mark {{ background: #fff176; border-radius: 2px; padding: 0 2px; }}
    .msg-links {{ display: flex; flex-direction: column; gap: 0.3rem; }}
    .msg-links a {{ font-size: 0.85rem; color: #0071e3; text-decoration: none;
                    word-break: break-all; }}
    .msg-links a:hover {{ text-decoration: underline; }}
    .no-url {{ font-size: 0.85rem; color: #aeaeb2; }}
  </style>
</head>
<body>
  <h1>Search — "{escape(keyword)}"</h1>
  <p class="subtitle">{len(results)} results &nbsp;·&nbsp; generated {__import__('datetime').datetime.now().strftime('%Y-%m-%d %H:%M')}</p>
  {"".join(cards)}
</body>
</html>"""

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")


def _write_reading_list_html(path: Path, keyword: str, results: list) -> None:
    from html import escape

    def url_links(urls: list) -> str:
        if not urls:
            return "<span class='no-url'>no links</span>"
        return " ".join(
            f'<a href="{escape(u)}" target="_blank" rel="noopener">{escape(u[:80])}{"…" if len(u) > 80 else ""}</a>'
            for u in urls
        )

    cards = []
    for i, pair in enumerate(results, 1):
        pre = pair["preceding"]
        tri = pair["trigger"]

        pre_html = ""
        if pre:
            pre_html = f"""
            <div class="preceding">
              <div class="msg-meta">
                <span class="label">Content</span>
                <span class="date">{escape(pre['timestamp'][:10])}</span>
                <span class="bucket">{escape(pre['top_level'] or '?')} › {escape(pre['sub_bucket'] or '?')}</span>
              </div>
              <div class="msg-body">{escape(pre['body'])}</div>
              <div class="msg-links">{url_links(pre['urls'])}</div>
            </div>"""
        else:
            pre_html = "<div class='preceding no-pre'>No preceding message</div>"

        cards.append(f"""
        <div class="card" id="item-{i}">
          <div class="card-num">#{i}</div>
          {pre_html}
          <div class="trigger">
            <span class="label trigger-label">"{escape(keyword)}" tag</span>
            <span class="date">{escape(tri['timestamp'][:10])}</span>
            <span class="bucket">{escape(tri['top_level'] or '?')} › {escape(tri['sub_bucket'] or '?')}</span>
            <span class="trigger-body">{escape(tri['body'])}</span>
          </div>
        </div>""")

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Reading List — "{escape(keyword)}"</title>
  <style>
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
            background: #f5f5f7; color: #1d1d1f; padding: 2rem 1rem; }}
    h1 {{ font-size: 1.6rem; font-weight: 700; margin-bottom: 0.25rem; }}
    .subtitle {{ color: #6e6e73; font-size: 0.9rem; margin-bottom: 2rem; }}
    .card {{ background: white; border-radius: 12px; padding: 1.25rem 1.5rem;
             margin-bottom: 1.25rem; box-shadow: 0 1px 4px rgba(0,0,0,0.08); }}
    .card-num {{ font-size: 0.75rem; font-weight: 600; color: #6e6e73;
                 text-transform: uppercase; letter-spacing: 0.05em; margin-bottom: 0.75rem; }}
    .msg-meta {{ display: flex; align-items: center; gap: 0.6rem;
                 flex-wrap: wrap; margin-bottom: 0.5rem; }}
    .label {{ font-size: 0.7rem; font-weight: 700; text-transform: uppercase;
              letter-spacing: 0.06em; padding: 2px 7px; border-radius: 4px;
              background: #e8f4fd; color: #0071e3; }}
    .trigger-label {{ background: #fff0e6; color: #c45000; }}
    .date {{ font-size: 0.8rem; color: #6e6e73; }}
    .bucket {{ font-size: 0.8rem; color: #6e6e73; background: #f5f5f7;
               padding: 2px 8px; border-radius: 4px; }}
    .msg-body {{ font-size: 0.95rem; line-height: 1.5; margin-bottom: 0.6rem;
                 white-space: pre-wrap; word-break: break-word; }}
    .msg-links {{ display: flex; flex-direction: column; gap: 0.3rem; }}
    .msg-links a {{ font-size: 0.85rem; color: #0071e3; text-decoration: none;
                    word-break: break-all; }}
    .msg-links a:hover {{ text-decoration: underline; }}
    .no-url {{ font-size: 0.85rem; color: #aeaeb2; }}
    .trigger {{ margin-top: 0.85rem; padding-top: 0.85rem;
                border-top: 1px solid #f0f0f0;
                display: flex; align-items: baseline; gap: 0.6rem; flex-wrap: wrap; }}
    .trigger-body {{ font-size: 0.85rem; color: #6e6e73; font-style: italic; }}
    .no-pre {{ color: #aeaeb2; font-size: 0.85rem; font-style: italic;
               padding: 0.5rem 0; }}
  </style>
</head>
<body>
  <h1>Reading List — "{escape(keyword)}"</h1>
  <p class="subtitle">{len(results)} items &nbsp;·&nbsp; generated {__import__('datetime').datetime.now().strftime('%Y-%m-%d %H:%M')}</p>
  {"".join(cards)}
</body>
</html>"""

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")


def _build_excerpt(fetched: list) -> str | None:
    """Build a searchable text excerpt from a list of FetchedContent objects."""
    parts = []
    for fc in fetched:
        if fc.error or (not fc.title and not fc.text):
            continue
        section = []
        if fc.title:
            section.append(f"Title: {fc.title}")
        if fc.text:
            section.append(fc.text[:8000])
        parts.append("\n".join(section))
    return "\n\n".join(parts) if parts else None


if __name__ == "__main__":
    main()
