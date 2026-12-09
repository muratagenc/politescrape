"""A polite HTTP fetcher: robots.txt, per-host delay, retries with backoff, conditional-request cache."""
from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from dataclasses import dataclass
from pathlib import Path

RETRY_STATUS = {429, 500, 502, 503, 504}
REDIRECT_STATUS = {301, 302, 303, 307, 308}


class Disallowed(Exception):
    """robots.txt (or the scheme) forbids this URL."""


class FetchError(Exception):
    pass


@dataclass
class Response:
    url: str
    status: int
    text: str
    from_cache: bool = False


def _site(url: str) -> tuple[str, int]:
    p = urllib.parse.urlsplit(url)
    return (p.hostname or "").removeprefix("www."), p.port or (443 if p.scheme == "https" else 80)


def _same_site(start: tuple[str, int], url: str) -> bool:
    """Same name and port; the one change allowed is the usual upgrade from http (80) to https (443)."""
    now = _site(url)
    return now == start or (start[1] == 80 and now == (start[0], 443))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Redirects are followed by hand so every hop is checked against robots.txt and rate limited."""

    def redirect_request(self, *args, **kwargs):
        return None


class Fetcher:
    def __init__(self, user_agent: str = "politescrape/0.1", delay: float = 1.0, retries: int = 3,
                 timeout: float = 30, cache_dir: str | Path | None = None, max_bytes: int = 5_000_000,
                 sleep=time.sleep, clock=time.monotonic, max_delay: float = 60):
        self.user_agent, self.delay, self.retries = user_agent, delay, retries
        self.timeout, self.max_bytes, self.max_delay = timeout, max_bytes, max_delay
        self.cache = Path(cache_dir) if cache_dir else None
        if self.cache:
            self.cache.mkdir(parents=True, exist_ok=True)
        self._sleep, self._clock = sleep, clock
        self._last: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser] = {}
        self._opener = urllib.request.build_opener(_NoRedirect)

    # ------------------------------------------------------------------------------------------ politeness
    def _wait(self, host: str, delay: float) -> None:
        last = self._last.get(host)
        if last is not None:
            pause = last + delay - self._clock()
            if pause > 0:
                self._sleep(pause)
        self._last[host] = self._clock()

    def robots(self, url: str) -> urllib.robotparser.RobotFileParser:
        p = urllib.parse.urlsplit(url)
        origin = f"{p.scheme}://{p.netloc}"
        if origin not in self._robots:
            rp = urllib.robotparser.RobotFileParser(origin + "/robots.txt")
            try:
                self._wait(p.netloc, self.delay)
                req = urllib.request.Request(origin + "/robots.txt", headers={"User-Agent": self.user_agent})
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    rp.parse(r.read(500_000).decode("utf-8", "replace").splitlines())
            except urllib.error.HTTPError as e:
                if e.code in (401, 403) or e.code >= 500:        # cannot know the rules: stay out
                    rp.disallow_all = True
                else:                                            # no robots.txt: everything is allowed
                    rp.allow_all = True
            except (urllib.error.URLError, OSError):
                rp.disallow_all = True
            rp.modified()
            self._robots[origin] = rp
        return self._robots[origin]

    def allowed(self, url: str) -> bool:
        if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
            return False
        return self.robots(url).can_fetch(self.user_agent, url)

    # ----------------------------------------------------------------------------------------------- cache
    def _cache_path(self, url: str) -> Path | None:
        return self.cache / (hashlib.sha256(url.encode()).hexdigest() + ".json") if self.cache else None

    def _cached(self, url: str) -> dict | None:
        p = self._cache_path(url)
        if p and p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except ValueError:
                return None
        return None

    def _store(self, url: str, text: str, headers) -> None:
        p = self._cache_path(url)
        if p and (headers.get("ETag") or headers.get("Last-Modified")):
            p.write_text(json.dumps({"url": url, "text": text, "etag": headers.get("ETag"),
                                     "modified": headers.get("Last-Modified")}), encoding="utf-8")

    # ----------------------------------------------------------------------------------------------- fetch
    def get(self, url: str, max_redirects: int = 5) -> Response:
        """Redirects may not leave the starting site (a leading "www." is ignored), so a page cannot send the
        scraper to another server, such as one on your own network."""
        site = _site(url)
        for _ in range(max_redirects + 1):
            if not _same_site(site, url):
                raise Disallowed(f"redirect leaves {site[0]}:{site[1]}: {url}")
            if not self.allowed(url):
                raise Disallowed(url)
            result = self._get_once(url)
            if isinstance(result, Response):
                return result
            url = urllib.parse.urljoin(url, result)
        raise FetchError(f"too many redirects at {url}")

    def _get_once(self, url: str) -> Response | str:
        """A Response, or the Location of a redirect."""
        host = urllib.parse.urlsplit(url).netloc
        asked = float(self.robots(url).crawl_delay(self.user_agent) or 0)
        if asked > self.max_delay:                       # honouring it would hang; ignoring it would be rude
            raise Disallowed(f"{host} asks for a {asked:.0f}s crawl delay (limit {self.max_delay:.0f}s)")
        delay = max(self.delay, asked)
        cached = self._cached(url)
        headers = {"User-Agent": self.user_agent}
        if cached and cached.get("etag"):
            headers["If-None-Match"] = cached["etag"]
        if cached and cached.get("modified"):
            headers["If-Modified-Since"] = cached["modified"]
        error = ""
        for attempt in range(self.retries + 1):
            self._wait(host, delay)
            try:
                with self._opener.open(urllib.request.Request(url, headers=headers), timeout=self.timeout) as r:
                    raw = r.read(self.max_bytes + 1)
                    if len(raw) > self.max_bytes:
                        raise FetchError(f"{url}: larger than {self.max_bytes} bytes")
                    text = raw.decode(r.headers.get_content_charset() or "utf-8", "replace")
                    self._store(url, text, r.headers)
                    return Response(url, r.status, text)
            except urllib.error.HTTPError as e:
                if e.code == 304 and cached:
                    return Response(url, 200, cached["text"], from_cache=True)
                if e.code in REDIRECT_STATUS and e.headers.get("Location"):
                    return e.headers["Location"]
                error = f"HTTP {e.code}"
                if e.code not in RETRY_STATUS:
                    break
                after = e.headers.get("Retry-After", "")
                pause = float(after) if after.isdigit() else 2.0 ** attempt
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                error, pause = str(e), 2.0 ** attempt
            if attempt < self.retries:
                self._sleep(min(pause, 60))
        raise FetchError(f"{url}: {error}")
