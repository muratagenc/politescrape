"""Breadth-first crawl of one site, plus CSV / SQLite export."""
from __future__ import annotations

import csv
import re
import sqlite3
import urllib.parse
from collections import deque
from pathlib import Path

from .extract import parse, records
from .fetch import Disallowed, FetchError, Fetcher


def crawl(fetcher: Fetcher, start: str, fields: dict[str, str], item: str | None = None, follow: str | None = None,
          max_pages: int = 20, log=lambda msg: None) -> list[dict]:
    """Extract `fields` from `start` and from pages reached through the `follow` link selector (same host only)."""
    host = urllib.parse.urlsplit(start).netloc
    queue, seen, rows, pages = deque([start]), {start}, [], 0
    while queue and pages < max_pages:
        url = queue.popleft()
        try:
            page = fetcher.get(url)
        except Disallowed as e:
            log(f"skipped (not allowed): {e}")
            continue
        except FetchError as e:
            log(f"failed: {e}")
            continue
        pages += 1
        root = parse(page.text)
        found = records(root, item, fields)
        rows.extend({"url": page.url, **r} for r in found)
        log(f"{page.url}: {len(found)} record(s){' (cached)' if page.from_cache else ''}")
        if follow:
            for link in root.select(follow):
                nxt = urllib.parse.urldefrag(urllib.parse.urljoin(page.url, link.attrs.get("href", "")))[0]
                if urllib.parse.urlsplit(nxt).netloc == host and nxt not in seen:
                    seen.add(nxt)
                    queue.append(nxt)
    return rows


def _safe_cell(value: str) -> str:
    """Scraped text must not become a spreadsheet formula (CSV injection)."""
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def _columns(rows: list[dict]) -> list[str]:
    return list(dict.fromkeys(k for r in rows for k in r))


def write_csv(rows: list[dict], path: str | Path) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=_columns(rows) or ["url"])
        w.writeheader()
        w.writerows({k: _safe_cell(str(v)) for k, v in r.items()} for r in rows)


def write_sqlite(rows: list[dict], path: str | Path, table: str = "records") -> int:
    """Appends rows; identical rows from an earlier run are not duplicated. Returns the number added."""
    cols = _columns(rows)
    if not cols:
        return 0
    if not re.fullmatch(r"\w+", table) or not all(re.fullmatch(r"\w+", c) for c in cols):
        raise ValueError("table and field names may use only letters, digits and _")
    names = ", ".join(f'"{c}"' for c in cols)
    con = sqlite3.connect(path)
    try:
        with con:
            con.execute(f'CREATE TABLE IF NOT EXISTS "{table}" ({names}, UNIQUE ({names}))')
            before = con.total_changes
            con.executemany(f'INSERT OR IGNORE INTO "{table}" ({names}) VALUES ({", ".join("?" * len(cols))})',
                            [[str(r.get(c, "")) for c in cols] for r in rows])
            return con.total_changes - before
    finally:
        con.close()
