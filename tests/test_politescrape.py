"""Runs against a throwaway HTTP server on 127.0.0.1; no internet needed."""
import csv
import sqlite3
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from politescrape.crawl import crawl, write_csv, write_sqlite
from politescrape.extract import field, parse, records
from politescrape.fetch import Disallowed, FetchError, Fetcher, _same_site, _site

PAGE1 = """<html><body><h1>Shop</h1>
<div class="item"><a class="name" href="/a">Apple</a><span class="price">1.20</span></div>
<div class="item sale"><a class="name" href="/b">Pear<br></a><span class="price">=2+3</span></div>
<ul><li class="next"><a href="/page2">next</a></li><li class="next"><a href="https://elsewhere.invalid/x">out</a></li></ul>
</body></html>"""
PAGE2 = """<div class="item"><a class="name" href="/c">Plum</a><span class="price">3.00</span></div>"""


class Site(BaseHTTPRequestHandler):
    hits: list = []
    flaky = 0
    robots_extra = ""

    def log_message(self, *args):
        pass

    def _send(self, code, body="", headers=()):
        self.send_response(code)
        for k, v in headers:
            self.send_header(k, v)
        data = body.encode()
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        Site.hits.append(self.path)
        if self.path == "/robots.txt":
            return self._send(200, f"User-agent: *\nDisallow: /private\n{Site.robots_extra}")
        if self.path == "/offsite":
            return self._send(302, headers=[("Location", f"http://localhost:{self.server.server_address[1]}/page2")])
        if self.path == "/":
            return self._send(200, PAGE1)
        if self.path == "/page2":
            return self._send(200, PAGE2)
        if self.path == "/etag":
            if self.headers.get("If-None-Match") == '"v1"':
                return self._send(304)
            return self._send(200, "<h1>cached</h1>", [("ETag", '"v1"')])
        if self.path == "/flaky":
            Site.flaky += 1
            return self._send(503, headers=[("Retry-After", "7")]) if Site.flaky < 3 else self._send(200, "ok")
        if self.path == "/sneaky":
            return self._send(302, headers=[("Location", "/private/secret")])
        return self._send(404)


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        Site.hits, Site.flaky, Site.robots_extra = [], 0, ""
        self.sleeps = []
        self.now = 0.0

    def fetcher(self, **kw):
        def sleep(s):
            self.sleeps.append(round(s, 2))
            self.now += s
        return Fetcher(sleep=sleep, clock=lambda: self.now, **kw)


class Politeness(Base):
    def test_robots_disallow(self):
        with self.assertRaises(Disallowed):
            self.fetcher().get(self.url + "/private/x")
        self.assertNotIn("/private/x", Site.hits)

    def test_redirect_into_disallowed_path_is_refused(self):
        with self.assertRaises(Disallowed):
            self.fetcher().get(self.url + "/sneaky")
        self.assertNotIn("/private/secret", Site.hits)

    def test_redirect_to_another_host_is_refused(self):
        with self.assertRaisesRegex(Disallowed, "redirect leaves"):
            self.fetcher(delay=0).get(self.url + "/offsite")
        self.assertNotIn("/page2", Site.hits)

    def test_huge_crawl_delay_does_not_hang(self):
        Site.robots_extra = "Crawl-delay: 999999999\n"
        with self.assertRaisesRegex(Disallowed, "crawl delay"):
            self.fetcher(delay=0).get(self.url + "/")
        self.assertFalse(self.sleeps)

    def test_delay_between_requests(self):
        f = self.fetcher(delay=2)
        f.get(self.url + "/")
        f.get(self.url + "/page2")
        self.assertEqual(self.sleeps, [2, 2])                  # after robots.txt, then between the pages

    def test_retry_honours_retry_after(self):
        f = self.fetcher(delay=0)
        self.assertEqual(f.get(self.url + "/flaky").text, "ok")
        self.assertEqual(self.sleeps, [7, 7])

    def test_404_is_not_retried(self):
        with self.assertRaisesRegex(FetchError, "404"):
            self.fetcher(delay=0).get(self.url + "/missing")
        self.assertEqual(Site.hits.count("/missing"), 1)

    def test_etag_cache(self):
        with tempfile.TemporaryDirectory() as d:
            f = self.fetcher(delay=0, cache_dir=d)
            self.assertFalse(f.get(self.url + "/etag").from_cache)
            second = f.get(self.url + "/etag")
            self.assertTrue(second.from_cache)
            self.assertIn("cached", second.text)

    def test_other_schemes_are_refused(self):
        with self.assertRaises(Disallowed):
            self.fetcher().get("file:///etc/passwd")


class SameSite(unittest.TestCase):
    def test_name_and_port_must_match_except_https_upgrade(self):
        start = _site("http://example.com/a")
        self.assertTrue(_same_site(start, "https://www.example.com/b"))
        for url in ("http://example.com:8080/", "http://other.com/", "https://example.com:6379/"):
            self.assertFalse(_same_site(start, url), url)
        self.assertFalse(_same_site(_site("https://example.com/"), "http://example.com/"))   # no downgrade


class Extraction(unittest.TestCase):
    def test_selectors(self):
        root = parse(PAGE1)
        self.assertEqual(field(root, "h1"), "Shop")
        self.assertEqual(field(root, "div.sale a.name@href"), "/b")
        self.assertEqual(len(root.select("div.item")), 2)
        self.assertEqual(len(root.select("a[href=/a]")), 1)
        self.assertEqual(records(root, "div.item", {"n": "a.name"}), [{"n": "Apple"}, {"n": "Pear"}])

    def test_hostile_nesting_does_not_crash(self):
        root = parse("<div>" * 20000 + "<h1>deep</h1>")
        self.assertEqual(field(root, "h1"), "deep")
        self.assertIn("deep", root.text())

    def test_unclosed_tags_and_scripts(self):
        root = parse("<div id=x><p>one<p>two<script>bad()</script></div><p>after</p>")
        self.assertEqual(field(root, "#x"), "one two")


class CrawlAndExport(Base):
    FIELDS = {"name": "a.name", "price": "span.price"}

    def test_follows_pagination_on_the_same_host_only(self):
        rows = crawl(self.fetcher(delay=0), self.url + "/", self.FIELDS, "div.item", "li.next a")
        self.assertEqual([r["name"] for r in rows], ["Apple", "Pear", "Plum"])

    def test_csv_neutralises_formulas_and_sqlite_does_not_duplicate(self):
        rows = crawl(self.fetcher(delay=0), self.url + "/", self.FIELDS, "div.item")
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "r.csv"
            write_csv(rows, out)
            with open(out, newline="") as f:
                self.assertEqual(list(csv.DictReader(f))[1]["price"], "'=2+3")
            db = Path(d) / "r.db"
            self.assertEqual(write_sqlite(rows, db), 2)
            self.assertEqual(write_sqlite(rows, db), 0)
            con = sqlite3.connect(db)
            self.assertEqual(con.execute("select count(*) from records").fetchone()[0], 2)
            con.close()


if __name__ == "__main__":
    unittest.main()
