import pytest

from feedsapp import polite
from feedsapp.web import safe_url


@pytest.mark.parametrize("url,ok", [
    ("https://example.com/a?b=c", True), ("http://example.com", True), ("/i/12", True),
    ("javascript:alert(1)", False), (" JavaScript:alert(1)", False), ("data:text/html,x", False),
    ("//evil.example", False), ("/\\evil.example", False), ("vbscript:x", False), ("", False),
    ("https:///nohost", False), ("ftp://example.com/", False),
])
def test_safe_url(url, ok):
    assert (safe_url(url) != "") == ok


@pytest.mark.parametrize("url", [
    "http://169.254.169.254/latest/meta-data/", "http://10.0.0.1/", "http://192.168.0.1/x",
    "http://[::1]/", "http://0x7f000001/", "http://2130706433/", "http://0.0.0.0/",
    "file:///etc/passwd", "gopher://example.com/", "http://[::ffff:127.0.0.1]/",
])
def test_private_and_odd_urls_blocked(url):
    polite.ALLOW_PRIVATE_FOR_TESTS.clear()
    with pytest.raises(polite.BlockedURL):
        polite.check_url(url)


def test_public_literal_allowed():
    polite.check_url("http://93.184.216.34/feed.xml")
