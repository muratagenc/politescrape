"""politescrape CLI.

    python -m politescrape URL -f title=h1 -f link=a@href
    python -m politescrape URL --item "div.quote" -f text=span.text -f author=small.author \\
        --follow "li.next a" --max-pages 5 -o quotes.csv
"""
from __future__ import annotations

import argparse
import json
import sys

from . import __version__
from .crawl import crawl, write_csv, write_sqlite
from .fetch import Fetcher


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="politescrape", description="Extract records from web pages, politely.")
    ap.add_argument("url")
    ap.add_argument("-f", "--field", action="append", required=True, metavar="NAME=SELECTOR[@ATTR]")
    ap.add_argument("--item", help="selector of the repeating element (one record per match)")
    ap.add_argument("--follow", help="selector of links to follow on the same host, e.g. pagination")
    ap.add_argument("--max-pages", type=int, default=20)
    ap.add_argument("--delay", type=float, default=1.0, help="seconds between requests to a host (default 1)")
    ap.add_argument("--cache", help="directory for the ETag / Last-Modified cache")
    ap.add_argument("-o", "--output", help="results file: .csv, .db/.sqlite or .json (default: JSON to stdout)")
    ap.add_argument("--version", action="version", version=f"politescrape {__version__}")
    a = ap.parse_args(argv)
    fields = {}
    for spec in a.field:
        name, sep, selector = spec.partition("=")
        if not sep or not name or not selector:
            ap.error(f"bad --field '{spec}', expected NAME=SELECTOR")
        fields[name] = selector
    rows = crawl(Fetcher(delay=a.delay, cache_dir=a.cache), a.url, fields, a.item, a.follow, a.max_pages,
                 log=lambda m: print(m, file=sys.stderr))
    out = a.output or ""
    if out.endswith(".csv"):
        write_csv(rows, out)
    elif out.endswith((".db", ".sqlite")):
        print(f"{write_sqlite(rows, out)} new row(s)", file=sys.stderr)
    elif out:
        with open(out, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, indent=2)
    else:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    return 0 if rows else 1


if __name__ == "__main__":
    raise SystemExit(main())
