# politescrape

[![tests](https://github.com/muratagenc/politescrape/actions/workflows/tests.yml/badge.svg)](https://github.com/muratagenc/politescrape/actions/workflows/tests.yml)

Extract records from web pages into CSV, SQLite or JSON while respecting the site. **No dependencies** (Python
standard library only).

- Obeys `robots.txt`, including `Crawl-delay`, on every redirect hop (a delay over 60 s means the site is skipped)
- Redirects cannot change the site name or port (except the http to https upgrade); very deeply nested HTML is handled safely
- Waits between requests to the same host; retries 429/5xx with backoff and honours `Retry-After`
- ETag / Last-Modified cache, so unchanged pages are not downloaded twice
- Small CSS-like selectors (`div.item a.name@href`)
- Follows pagination on the same host only, with a page limit
- CSV export is safe against spreadsheet formula injection; SQLite export does not duplicate rows across runs

## Use

```bash
pip install .
politescrape https://quotes.toscrape.com/ --item div.quote \
    -f text=span.text -f author=small.author \
    --follow "li.next a" --max-pages 3 -o quotes.csv
```

Check a site's terms before scraping it, and do not collect personal data without a lawful reason.

## Limits

No JavaScript rendering, and selectors cover tag, class, id, attribute and descendant only.

It does not check which IP address a name resolves to, so it is a tool for sites you choose yourself. Do not expose it
as a service that fetches URLs supplied by strangers: DNS tricks could point it at internal machines.

## Tests

The tests start a local HTTP server, so they need no internet:

```bash
python -m unittest discover -s tests -t .
```

Built with AI assistance. MIT license.
