"""HTTP client that respects robots.txt and a per-host rate limit."""
import ipaddress
import socket
import threading
import time
import urllib.robotparser
from urllib.parse import urljoin, urlsplit

import requests

from . import config

MAX_BYTES = 5 * 1024 * 1024
ROBOTS_TTL = 24 * 3600
MAX_REDIRECTS = 5
# Hosts the tests may reach on loopback. Never set in the app itself.
ALLOW_PRIVATE_FOR_TESTS = set()


class RobotsDisallowed(Exception):
    pass


class BlockedURL(requests.RequestException):
    """A URL the app must never fetch: not http(s), or pointing at a private,
    loopback, link-local or cloud-metadata address (directly, through DNS, or
    through a redirect). Feed URLs come from public lists and visitors'
    suggestions, so without this a feed could make the server probe its own
    network. Subclasses RequestException so callers treat it as a failed fetch."""


def check_url(url):
    """Raise BlockedURL unless url is http(s) to a public address."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise BlockedURL(f"scheme not allowed: {url[:100]}")
    host = parts.hostname
    if not host:
        raise BlockedURL(f"no host: {url[:100]}")
    if host in ALLOW_PRIVATE_FOR_TESTS:
        return
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise BlockedURL(f"bad port: {url[:100]}") from None
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError):
        # Not resolvable here. If an outgoing proxy is in use it resolves the
        # name itself; otherwise the request simply fails. A literal address
        # always resolves, so private literals can't slip through this way.
        return
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        if not ip.is_global or ip.is_multicast:
            raise BlockedURL(f"private address {ip} for {host}")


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
        resp = self._open(url, headers)
        chunks, size = [], 0
        for chunk in resp.iter_content(64 * 1024):
            chunks.append(chunk)
            size += len(chunk)
            if size > self.max_bytes:
                resp.close()
                raise IOError("response too large")
        resp._content = b"".join(chunks)
        return resp

    def _open(self, url, headers=None):
        """GET with redirects followed by hand, so every hop is checked."""
        h = {"User-Agent": self.user_agent}
        h.update(headers or {})
        for _ in range(MAX_REDIRECTS + 1):
            check_url(url)
            resp = self.session.get(url, headers=h, timeout=self.timeout, stream=True,
                                    allow_redirects=False)
            if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("Location"):
                resp.close()
                url = urljoin(url, resp.headers["Location"])
                continue
            return resp
        raise requests.TooManyRedirects(f"more than {MAX_REDIRECTS} redirects")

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
            with self._open(url) as r:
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
