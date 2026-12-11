"""A fake HTTP client for source tests: maps URL substrings to responses."""
import json as _json


class Resp:
    def __init__(self, status=200, body=b"", url=""):
        self.status_code = status
        self.content = body if isinstance(body, bytes) else body.encode()
        self.url = url
        self.headers = {}

    @property
    def text(self):
        return self.content.decode("utf-8", "replace")

    def json(self):
        return _json.loads(self.content)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise IOError(f"HTTP {self.status_code}")


class FakeClient:
    def __init__(self, routes):
        self.routes = routes   # [(substring, Resp or callable(url)->Resp)]
        self.calls = []

    def get(self, url, headers=None):
        self.calls.append(url)
        for key, r in self.routes:
            if key in url:
                return r(url) if callable(r) else r
        return Resp(404, b"", url)

    def download(self, url, path, max_bytes=None):
        r = self.get(url)
        if r.status_code == 200:
            with open(path, "wb") as fh:
                fh.write(r.content)
        return r.status_code
