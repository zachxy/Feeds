"""Security harness: python sectest/run.py [--quick]

Builds the UI harness's demo database, plants hostile text in every field
people or outside sources can set, starts the app on a spare port, and
attacks it: response headers and cookies, CSRF on every state-changing POST,
stored and reflected XSS (also run in a real browser with the CSP switched
off, so escaping bugs can't hide behind it), SQL injection in every
parameter, open redirects, login lockout and session handling, the cron
endpoint, oversized requests, sensitive files, SSRF in the outgoing HTTP
client, then static checks: bandit, pip-audit, npm audit, a secret scan of
the git history and a scan for unsafe template and SQL patterns.

--quick skips the network-based dependency audits. Exit code 1 if anything
fails. The report goes to sectest/out/report.txt.
"""
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "uitest"))
os.environ.update({"AUTO_SEED": "0", "RUN_SCHEDULER": "0", "TZ_NAME": "UTC",
                   "ANTHROPIC_API_KEY": "", "CRON_SECRET": "test-cron-secret-123456"})

import requests  # noqa: E402

import demo_db  # noqa: E402

RESULTS = []
MARK = "xss7z"           # every payload contains this, so a hit can be found in the page
PAYLOADS = [f'<script>alert("{MARK}")</script>', f'"><img src=x onerror=alert("{MARK}")>',
            f"'><svg onload=alert('{MARK}')>", f"javascript:alert('{MARK}')",
            f'{{{{7*7}}}}{MARK}', f"</title><script>alert('{MARK}')</script>"]
SQLI = ["'", "\"", "' OR '1'='1", "1; DROP TABLE items--", "') OR 1=1--", "%' AND 1=0 UNION SELECT 1--",
        "\\", "1e99999", "-1", "99999999999999999999999", "\x00", "../../etc/passwd"]
EVIL_NEXT = ["//evil.example", "https://evil.example", "/\\evil.example", "javascript:alert(1)",
             "/%2F%2Fevil.example", "\\\\evil.example", " //evil.example", "/\t/evil.example"]


def check(group, name, ok, detail=""):
    RESULTS.append((group, name, bool(ok), "" if ok else str(detail)[:500]))
    return ok


# ---------------------------------------------------------------- setup

def plant_hostile_data(path):
    """Put XSS payloads in every text field that outside sources or users set."""
    from feedsapp import briefing, db, items, quiz
    conn = db.connect(path)
    p = PAYLOADS
    fid, _ = db.upsert_feed(conn, "https://hostile.example/feed.xml", title=p[0], site_url=p[3],
                            description=p[1], category="news", source_list="demo")
    conn.execute("UPDATE feeds SET last_error = ? WHERE id = ?", (p[2], fid))
    now = int(time.time())
    for n, pay in enumerate(p):
        items.add_headline_at(conn, ts=now - 30 - n, source="feed", category="news", title=f"Hostile {n} {pay}",
                              link=f"https://hostile.example/{n}?q={pay}", summary=pay, source_name=pay,
                              feed_id=fid)
    items.add(conn, source="wikipedia", kind="event", category="other", title=p[1], year=1900,
              precision="year", link=p[3], uniq_key="hostile:js-link", source_name=p[0], date_text=p[2])
    hid = conn.execute("SELECT id FROM items WHERE title LIKE 'Hostile 0%'").fetchone()[0]
    from feedsapp import reader
    reader.store(conn, hid, [{"t": "p", "x": p[0]}, {"t": "h", "x": p[1]}, {"t": "img", "src": p[3], "alt": p[2],
                                                                        "credit": p[3]}], "feed")
    qid, _, _ = quiz.ensure_quiz(conn, "daily", "", "2001-01-01")
    quiz._store_questions(conn, qid, [{"question": p[0], "options": [p[1], p[2], p[4], p[5]], "answer_index": 0,
                                       "explanation": p[1], "sources": [{"title": p[0], "link": p[3], "source": p[2]}]}])
    conn.execute("UPDATE quizzes SET status = 'ready' WHERE id = ?", (qid,))
    briefing.save(conn, "2001-01-01", {"title": p[0], "intro": p[1], "note": p[2], "sections": [
        {"heading": p[5], "kind": "talk", "stories": [{"title": p[0], "paragraphs": [p[1]], "bullets": [p[2]],
                                                       "say": p[5], "key": "Sports", "sources": [hid]}]}]})
    conn.execute("INSERT INTO submissions (url, note, created_at) VALUES (?, ?, ?)", (p[3], p[0], now))
    conn.commit()
    conn.close()
    return fid, hid


def start_app(path):
    from werkzeug.serving import make_server
    from feedsapp import llm
    from feedsapp.web import create_app, hide_server_version
    hide_server_version()
    llm.available = lambda: False
    app = create_app(path)
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    server = make_server("127.0.0.1", port, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return app, server, f"http://127.0.0.1:{port}"


def pages(info, fid, hid):
    return ["/", "/?q=hostile", "/c/news", f"/f/{fid}", f"/i/{hid}", "/feeds", "/quiz/2001-01-01",
            "/today/2001-01-01", "/today/2001-01-01/read", "/quiz", "/settings", "/settings?q=hostile",
            "/my", "/onthisday", "/status", "/about", "/login", "/submit", f"/source/{fid}?action=hide",
            "/?to=all+time&sort=old", "/?zoom=decades&to=all+time",
            "/?read=1", "/?read=1&to=all+time&sort=old", f"/i/{hid}?back=/?read=1%26at=2"]


def session_with_csrf(base, path="/login"):
    s = requests.Session()
    html = s.get(base + path).text
    m = re.search(r'name="csrf" value="([^"]+)"', html)
    return s, (m.group(1) if m else "")


# ---------------------------------------------------------------- checks

def check_headers(base, urls):
    g = "headers"
    for u in urls:
        r = requests.get(base + u)
        h = r.headers
        csp = h.get("Content-Security-Policy", "")
        directives = dict((d.strip().split(" ", 1) + [""])[:2] for d in csp.split(";") if d.strip())
        script = directives.get("script-src", directives.get("default-src", ""))
        check(g, f"CSP default-src 'none' on {u}", directives.get("default-src") == "'none'", csp)
        check(g, f"no unsafe script sources on {u}", "unsafe-inline" not in script and "unsafe-eval" not in script
              and "*" not in script and "http:" not in script, script)
        check(g, f"framing blocked on {u}", h.get("X-Frame-Options") == "DENY" or "frame-ancestors 'none'" in csp, h)
        check(g, f"nosniff on {u}", h.get("X-Content-Type-Options") == "nosniff", h)
        check(g, f"no referrer on {u}", h.get("Referrer-Policy") == "no-referrer", h)
        check(g, f"no server version on {u}", not re.search(r"\d", h.get("Server", "")) and "X-Powered-By" not in h,
              h.get("Server"))
        if "/i/" not in u:
            check(g, f"no outside images on {u}", "img-src" not in csp, csp)


def check_cookies(app):
    g = "cookies"
    for serverless in (False, True):
        app.config["SERVERLESS"] = serverless
        app.config["SESSION_COOKIE_SECURE"] = serverless
        c = app.test_client()
        r = c.get("/login", base_url="https://feeds.example" if serverless else "http://localhost")
        cookie = r.headers.get("Set-Cookie", "")
        mode = "on Vercel" if serverless else "locally"
        check(g, f"session cookie HttpOnly {mode}", "HttpOnly" in cookie, cookie)
        check(g, f"session cookie SameSite {mode}", re.search(r"SameSite=(Lax|Strict)", cookie), cookie)
        if serverless:
            check(g, "session cookie Secure on Vercel", "Secure" in cookie, cookie)
            check(g, "HSTS on Vercel", "max-age=" in r.headers.get("Strict-Transport-Security", ""),
                  r.headers.get("Strict-Transport-Security"))
    app.config["SERVERLESS"] = False
    app.config["SESSION_COOKIE_SECURE"] = False


# POST routes that change nothing (they grade a quiz), so need no CSRF token.
READ_ONLY_POSTS = {"quiz_day", "briefing_quiz", "history_quiz", "range_quiz_show", "cron_work"}


def check_csrf(app, base, fid):
    g = "csrf"
    posts = sorted({(r.endpoint, r.rule) for r in app.url_map.iter_rules() if "POST" in r.methods})
    sample = {"/source/<int:feed_id>": f"/source/{fid}", "/quiz/r/<int:qid>": "/quiz/r/1",
              "/quiz/<quiz_date>": "/quiz/2001-01-01", "/quiz/briefing/<brief_date>": "/quiz/briefing/2001-01-01",
              "/quiz/history/<quiz_date>": "/quiz/history/2001-01-01",
              "/i/<int:item_id>/translate": "/i/1/translate"}
    for endpoint, rule in posts:
        if endpoint in READ_ONLY_POSTS:
            continue
        url = sample.get(rule, rule)
        if "<" in url:
            check(g, f"{rule}: no sample URL to test", False, "add one to sectest")
            continue
        s, tok = session_with_csrf(base)
        data = {"action": "hide", "username": "demo", "password": "demo-password", "name": "x",
                "query": "/", "url": "https://ok.example/feed", "cat": "news", "from": "1900", "to": "1910"}
        r = s.post(base + url, data=data, allow_redirects=False)
        check(g, f"POST {rule} without a token is refused", r.status_code in (400, 403), f"HTTP {r.status_code}")
        r = s.post(base + url, data=dict(data, csrf="forged-" + tok[:8]), allow_redirects=False)
        check(g, f"POST {rule} with a wrong token is refused", r.status_code in (400, 403), f"HTTP {r.status_code}")
    # The real token still works (so the checks above aren't passing by accident).
    s, tok = session_with_csrf(base, f"/source/{fid}?action=hide")
    r = s.post(base + f"/source/{fid}", data={"action": "hide", "csrf": tok, "next": "/"}, allow_redirects=False)
    check(g, "a genuine form still works", r.status_code in (302, 303), f"HTTP {r.status_code}")


def check_xss(base, urls):
    g = "xss"
    raw = re.compile(r"<script>alert|<img src=x onerror|<svg onload|</title><script>", re.I)
    for u in urls:
        html = requests.get(base + u).text
        check(g, f"no unescaped payload in {u}", not raw.search(html), raw.search(html) and
              html[max(0, raw.search(html).start() - 80):raw.search(html).end() + 40])
        bad = re.findall(r'(?:href|src|action)\s*=\s*["\']?\s*(?:javascript|data|vbscript):[^"\'> ]*', html, re.I)
        check(g, f"no javascript: or data: links in {u}", not bad, bad[:3])
        check(g, f"no template evaluation in {u}", f"49{MARK}" not in html, "{{7*7}} was evaluated")
    params = ["q", "from", "to", "src", "sort", "seed", "cat", "type", "lang", "topic", "page", "zoom", "next",
              "action", "in", "back", "at", "read"]
    for p in params:
        for pay in PAYLOADS:
            for path in ("/", "/settings", "/source/1", "/i/1", "/today/read"):
                r = requests.get(base + path, params={p: pay})
                hit = raw.search(r.text)
                check(g, f"reflected {p} on {path} escaped", not hit, hit and r.text[hit.start() - 60:hit.end() + 20])
                if r.status_code >= 500:
                    check(g, f"reflected {p} on {path} no server error", False, r.status_code)


def check_xss_browser(base, urls, out):
    """Load every page in Chromium with the CSP off; any alert() means an escaping bug."""
    script = os.path.join(HERE, "xss_browser.js")
    try:
        res = subprocess.run(["node", script, base, json.dumps(urls), MARK], capture_output=True, text=True,
                             timeout=600, cwd=os.path.join(ROOT, "uitest"))
    except (OSError, subprocess.TimeoutExpired) as e:
        check("xss", "browser check ran", False, e)
        return
    try:
        found = json.loads(res.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        check("xss", "browser check ran", False, res.stderr[-400:])
        return
    check("xss", f"no script ran in a browser on {len(urls)} pages (CSP off)", not found, found)


def check_sqli(base, fid):
    g = "sql injection"
    errs = re.compile(r"syntax error|sqlite3?\.|psycopg|OperationalError|ProgrammingError|unterminated|Traceback", re.I)
    params = ["q", "from", "to", "src", "sort", "seed", "cat", "type", "lang", "topic", "page", "zoom", "dir"]
    for p in params:
        for pay in SQLI:
            for path in ("/", "/feeds", "/c/news"):
                r = requests.get(base + path, params={p: pay})
                check(g, f"{path}?{p}= survives {pay!r}", r.status_code < 500 and not errs.search(r.text),
                      f"HTTP {r.status_code} {errs.search(r.text) and errs.search(r.text).group(0)}")
    # (A plain "or" is search syntax, so these use SQL-only tricks.)
    for pay in ["zzzqqq'--", "zzzqqq' ) UNION SELECT 1--", "zzzqqq%' AND '%'='", "zzzqqq\\' AND 1=1--"]:
        n = len(re.findall(r'<a class="h" href="/i/', requests.get(base + "/", params={"q": pay}).text))
        check(g, f"search {pay!r} matches nothing extra", n == 0, f"{n} results")
    for path in ["/f/1%20OR%201=1", "/i/1'", "/today/2001-01-01'--", "/quiz/2001-01-01'", "/source/1;--"]:
        r = requests.get(base + path)
        check(g, f"{path} is a plain 404", r.status_code == 404, f"HTTP {r.status_code}")


def check_redirects(base, fid):
    g = "open redirect"
    for nxt in EVIL_NEXT:
        s, tok = session_with_csrf(base, f"/source/{fid}?action=hide")
        r = s.post(base + f"/source/{fid}", data={"action": "hide", "csrf": tok, "next": nxt}, allow_redirects=False)
        loc = r.headers.get("Location", "")
        local = loc.startswith("/") and not loc.startswith("//") and "\\" not in loc and "evil" not in loc
        check(g, f"/source next={nxt!r} stays on the site", local, loc)
        s, tok = session_with_csrf(base, "/")
        r = s.post(base + "/views", data={"csrf": tok, "name": "v", "query": nxt}, allow_redirects=False)
        loc = r.headers.get("Location", "")
        check(g, f"/views query={nxt!r} stays on the site", not loc or (loc.startswith("/") and not loc.startswith("//")
              and "evil" not in loc), loc)
    r = requests.get(base + "//evil.example/", allow_redirects=False)
    check(g, "//evil.example path doesn't redirect off-site", "evil" not in r.headers.get("Location", ""),
          r.headers.get("Location"))


def check_auth(base, path):
    g = "accounts"
    from feedsapp import db
    conn = db.connect(path)
    h = conn.execute("SELECT pw_hash FROM users WHERE username = 'demo'").fetchone()[0]
    check(g, "passwords stored as slow hashes", h.startswith(("scrypt:", "pbkdf2:")) and "demo-password" not in h, h[:20])
    conn.close()
    s, tok = session_with_csrf(base)
    a = s.post(base + "/login", data={"csrf": tok, "action": "login", "username": "nosuchuser", "password": "x" * 9}).text
    s, tok = session_with_csrf(base)
    b = s.post(base + "/login", data={"csrf": tok, "action": "login", "username": "demo", "password": "x" * 9}).text
    msg = lambda t: re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", re.sub(r"(?s)<style.*?</style>", "", t)))[:3000]
    check(g, "same answer for unknown user and wrong password", "Wrong username or password" in msg(a)
          and "Wrong username or password" in msg(b), "messages differ")
    # Session fixation: the session cookie must change at login.
    s, tok = session_with_csrf(base)
    before = s.cookies.get("session")
    s.post(base + "/login", data={"csrf": tok, "action": "login", "username": "demo", "password": "demo-password"})
    check(g, "session changes at login", s.cookies.get("session") and s.cookies.get("session") != before)
    check(g, "logged in after a correct password", "demo" in s.get(base + "/settings").text)
    r = s.get(base + "/logout", allow_redirects=False)
    check(g, "logout can't be triggered by a GET (e.g. an <img>)", r.status_code in (404, 405), f"HTTP {r.status_code}")
    # Lockout after repeated failures.
    for _ in range(11):
        s2, tok = session_with_csrf(base)
        last = s2.post(base + "/login", data={"csrf": tok, "action": "login", "username": "lockme", "password": "y" * 9}).text
    check(g, "login locks after 10 failures", "Too many failed logins" in last, msg(last)[:200])
    s3, tok = session_with_csrf(base)
    r = s3.post(base + "/login", data={"csrf": tok, "action": "register", "username": "shortpw", "password": "short",
                                        "password2": "short"})
    check(g, "short passwords refused", "at least 8" in r.text, msg(r.text)[:200])


def check_cron(base):
    g = "cron endpoint"
    for name, hdrs, params in [("no secret", {}, {}), ("wrong secret", {"Authorization": "Bearer nope"}, {}),
                               ("secret in the URL", {}, {"secret": "test-cron-secret-123456"}),
                               ("secret without Bearer", {"Authorization": "test-cron-secret-123456"}, {}),
                               ("prefix of the secret", {"Authorization": "Bearer test-cron"}, {})]:
        r = requests.post(base + "/cron/work", headers=hdrs, params=params)
        check(g, f"{name} is refused (and the page looks absent)", r.status_code == 404, f"HTTP {r.status_code}")


def check_misc(base):
    g = "misc"
    for p in ["/.env", "/.git/config", "/feeds.db", "/app.py", "/feedsapp/config.py", "/static/../app.py",
              "/%2e%2e/%2e%2e/etc/passwd", "/settings.json", "/backup.sql"]:
        r = requests.get(base + p)
        check(g, f"{p} not served", r.status_code == 404 and "SECRET" not in r.text and "import " not in r.text,
              f"HTTP {r.status_code}")
    r = requests.post(base + "/submit", data={"url": "https://a.example/" + "x" * (20 * 1024 * 1024)})
    check(g, "20 MB form body refused", r.status_code == 413, f"HTTP {r.status_code}")
    r = requests.get(base + "/no/such/page")
    check(g, "404 page shows no internals", "Traceback" not in r.text and "werkzeug" not in r.text.lower())
    r = requests.request("TRACE", base + "/")
    check(g, "TRACE not allowed", r.status_code in (404, 405), f"HTTP {r.status_code}")
    r = requests.get(base + "/", headers={"Host": "evil.example"})
    check(g, "a forged Host header isn't echoed into links", "evil.example" not in r.text)


def check_ssrf():
    """The outgoing HTTP client must refuse private, loopback, link-local and
    cloud-metadata addresses, other schemes, and redirects into them."""
    g = "ssrf"
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from feedsapp import polite

    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
            self.end_headers()

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), Redirect)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    client = polite.PoliteClient(min_interval=0, respect_robots=False, timeout=3)
    targets = ["http://127.0.0.1/", "http://localhost/", "http://[::1]/", "http://10.0.0.1/", "http://192.168.1.1/",
               "http://172.16.0.1/", "http://169.254.169.254/latest/meta-data/", "http://0.0.0.0/",
               "http://2130706433/", "http://0x7f000001/", "http://127.1/", "file:///etc/passwd",
               "ftp://example.com/", "gopher://127.0.0.1/"]
    for t in targets:
        try:
            r = client.get(t)
            ok = False
            detail = f"fetched, HTTP {r.status_code}"
        except Exception as e:      # refused: what we want
            ok = isinstance(e, getattr(polite, "BlockedURL", ()))
            detail = f"{type(e).__name__}: {e}"
        check(g, f"refuses {t}", ok, detail)
    # A public-looking URL is fine to try; a redirect from an allowed host into
    # a private one must be refused. The test server itself is on loopback, so
    # allow loopback for this one call only.
    getattr(polite, "ALLOW_PRIVATE_FOR_TESTS", set()).add("127.0.0.1")
    try:
        client.get(f"http://127.0.0.1:{srv.server_address[1]}/")
        check(g, "refuses a redirect into the metadata address", False, "followed it")
    except Exception as e:
        check(g, "refuses a redirect into the metadata address", isinstance(e, getattr(polite, "BlockedURL", ())), e)
    finally:
        getattr(polite, "ALLOW_PRIVATE_FOR_TESTS", set()).discard("127.0.0.1")
        srv.shutdown()


# ---------------------------------------------------------------- static checks

SECRET_PATTERNS = [
    ("Anthropic key", r"sk-ant-[A-Za-z0-9_-]{20,}"),
    ("database URL with a password", r"postgres(?:ql)?://[^:\s/]+:[^@\s/]{6,}@(?!127\.0\.0\.1|localhost)"),
    ("GitHub token", r"gh[pousr]_[A-Za-z0-9]{30,}"),
    ("AWS key", r"AKIA[0-9A-Z]{16}"),
    ("private key", r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    ("Vercel token", r"\bvc[a-z]?_[A-Za-z0-9]{20,}"),
    ("Slack token", r"xox[baprs]-[A-Za-z0-9-]{10,}"),
]


def check_static(quick):
    g = "code"
    r = subprocess.run([sys.executable, "-m", "bandit", "-q", "-r", "feedsapp", "app.py", "scripts", "-ll", "-f", "json"],
                       cwd=ROOT, capture_output=True, text=True)
    try:
        issues = json.loads(r.stdout)["results"]
    except (ValueError, KeyError):
        issues = [{"issue_text": r.stderr[-300:], "filename": "?", "line_number": 0, "test_id": "?"}]
    for i in issues:
        check(g, f"bandit {i['test_id']} {i['filename']}:{i['line_number']}", False, i["issue_text"])
    check(g, "bandit: no medium/high findings", not issues, f"{len(issues)} findings")
    tpl = subprocess.run(["grep", "-rnE", r"\|\s*safe\b|Markup\(|autoescape false", "templates", "feedsapp"],
                         cwd=ROOT, capture_output=True, text=True).stdout.strip()
    check(g, "templates never switch escaping off", not tpl, tpl)
    sql = []
    for dirpath, _, files in os.walk(os.path.join(ROOT, "feedsapp")):
        for f in files:
            if f.endswith(".py"):
                text = open(os.path.join(dirpath, f)).read()
                for m in re.finditer(r'execute\(\s*f"[^"]*\{([^}]+)\}', text):
                    if re.search(r"request|args|form|values", m.group(1)):
                        sql.append(f"{f}: {m.group(0)[:100]}")
    check(g, "no request values formatted into SQL", not sql, sql)
    gi = open(os.path.join(ROOT, ".gitignore")).read()
    check(g, ".env and databases are git-ignored", ".env" in gi and re.search(r"\*\.db|feeds\.db", gi), gi)
    # Secret scan over every commit, not just the current files.
    log = subprocess.run(["git", "log", "-p", "--all", "--no-color"], cwd=ROOT, capture_output=True, text=True,
                         errors="replace").stdout
    for name, pat in SECRET_PATTERNS:
        hits = {m.group(0)[:12] + "…" for m in re.finditer(pat, log)}
        check("secrets", f"no {name} in the git history", not hits, sorted(hits)[:3])
    if quick:
        return
    r = subprocess.run([sys.executable, "-m", "pip_audit", "-r", "requirements.txt", "--progress-spinner", "off",
                        "-f", "json"], cwd=ROOT, capture_output=True, text=True, timeout=600)
    try:
        deps = json.loads(r.stdout)["dependencies"]
        vulns = [f"{d['name']} {d['version']}: {v['id']}" for d in deps for v in d.get("vulns", [])]
        check("dependencies", "pip-audit: no known vulnerabilities", not vulns, vulns)
    except (ValueError, KeyError):
        check("dependencies", "pip-audit ran", False, (r.stderr or r.stdout)[-400:])
    r = subprocess.run(["npm", "audit", "--json"], cwd=os.path.join(ROOT, "uitest"), capture_output=True, text=True,
                       timeout=300)
    try:
        n = json.loads(r.stdout)["metadata"]["vulnerabilities"]
        bad = {k: v for k, v in n.items() if k in ("moderate", "high", "critical") and v}
        check("dependencies", "npm audit (harness tools): no moderate+ vulnerabilities", not bad, bad)
    except (ValueError, KeyError):
        check("dependencies", "npm audit ran", False, r.stderr[-300:])


# ---------------------------------------------------------------- main

def main():
    quick = "--quick" in sys.argv
    out = os.path.join(HERE, "out")
    os.makedirs(out, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="feeds-sec-")
    path = os.path.join(tmp, "sec.db")
    info = demo_db.build(path)
    fid, hid = plant_hostile_data(path)
    app, server, base = start_app(path)
    urls = pages(info, fid, hid)
    try:
        check_headers(base, urls)
        check_cookies(app)
        check_csrf(app, base, fid)
        check_xss(base, urls)
        check_xss_browser(base, urls, out)
        check_sqli(base, fid)
        check_redirects(base, fid)
        check_auth(base, path)
        check_cron(base)
        check_misc(base)
        check_ssrf()
    finally:
        server.shutdown()
    check_static(quick)

    failed = [r for r in RESULTS if not r[2]]
    lines = [f"{len(RESULTS) - len(failed)}/{len(RESULTS)} security checks passed", ""]
    groups = {}
    for g, n, ok, d in RESULTS:
        groups.setdefault(g, [0, 0])[0 if ok else 1] += 1
    lines += [f"  {g:<16} {p} passed, {f} failed" for g, (p, f) in groups.items()] + [""]
    lines += [f"FAIL [{g}] {n}\n     {d}" for g, n, ok, d in failed]
    report = "\n".join(lines) + "\n"
    open(os.path.join(out, "report.txt"), "w").write(report)
    print(report)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
