"""HTTP client that respects robots.txt and a per-host rate limit."""
import threading
import time
import urllib.robotparser
from urllib.parse import urlsplit

import requests

from . import config

MAX_BYTES = 5 * 1024 * 1024
ROBOTS_TTL = 24 * 3600


class RobotsDisallowed(Exception):
    pass


class PoliteClient:
    def __init__(self, min_interval=10.0, user_agent=None, session=None, timeout=20,
                 respect_robots=True, max_bytes=MAX_BYTES):
        """respect_robots=False is only for documented public APIs whose terms
        invite automated clients (Wikimedia, Wikidata, Internet Archive CDX,
        loc.gov, GDELT); the rate limit and User-Agent still apply."""
        self.min_interval = min_interval
        self.respect_robots = respect_robots
        self.max_bytes = max_bytes
        self.user_agent = user_agent or config.user_agent()
        self.session = session or requests.Session()
        self.timeout = timeout
        self._lock = threading.Lock()
        self._host_locks = {}
        self._last = {}
        self._robots = {}  # host -> (fetched_at, parser or None meaning allow-all)

    def _host_lock(self, host):
        with self._lock:
            return self._host_locks.setdefault(host, threading.Lock())

    def _wait_turn(self, host):
        """Block until this host may receive another request. Caller holds host lock."""
        last = self._last.get(host)
        if last is not None:
            delay = last + self.min_interval - time.monotonic()
            if delay > 0:
                time.sleep(delay)
        self._last[host] = time.monotonic()

    def _raw_get(self, url, headers=None):
        h = {"User-Agent": self.user_agent}
        h.update(headers or {})
        resp = self.session.get(url, headers=h, timeout=self.timeout,
                                stream=True, allow_redirects=True)
        chunks, size = [], 0
        for chunk in resp.iter_content(64 * 1024):
            chunks.append(chunk)
            size += len(chunk)
            if size > self.max_bytes:
                resp.close()
                raise IOError("response too large")
        resp._content = b"".join(chunks)
        return resp

    def _robots_for(self, scheme, host):
        cached = self._robots.get(host)
        if cached and time.time() - cached[0] < ROBOTS_TTL:
            return cached[1]
        rp = urllib.robotparser.RobotFileParser()
        self._wait_turn(host)
        try:
            r = self._raw_get(f"{scheme}://{host}/robots.txt")
        except (requests.RequestException, IOError):
            raise  # unknown robots state: do not crawl this round
        if r.status_code in (401, 403):
            rp.disallow_all = True
        elif r.status_code >= 400:
            rp.allow_all = True
        else:
            rp.parse(r.text.splitlines())
        self._robots[host] = (time.time(), rp)
        return rp

    def get(self, url, headers=None):
        parts = urlsplit(url)
        host = parts.netloc.lower()
        with self._host_lock(host):
            if self.respect_robots:
                rp = self._robots_for(parts.scheme, host)
                if not rp.can_fetch(self.user_agent, url):
                    raise RobotsDisallowed(url)
            self._wait_turn(host)
            return self._raw_get(url, headers)

    def download(self, url, path, max_bytes=2 * 1024 ** 3):
        """Stream a large file (e.g. a GDELT zip) to disk. Returns HTTP status."""
        host = urlsplit(url).netloc.lower()
        with self._host_lock(host):
            self._wait_turn(host)
            with self.session.get(url, headers={"User-Agent": self.user_agent},
                                  timeout=self.timeout, stream=True) as r:
                if r.status_code != 200:
                    return r.status_code
                size = 0
                with open(path, "wb") as fh:
                    for chunk in r.iter_content(1024 * 1024):
                        size += len(chunk)
                        if size > max_bytes:
                            raise IOError("download too large")
                        fh.write(chunk)
                return 200
