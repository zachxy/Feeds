"""Server-rendered pages. No JavaScript."""
import logging
import random
import re
import secrets
from urllib.parse import quote
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone

from flask import (Flask, abort, g, redirect, render_template, request, session, url_for)

from . import accounts, areas, briefing, translate, briefquiz, browse, config, db, hdate, lang as langs, llm, quiz, reader, speedread, topics
from .items import KINDS, SOURCES

log = logging.getLogger(__name__)
NAV = ["news", "satire", "science", "tech", "local"]
# Speed reader choices, in words a minute.
READ_SPEEDS = [150, 200, 250, 300, 350, 400, 500, 600, 700, 800, 1000, 1200, 1500, 1800, 2000, 2500, 3000]

FEED_SORTS = {
    "name": "lower(f.title)", "site": "f.site_url", "category": "f.category",
    "items": "item_count", "updated": "f.last_item_at", "status": "f.status",
}
RECENT_SECONDS = 7 * 86400


_SAFE_URL = re.compile(r"^(?:https?://[^\s/?#\\]+[^\s\\]*|/(?![/\\])[^\s\\]*)$", re.I)


def safe_url(u):
    """u if it is an http(s) URL or a site path, else '' (rendered as no link)."""
    u = str(u or "").strip()
    return u if _SAFE_URL.match(u) else ""


def hide_server_version():
    """The built-in server (python app.py) names itself and its Python version
    in every response; say only "feeds". (Vercel uses its own server.)"""
    from werkzeug.serving import WSGIRequestHandler
    WSGIRequestHandler.server_version = "feeds"
    WSGIRequestHandler.sys_version = ""


def reader_back(u):
    """A 'keep speed-reading' link from an article page: only a speed-reader
    page on this site (…/read, or a list with read=1)."""
    u = safe_url(u)
    if not u.startswith("/") or len(u) > 2000:
        return ""
    path, _, query = u.partition("?")
    return u if path.endswith("/read") or "read=1" in query.split("&") else ""


def int_arg(name, default=0, lo=0, hi=100000):
    try:
        return max(lo, min(hi, int(request.args.get(name, default))))
    except (TypeError, ValueError):
        return default


def time_ago(ts, now=None):
    if not ts:
        return "never"
    s = max(0, (now or int(time.time())) - int(ts))
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{s // 60} min ago"
    if s < 86400:
        return f"{s // 3600} hr ago"
    d = s // 86400
    return f"{d} day{'s' if d != 1 else ''} ago"


def when(r):
    """Relative time for fresh timestamped headlines, else the date at its precision."""
    if r["precision"] == "second" and r["published_at"] and time.time() - r["published_at"] < RECENT_SECONDS:
        return time_ago(r["published_at"])
    return hdate.format_row(r)


SETUP_HELP = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>feeds: setup needed</title><body style="font-family:system-ui,sans-serif;margin:8px;max-width:45em">
<h1 style="font-size:18px">feeds can't start yet</h1><p>{}</p>
<p>On Vercel, Feeds needs a PostgreSQL database: add one under Storage (Neon), make sure its
connection string is in the <code>DATABASE_URL</code> environment variable, and redeploy.
See "Deploy your own copy (Vercel)" in the README.</p></body>"""


def setup_error_app(message):
    """A one-page app that explains a setup problem instead of crashing."""
    app = Flask(__name__)

    @app.route("/", defaults={"_p": ""})
    @app.route("/<path:_p>")
    def explain(_p):
        from markupsafe import escape
        return SETUP_HELP.format(escape(message)), 503

    return app


def create_app(db_path=None):
    if config.serverless() and not db_path:
        if not (config.env("DATABASE_URL") or "").startswith("postgres"):
            return setup_error_app("DATABASE_URL is not set to a PostgreSQL connection string. "
                                   "A serverless host has no lasting disk, so the SQLite file can't be used.")
        try:
            c = db.connect()
            db.init(c)
            c.close()
        except Exception as e:
            log.exception("database setup failed")
            return setup_error_app(f"The database could not be opened ({type(e).__name__}). "
                                   "Check that DATABASE_URL is right and the database is running.")
    app = Flask(__name__, template_folder=config.BASE_DIR + "/templates",
                static_folder=config.BASE_DIR + "/static", static_url_path="/static")
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 365 * 86400   # the two font files never change
    app.config["SERVERLESS"] = config.serverless()
    app.config["DB_PATH"] = db_path
    app.config.setdefault("QUIZ_SYNC", False)      # tests: generate quizzes inline
    app.config.setdefault("QUIZ_ASK", None)        # tests: fake LLM
    app.config.setdefault("READER_CLIENT", None)   # HTTP client for Wikipedia / Chronicling America text
    app.config["RANGE_QUIZ_DAILY_LIMIT"] = int(config.env("RANGE_QUIZ_DAILY_LIMIT", "20"))
    app.jinja_env.filters["ago"] = time_ago
    app.jinja_env.filters["when"] = when
    app.jinja_env.filters["hdate"] = hdate.format_row
    app.jinja_env.filters["topic_label"] = topics.label
    # Links and images from feeds and archives are outside data: only
    # http(s) (or a path on this site) may become an href, so a feed can't
    # plant a javascript: or data: link. Images must be https.
    app.jinja_env.filters["safe_url"] = safe_url
    app.jinja_env.filters["safe_img"] = lambda u: safe_url(u) if str(u or "").strip().lower().startswith("https://") else ""
    app.jinja_env.globals["AREA_TREE"] = areas.tree()
    app.jinja_env.globals["TR_SERVICE"] = translate.service_name()
    app.jinja_env.globals.update(NAV=NAV, CATEGORIES=config.CATEGORIES, KINDS=KINDS,
                                 SOURCES=SOURCES, SORTS=browse.SORTS, ZOOMS=[z for z, _ in browse.ZOOMS],
                                 csrf_token=accounts.csrf_token, current_user=accounts.current_user,
                                 TOPIC_LABELS=topics.LABELS, topic_label=topics.label,
                                 DATE_LINKS=browse.DATE_LINKS, MAX_COUNT=browse.MAX_COUNT)
    def today_label():
        from .jobs import local_today
        d = local_today()
        return f"{d:%A}, {d:%B} {d.day}, {d.year}"

    def by_when(entries, sort):
        """Split a list page's entries into time bands ("This hour", "1–6 hours
        ago", "1960s"…) for newspaper-style section headings. Random and
        best-match orders have no time order, so they stay one block."""
        if sort in ("random", "best"):
            return [("", list(entries))]
        now, groups = int(time.time()), []
        for e in entries:
            if e[0] != "gap":                    # a gap note stays in the band before it
                label = speedread.section_for(e[1], now)
                if not groups or label != groups[-1][0]:
                    groups.append((label, []))
            elif not groups:
                groups.append(("", []))
            groups[-1][1].append(e)
        return [(l[:1].upper() + l[1:], es) for l, es in groups]

    app.jinja_env.globals.update(today_label=today_label, by_when=by_when)
    executor = ThreadPoolExecutor(max_workers=1)

    c = db.connect(db_path)
    db.init(c)
    app.secret_key = db.secret_key(c)
    db.check_size(c, db_path)
    c.close()
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      PERMANENT_SESSION_LIFETIME=365 * 86400,
                      SESSION_COOKIE_SECURE=app.config["SERVERLESS"],
                      MAX_CONTENT_LENGTH=256 * 1024)   # every form is a few short fields   # Vercel is https-only

    def conn():
        if "conn" not in g:
            g.conn = db.connect(app.config["DB_PATH"])
        return g.conn

    @app.teardown_appcontext
    def close(_exc):
        c = g.pop("conn", None)
        if c is not None:
            c.close()

    @app.before_request
    def csrf():
        session.permanent = True
        if request.method == "POST" and request.endpoint in (
                "login", "logout", "settings", "views", "range_quiz", "source", "submit", "set_areas", "translate_article", "translate_pref"):
            accounts.check_csrf()

    @app.after_request
    def headers(resp):
        # Article pages show the publisher's own images (https only); no
        # other page loads anything from elsewhere.
        img = " img-src https:;" if request.endpoint == "item" else ""
        # The speed reader is the one page that runs a script: its own
        # inline one, allowed by a fresh nonce.
        script = f" script-src 'nonce-{g.nonce}';" if "nonce" in g else ""
        resp.headers.setdefault("Content-Security-Policy",
                                "default-src 'none';" + img + script + " style-src 'unsafe-inline'; font-src 'self'; form-action 'self'")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        if app.config["SERVERLESS"] or request.is_secure:
            resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        return resp

    # ------------------------------------------------------------ lists

    def my_prefs():
        if "prefs" not in g:
            g.prefs = accounts.get_prefs(conn(), accounts.current_user())
        return g.prefs

    app.jinja_env.globals["my_prefs"] = my_prefs

    def hidden_filter(hidden):
        if not hidden:
            return []
        return [("(i.feed_id IS NULL OR i.feed_id NOT IN (%s))" % ",".join("?" * len(hidden)), hidden)]

    def list_page(heading, extra=None, fixed_cat=None, keep=None, intro=None, feed=None,
                  template="list.html", **more_ctx):
        b = browse.Browse(request.args, fixed_cat=fixed_cat, keep=keep, dialect=conn().dialect)
        zoom = request.args.get("zoom")
        hidden = [] if feed is not None else my_prefs()["hidden"]   # a source's own page shows it
        extra = list(extra or []) + hidden_filter(hidden)
        ctx = dict(b=b, heading=heading, intro=intro, feed=feed, zoom=None, items=[], more=False, total=None,
                   nearest=None, new_seed=random.randrange(1, 2 ** 31), save_query=_save_query(),
                   languages=languages(), topic_counts=topic_counts(), hidden_count=len(hidden),
                   **more_ctx)
        if b.errors:
            return render_template(template, **ctx)
        ctx["facets"] = facet_options(b, extra)
        if zoom in dict(browse.ZOOMS):
            rows, truncated = browse.zoom_counts(conn(), b, zoom, extra)
            ctx.update(zoom=zoom, zoom_rows=rows, zoom_truncated=truncated)
            return render_template(template, **ctx)
        rows, more = b.items(conn(), extra)
        if my_prefs()["translate"]:
            rows = translate.apply(conn(), rows)
        if request.args.get("read") == "1":
            return headline_reader(b, heading, rows, more)
        ctx["read_url"] = request.path + b.qs(read=1) if rows else None
        total = len(rows) if not more and b.page == 1 else b.count(conn(), extra)
        ctx.update(items=browse.with_gaps(rows, b.sort), more=more, total=total)
        if not rows and b.page == 1:
            before, after = b.neighbours(conn(), extra)
            ctx["nearest"] = [(label, r, b.qs(**dict(zip(("from", "to"), browse.period_link_for(r)), page=None)))
                              for label, r in (("earlier", before), ("later", after)) if r]
        return render_template(template, **ctx)

    def headline_reader(b, heading, rows, more):
        """This page of the list in the speed reader, one headline after another."""
        g.nonce = secrets.token_urlsafe(16)
        first = (b.page - 1) * browse.PER_PAGE + 1
        segments = speedread.headline_segments(rows, b.sort, when, KINDS, first)
        reader_url = request.path + b.qs(read=1)
        nxt = request.path + b.qs(read=1, page=b.page + 1, play=1) if more else ""
        words = sum(len(s["text"].split()) for s in segments)
        label = f"{heading}, headlines {first}–{first + len(rows) - 1}" if rows else heading
        return render_template("read.html", segments=segments, words=words, SPEEDS=READ_SPEEDS, nonce=g.nonce,
                               title=label, unit="headline", back_url=request.path + b.qs(),
                               reader_url=reader_url, next_url=nxt, next_label=f"next {browse.PER_PAGE} headlines",
                               start=int_arg("at", 0, 0, max(0, len(segments) - 1)),
                               autoplay=request.args.get("play") == "1", page_title=f"speed-read {heading}")

    def facet_options(b, extra):
        """Menu choices with counts under the current filters. A choice with
        nothing is left out unless it is the one in use."""
        f = browse.facet_counts(conn(), b, extra)
        cats, tops, kinds, lns = f.get("cat", {}), f["topic"], f["type"], f["lang"]
        return {
            "cat": [(c, cats.get(c, 0)) for c in config.CATEGORIES if cats.get(c) or c == b.cat],
            "topic": [(k, topics.label(k), tops.get(k, 0)) for k in topics.KEYS if tops.get(k) or k == b.topic],
            "type": kinds,
            "lang": sorted(((c, langs.name(c), n) for c, n in lns.items() if c != "und"),
                           key=lambda x: -x[2]) + ([(b.lang, langs.name(b.lang), 0)] if b.lang and b.lang not in lns else []),
            "total_kinds": sum(kinds.values()),
        }

    def languages():
        """[(code, name, count)] for the language menu; counted at most every
        10 minutes, since it scans the whole items table."""
        cached = app.config.get("_LANGS")
        if cached and time.time() - cached[0] < 600:
            return cached[1]
        out = [(c, langs.name(c), n) for c, n in langs.available(conn())]
        app.config["_LANGS"] = (time.time(), out)
        return out

    def topic_counts():
        """[(key, label, count)] for the topic menus, counted every 10 minutes."""
        cached = app.config.get("_TOPICS")
        if cached and time.time() - cached[0] < 600:
            return cached[1]
        out = [(k, topics.label(k), n) for k, n in topics.available(conn())]
        app.config["_TOPICS"] = (time.time(), out)
        return out

    def _save_query():
        args = [(k, v) for k, v in request.args.items(multi=True) if k not in ("page", "zoom") and v]
        from urllib.parse import urlencode
        return request.path + ("?" + urlencode(args) if args else "")

    @app.route("/")
    def home():
        return list_page("latest")

    @app.route("/c/<name>")
    def category(name):
        if name not in config.CATEGORIES:
            abort(404)
        intro = None
        if name == "satire":
            intro = "Everything on this page is satire: jokes written to look like news. None of it is true reporting."
        if name == "local":
            return local_page()
        return list_page(name, fixed_cat=name, intro=intro)

    def local_page():
        """Local news for the areas the visitor follows (picked here or in
        settings; with "wider", also the region and national news around
        them), one area (?area=), or everything local (?all=1)."""
        prefs = my_prefs()
        chosen, wider = prefs["areas"], prefs["wider"]
        one, everything = request.args.get("area"), request.args.get("all") == "1"
        pick = request.args.get("pick") == "1" or (not chosen and not one and not everything)
        mine = bool(chosen) and not one and not everything
        local = {"chosen": chosen, "wider": wider, "pick": pick, "showing_mine": mine,
                 "chosen_labels": [areas.label(k) for k in chosen],
                 "links": [(k, areas.label(k)) for k in areas.expand(chosen, wider)] if chosen
                 else [(k, l) for k, l, d in areas.tree() if d == 0]}
        if mine:
            extra = [areas.where(chosen, wider)]
        elif everything or not one:
            extra = [("(i.category = 'local' OR i.feed_id IN (SELECT id FROM feeds WHERE areas <> ''))", [])]
        else:
            extra = []          # ?area= is applied by the list's own area filter
        keep = {"all": "1"} if everything else None
        return list_page("local", extra=extra, keep=keep, local=local)

    @app.route("/areas", methods=["POST"])
    def set_areas():
        accounts.set_areas(conn(), accounts.current_user(), request.form.getlist("area"),
                           wider=request.form.get("wider") == "1")
        nxt = safe_url(request.form.get("next", ""))
        return redirect(nxt if nxt.startswith("/") else "/c/local")

    @app.route("/f/<int:feed_id>")
    def feed(feed_id):
        f = conn().execute("SELECT * FROM feeds WHERE id = ?", (feed_id,)).fetchone()
        if not f:
            abort(404)
        return list_page(f["title"] or f["url"], extra=[("i.feed_id = ?", (feed_id,))], feed=f)

    @app.route("/onthisday")
    def onthisday():
        today = datetime.now(timezone.utc).date()
        try:
            month = int(request.args.get("month", today.month))
            day = int(request.args.get("day", today.day))
            date(2000, month, day)
        except ValueError:
            abort(404)
        extra = [("i.month = ? AND i.day = ? AND i.precision IN ('day','second')", (month, day))]
        heading = f"on this day: {hdate.MONTHS[month - 1]} {day}"
        return list_page(heading, extra=extra, keep={"month": month, "day": day},
                         intro="Items dated this month and day, from every year on record.")

    @app.route("/my")
    def my():
        prefs = my_prefs()
        if not prefs["feeds"] and not prefs["cats"] and not prefs["topics"] and not prefs["areas"]:
            return render_template("my.html", prefs=prefs, empty=True)
        parts, params = [], []
        if prefs["topics"]:
            parts.append("i.topic IN (%s)" % ",".join("?" * len(prefs["topics"])))
            params += prefs["topics"]
        if prefs["feeds"]:
            parts.append("i.feed_id IN (%s)" % ",".join("?" * len(prefs["feeds"])))
            params += prefs["feeds"]
        if prefs["cats"]:
            parts.append("i.category IN (%s)" % ",".join("?" * len(prefs["cats"])))
            params += prefs["cats"]
        if prefs["areas"]:
            s, p = areas.where(prefs["areas"], prefs["wider"])
            parts.append(s)
            params += p
        return list_page("my feed", extra=[("(" + " OR ".join(parts) + ")", params)],
                         template="my.html", prefs=prefs, empty=False)

    # ------------------------------------------------------------ reader view

    def reader_client():
        if app.config["READER_CLIENT"] is None:
            from .polite import PoliteClient
            # Documented APIs only (Wikipedia, Library of Congress); one request
            # a second per host, and a short timeout because a reader is waiting.
            app.config["READER_CLIENT"] = PoliteClient(min_interval=1.0, respect_robots=False,
                                                       timeout=8, max_bytes=5 * 1024 ** 2)
        return app.config["READER_CLIENT"]

    def publisher_client():
        if app.config.get("PUBLISHER_CLIENT") is None:
            from .polite import PoliteClient
            # Approved publishers' own article pages: robots.txt respected and
            # the usual 10 s per host, with a short timeout as a reader waits.
            app.config["PUBLISHER_CLIENT"] = PoliteClient(timeout=8, max_bytes=3 * 1024 ** 2)
        return app.config["PUBLISHER_CLIENT"]

    @app.route("/i/<int:item_id>")
    def item(item_id):
        i = conn().execute("SELECT i.*, f.title AS feed_title FROM items i LEFT JOIN feeds f ON f.id = i.feed_id"
                           " WHERE i.id = ?", (item_id,)).fetchone()
        if not i:
            abort(404)
        body = reader.get(conn(), i, reader_client(), publisher_client=publisher_client())
        credit, licence = None, None
        if body:
            lic = reader.licensed_credit(body["license"], i["link"])
            if lic:
                credit, licence = lic[0], (lic[1], lic[2])
            else:
                credit = reader.LICENSES.get(body["license"], "").format(
                    name=i["feed_title"] or i["source_name"] or "the publisher")
        before = conn().execute("SELECT i.*, f.title AS feed_title FROM items i LEFT JOIN feeds f ON f.id = i.feed_id"
                                " WHERE i.sort_key < ? OR (i.sort_key = ? AND i.id < ?)"
                                " ORDER BY i.sort_key DESC, i.id DESC LIMIT 5",
                                (i["sort_key"], i["sort_key"], i["id"])).fetchall()
        after = conn().execute("SELECT i.*, f.title AS feed_title FROM items i LEFT JOIN feeds f ON f.id = i.feed_id"
                               " WHERE i.sort_key > ? OR (i.sort_key = ? AND i.id > ?)"
                               " ORDER BY i.sort_key, i.id LIMIT 5",
                               (i["sort_key"], i["sort_key"], i["id"])).fetchall()
        # Translation: shown when asked for (?tr=en) or when the visitor
        # turned translations on, if one is stored; made by POST /i/<id>/translate.
        tr, tr_offer = None, translate.foreign(i["lang"])
        if tr_offer and (request.args.get("tr") == "en" or my_prefs()["translate"]) and request.args.get("tr") != "off":
            stored = translate.get(conn(), [i["id"]]).get(i["id"])
            tr = translate.as_dict(stored) if stored else None
        shown_body = dict(body, blocks=tr["blocks"]) if tr and tr["blocks"] and body else body
        return render_template("item.html", i=i, body=shown_body, credit=credit, licence=licence,
                               tr=tr, tr_offer=tr_offer, tr_wanted=request.args.get("tr") == "en",
                               tr_lang=langs.name(i["lang"]) if tr_offer else "",
                               tr_service=translate.service_name(), tr_google=translate.google_link(i["link"]) if safe_url(i["link"]) else "",
                               tr_msg=request.args.get("trmsg", ""),
                               back=reader_back(request.args.get("back", "")),
                               lazy=reader.lazy_kind(i),
                               nearby=list(reversed(before)) + [None] + list(after))

    @app.route("/i/<int:item_id>/translate", methods=["POST"])
    def translate_article(item_id):
        i = conn().execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        if not i:
            abort(404)
        body = reader.get(conn(), i, reader_client(), publisher_client=publisher_client())
        got, why = translate.translate_item(conn(), i, body["blocks"] if body else [])
        msg = {"limit": "limit", "failed": "failed", "partial": "partial"}.get(why, "")
        back = reader_back(request.form.get("back", ""))
        return redirect(f"/i/{item_id}?tr=en" + (f"&trmsg={msg}" if msg else "")
                        + (f"&back={quote(back, safe='')}" if back else ""))

    @app.route("/prefs/translate", methods=["POST"])
    def translate_pref():
        accounts.set_translate(conn(), accounts.current_user(), request.form.get("on") == "1")
        nxt = safe_url(request.form.get("next", ""))
        return redirect(nxt if nxt.startswith("/") else "/settings#translate")

    # ------------------------------------------------------------ feeds

    @app.route("/feeds")
    def feeds():
        sort = request.args.get("sort", "name")
        if sort not in FEED_SORTS:
            sort = "name"
        direction = "desc" if request.args.get("dir") == "desc" else "asc"
        rows = conn().execute(
            "SELECT f.*, (SELECT COUNT(*) FROM items i WHERE i.feed_id = f.id) AS item_count"
            f" FROM feeds f ORDER BY {FEED_SORTS[sort]} {direction.upper()}, f.id").fetchall()  # values are ? parameters  # nosec B608
        return render_template("feeds.html", feeds=rows, sort=sort, dir=direction)

    # ------------------------------------------------------------ quizzes

    def run_async(fn, *args):
        def job():
            c = db.connect(app.config["DB_PATH"])
            try:
                fn(c, *args)
            except Exception:
                log.exception("quiz generation failed")
            finally:
                c.close()
        if app.config["QUIZ_SYNC"]:
            job()
        elif app.config["SERVERLESS"]:
            pass        # no thread outlives the request; /cron/work writes pending quizzes
        else:
            executor.submit(job)

    def can_generate():
        return app.config["QUIZ_ASK"] is not None or llm.available()

    def local_date():
        """Today in the site's time zone (TZ_NAME), which the 6:00 quiz uses."""
        from .jobs import local_today
        return local_today().date()

    def past_daily():
        return conn().execute("SELECT quiz_date FROM quizzes WHERE kind = 'daily' AND status = 'ready'"
                              " ORDER BY quiz_date DESC LIMIT 60").fetchall()

    def show_quiz(q, questions, title, action, **extra):
        results = None
        if request.method == "POST" and q:
            results = []
            for qu in questions:
                raw = request.form.get(f"q{qu['id']}")
                results.append(int(raw) if raw in ("0", "1", "2", "3") else None)
        score = sum(1 for qu, ch in zip(questions, results or []) if ch == qu["answer_index"])
        return render_template("quiz.html", quiz=q, questions=questions, results=results, score=score,
                               title=title, action=action, past=past_daily(),
                               today=local_date().isoformat(), **extra)

    @app.route("/quiz")
    def quiz_today():
        today = local_date().isoformat()
        q, questions = quiz.load(conn(), today)
        writing = None
        if not q or q["status"] != "ready":
            # Today's isn't finished: show the latest finished one meanwhile.
            writing = len(questions) if q else None
            row = conn().execute("SELECT quiz_date FROM quizzes WHERE kind = 'daily' AND status = 'ready'"
                                 " ORDER BY quiz_date DESC LIMIT 1").fetchone()
            if row:
                q, questions = quiz.load(conn(), row["quiz_date"])
        title = f"news quiz for {q['quiz_date']}" if q else "news quiz"
        return show_quiz(q, questions, title, f"/quiz/{q['quiz_date']}" if q else "", daily=True,
                         writing=writing)

    @app.route("/today")
    @app.route("/today/<brief_date>")
    def today(brief_date=None):
        """The daily briefing: the latest one, or one date's."""
        if brief_date is not None and not briefing.DATE_RE.match(brief_date):
            abort(404)
        got = briefing.load(conn(), brief_date)
        if brief_date and not got:
            abort(404)
        past = briefing.dates(conn())
        if not got:
            return render_template("today.html", day=None, content=None, past=past)
        day, content, made_by = got
        stale = brief_date is None and day < local_date().isoformat()
        d = date.fromisoformat(day)
        written = sum(1 for sec in content["sections"] for st in sec["stories"] if st.get("written"))
        return render_template("today.html", day=day, content=content, made_by=made_by, past=past,
                               quiz=briefquiz.summary(conn(), day),
                               sources=briefing.source_rows(conn(), content), stale=stale,
                               pretty_day=f"{d:%A}, {d:%B} {d.day}, {d.year}", written=written)

    @app.route("/today/read")
    @app.route("/today/<brief_date>/read")
    def today_read(brief_date=None):
        """The briefing one word at a time (RSVP speed reading)."""
        if brief_date is not None and not briefing.DATE_RE.match(brief_date):
            abort(404)
        got = briefing.load(conn(), brief_date)
        if not got:
            abort(404)
        day, content, _ = got
        g.nonce = secrets.token_urlsafe(16)
        segments = briefing.reading_segments(content)
        words = sum(len(s["text"].split()) for s in segments)
        return render_template("read.html", segments=segments, words=words, SPEEDS=READ_SPEEDS,
                               nonce=g.nonce, title=content.get("title") or f"briefing for {day}",
                               unit="story", back_url=f"/today/{day}", reader_url=f"/today/{day}/read",
                               next_url="", next_label="", page_title=f"speed-read {day}",
                               start=int_arg("at", 0, 0, max(0, len(segments) - 1)),
                               autoplay=request.args.get("play") == "1")

    @app.route("/quiz/<quiz_date>", methods=["GET", "POST"])
    def quiz_day(quiz_date):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", quiz_date):
            abort(404)
        q, questions = quiz.load(conn(), quiz_date)
        if not q:
            abort(404)
        return show_quiz(q, questions, f"news quiz for {quiz_date}", request.path, daily=True)

    @app.route("/quiz/briefing", methods=["GET", "POST"])
    @app.route("/quiz/briefing/<brief_date>", methods=["GET", "POST"])
    def briefing_quiz(brief_date=None):
        """The quiz on a day's briefing: the latest ready one by default."""
        if brief_date is None:
            row = conn().execute("SELECT quiz_date FROM quizzes WHERE kind = ? AND status = 'ready'"
                                 " ORDER BY quiz_date DESC LIMIT 1", (briefquiz.KIND,)).fetchone()
            brief_date = row["quiz_date"] if row else None
        elif not briefing.DATE_RE.match(brief_date):
            abort(404)
        q, questions, made = briefquiz.load(conn(), brief_date) if brief_date else (None, [], None)
        if brief_date and not q and request.view_args.get("brief_date"):
            abort(404)
        title = f"quiz on the briefing for {brief_date}" if brief_date else "briefing quiz"
        return show_quiz(q, questions, title, f"/quiz/briefing/{brief_date}" if q else "",
                         briefing_quiz=True, made=made, brief_date=brief_date)

    @app.route("/quiz/history", methods=["GET", "POST"])
    @app.route("/quiz/history/<quiz_date>", methods=["GET", "POST"])
    def history_quiz(quiz_date=None):
        today = local_date()
        if quiz_date:
            try:
                d = date.fromisoformat(quiz_date)
            except ValueError:
                abort(404)
        else:
            d = today
        q, questions = quiz.load(conn(), d.isoformat(), "onthisday", f"{d:%m-%d}")
        if not q and d == today and can_generate():
            qid, status, created = quiz.ensure_quiz(conn(), "onthisday", f"{d:%m-%d}", d.isoformat())
            if created:
                w, p = quiz.onthisday_where(d.month, d.day, d.year)
                run_async(quiz.fill_history_quiz, qid, w, p, d.toordinal(), app.config["QUIZ_ASK"])
            q, questions = quiz.load_by_id(conn(), qid)
        elif not q and quiz_date:
            abort(404)
        title = f"this day in history: {hdate.MONTHS[d.month - 1]} {d.day}"
        return show_quiz(q, questions, title, request.path)

    @app.route("/quiz/range", methods=["GET", "POST"])
    def range_quiz():
        err = None
        if request.method == "POST":
            f, t = request.form.get("from", "").strip(), request.form.get("to", "").strip()
            try:
                lo = hdate.period_bounds(f)
                hi = hdate.period_bounds(t)
                if not lo or not hi:
                    raise hdate.DateError("give both a 'from' and a 'to' date")
            except hdate.DateError as e:
                err = str(e)
            else:
                lo, hi = lo[0], hi[1]
                params = f"{lo}..{hi}"
                today = date.today().isoformat()
                existing = conn().execute("SELECT id FROM quizzes WHERE kind='range' AND params=? AND quiz_date=?",
                                          (params, today)).fetchone()
                if existing:
                    return redirect(url_for("range_quiz_show", qid=existing[0]))
                start_of_day = int(datetime.combine(date.today(), datetime.min.time()).timestamp())
                made_today = conn().execute("SELECT COUNT(*) FROM quizzes WHERE kind='range' AND created_at >= ?",
                                            (start_of_day,)).fetchone()[0]
                if not can_generate():
                    err = "Quiz writing isn't set up on this server (no API key)."
                elif made_today >= app.config["RANGE_QUIZ_DAILY_LIMIT"]:
                    err = "The daily limit for new range quizzes is reached. Try again tomorrow."
                else:
                    qid, status, created = quiz.ensure_quiz(conn(), "range", params, today)
                    if created:
                        w, p = quiz.range_where(lo, hi)
                        run_async(quiz.fill_history_quiz, qid, w, p, lo % 2 ** 31 + hi % 997,
                                  app.config["QUIZ_ASK"])
                    return redirect(url_for("range_quiz_show", qid=qid))
        recent = conn().execute("SELECT id, params, quiz_date FROM quizzes WHERE kind='range' AND status='ready'"
                                " ORDER BY id DESC LIMIT 20").fetchall()
        recent = [(r["id"], _range_label(r["params"]), r["quiz_date"]) for r in recent]
        return render_template("range_quiz.html", err=err, recent=recent)

    def _range_label(params):
        try:
            lo, hi = map(int, params.split(".."))
        except ValueError:
            return params
        return f"{browse.label_for_key(lo)} to {browse.label_for_key(hi)}"

    @app.route("/quiz/r/<int:qid>", methods=["GET", "POST"])
    def range_quiz_show(qid):
        q, questions = quiz.load_by_id(conn(), qid)
        if not q or q["kind"] != "range":
            abort(404)
        return show_quiz(q, questions, "history quiz: " + _range_label(q["params"]), request.path)

    # ------------------------------------------------------------ accounts

    @app.route("/login", methods=["GET", "POST"])
    def login():
        err = None
        if request.method == "POST":
            user, pw = request.form.get("username", "").strip(), request.form.get("password", "")
            try:
                if request.form.get("action") == "register":
                    if pw != request.form.get("password2", ""):
                        raise accounts.AccountError("The two passwords don't match.")
                    uid = accounts.create_user(conn(), user, pw)
                else:
                    uid = accounts.authenticate(conn(), user, pw)
            except accounts.AccountError as e:
                err = str(e)
            else:
                row = conn().execute("SELECT username FROM users WHERE id = ?", (uid,)).fetchone()
                accounts.login(uid, row["username"])
                accounts.merge_cookie_prefs(conn(), accounts.current_user())
                return redirect("/my")
        return render_template("login.html", err=err)

    @app.route("/logout", methods=["POST"])
    def logout():
        session.clear()
        return redirect("/")

    @app.route("/settings", methods=["GET", "POST"])
    def settings():
        user = accounts.current_user()
        scope_cat = request.values.get("in", "")
        if scope_cat not in config.CATEGORIES:
            scope_cat = ""
        q = (request.values.get("q") or "").strip()[:80]
        msg = None
        if request.method == "POST":
            if "topics_form" in request.form:
                accounts.set_selection(conn(), user, topic_keys=request.form.getlist("topic"))
            if "cats_form" in request.form:
                accounts.set_selection(conn(), user, cats=request.form.getlist("cat"))
            if "feeds_form" in request.form:
                shown = [int(x) for x in request.form.getlist("shown") if x.isdigit()]
                chosen = [int(x) for x in request.form.getlist("feed") if x.isdigit() and int(x) in shown]
                accounts.set_selection(conn(), user, feeds=chosen, feed_scope=shown)
                hide = {int(x) for x in request.form.getlist("hide") if x.isdigit() and int(x) in shown}
                had = set(accounts.get_prefs(conn(), user)["hidden"])
                try:
                    for f in shown:
                        if f in hide and f not in had:
                            accounts.set_source(conn(), user, f, "hide")
                        elif f not in hide and f in had:
                            accounts.set_source(conn(), user, f, "unhide")
                except accounts.AccountError as e:
                    msg = str(e)
            msg = msg or "Saved."
        prefs = accounts.get_prefs(conn(), user)
        feeds = []
        if q:
            like = "%" + q.replace("%", "").replace("_", "") + "%"
            feeds = conn().execute(
                "SELECT id, title, url, site_url, category, status FROM feeds"
                " WHERE lower(title) LIKE lower(?) OR lower(site_url) LIKE lower(?) OR lower(url) LIKE lower(?)"
                " ORDER BY lower(title) LIMIT 100", (like, like, like)).fetchall()
        elif scope_cat:
            feeds = conn().execute("SELECT id, title, url, site_url, category, status FROM feeds"
                                   " WHERE category = ? ORDER BY lower(title)", (scope_cat,)).fetchall()
        named = {}
        ids = sorted(set(prefs["feeds"]) | set(prefs["hidden"]))
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            for r in conn().execute("SELECT id, title, url FROM feeds WHERE id IN (%s)"
                                    % ",".join("?" * len(chunk)), chunk):  # values are ? parameters  # nosec B608
                named[r["id"]] = r["title"] or r["url"]
        return render_template("settings.html", prefs=prefs, feeds=feeds, scope_cat=scope_cat, q=q,
                               msg=msg, named=named, topic_counts=topic_counts(),
                               cookie_limit=accounts.MAX_COOKIE_FEEDS)

    def _back(default="/"):
        nxt = request.values.get("next", "")
        return nxt if accounts.valid_view_query(nxt) else default

    @app.route("/source/<int:feed_id>", methods=["GET", "POST"])
    def source(feed_id):
        """Add a source to my feed, take it out, hide it everywhere or show it
        again. GET asks first (links on headlines); the form POSTs."""
        f = conn().execute("SELECT id, title, url, category FROM feeds WHERE id = ?", (feed_id,)).fetchone()
        if not f:
            abort(404)
        action = request.values.get("action", "hide")
        if action not in ("add", "remove", "hide", "unhide"):
            abort(400)
        if request.method == "POST":
            try:
                accounts.set_source(conn(), accounts.current_user(), feed_id, action)
            except accounts.AccountError as e:
                return render_template("base.html", message=str(e)), 400
            return redirect(_back(f"/f/{feed_id}"))
        return render_template("source.html", f=f, action=action, next=_back(""))

    @app.route("/views", methods=["POST"])
    def views():
        user = accounts.current_user()
        name = request.form.get("name", "")
        try:
            if request.form.get("action") == "delete":
                accounts.delete_view(conn(), user, name)
                return redirect("/my")
            query = request.form.get("query", "")
            accounts.save_view(conn(), user, name, query)
            return redirect(query)
        except accounts.AccountError as e:
            return render_template("base.html", message=str(e)), 400

    # ------------------------------------------------------------ scheduled work

    @app.route("/cron/work", methods=["GET", "POST"])
    def cron_work():
        """Scheduled fetch + quiz run for serverless hosts. Needs CRON_SECRET
        set, sent as "Authorization: Bearer <secret>" (Vercel Cron does this)."""
        import hmac
        secret = config.env("CRON_SECRET") or ""
        sent = request.headers.get("Authorization", "")
        if not secret or not hmac.compare_digest(sent.encode(), f"Bearer {secret}".encode()):
            abort(404)
        import threading
        from . import jobs
        budget = float(config.env("WORK_BUDGET_SECONDS", "50"))
        # The host kills the whole request at its time limit, so the work
        # runs in its own thread with its own connection and the answer goes
        # back at budget + 15 s whatever is still in flight. Every step
        # commits as it goes, so an unfinished step loses at most its last
        # feed or question; the next run carries on.
        result = {}

        def work():
            c = db.connect(app.config["DB_PATH"])
            try:
                result.update(jobs.run_work(c, budget, ask=app.config["QUIZ_ASK"]))
            except Exception as e:  # report it rather than lose it
                log.exception("scheduled work failed")
                result["error"] = f"{type(e).__name__}: {e}"[:300]
            finally:
                try:
                    c.close()
                except Exception:
                    pass

        t = threading.Thread(target=work, daemon=True)
        t.start()
        t.join(budget + 15)
        if t.is_alive():
            return {"partial": True, "note": "time limit reached; the next run carries on",
                    **result}
        return result

    # ------------------------------------------------------------ misc

    @app.route("/submit", methods=["GET", "POST"])
    def submit():
        msg = err = None
        if request.method == "POST":
            url = request.form.get("url", "").strip()
            note = request.form.get("note", "").strip()[:500]
            if request.form.get("website"):  # honeypot field, hidden from people
                msg = "Thanks."
            elif not re.match(r"^https?://[^\s/]+\.[^\s]+$", url) or len(url) > 500:
                err = "Please enter a full http:// or https:// URL."
            else:
                c = conn()
                dup = c.execute("SELECT 1 FROM submissions WHERE url = ? AND status = 'pending'", (url,)).fetchone() \
                    or c.execute("SELECT 1 FROM feeds WHERE url = ?", (url,)).fetchone()
                if not dup:
                    c.execute("INSERT INTO submissions (url, note, created_at) VALUES (?,?,?)", (url, note, db.now()))
                    c.commit()
                msg = "Thanks. Your suggestion is in the review queue."
        return render_template("submit.html", msg=msg, err=err)

    _status_cache = {}

    @app.route("/status")
    def status():
        hit = _status_cache.get("s")
        if not hit or time.time() - hit[0] > 300:
            per_source = conn().execute("SELECT source, kind, COUNT(*) AS n, MIN(sort_key) AS lo,"
                                        " MAX(sort_key) AS hi FROM items GROUP BY source, kind"
                                        " ORDER BY source, kind").fetchall()
            hit = (time.time(), [(SOURCES.get(r["source"], r["source"]), KINDS.get(r["kind"], r["kind"]),
                                  r["n"], browse.label_for_key(r["lo"]), browse.label_for_key(r["hi"]))
                                 for r in per_source])
            _status_cache["s"] = hit
        quizzes = [(r["kind"], r["quiz_date"], r["params"], r["status"],
                    conn().execute("SELECT COUNT(*) FROM questions WHERE quiz_id = ?", (r["id"],)).fetchone()[0],
                    quiz.progress(conn(), r["id"]))
                   for r in conn().execute("SELECT * FROM quizzes ORDER BY id DESC LIMIT 10").fetchall()]
        jobs = conn().execute("SELECT * FROM backfill_jobs ORDER BY id DESC LIMIT 50").fetchall()
        size = db.size_bytes(conn(), app.config["DB_PATH"])
        return render_template("status.html", per_source=hit[1], jobs=jobs, size=size, quizzes=quizzes,
                               dialect=conn().dialect, warn=size > db.SQLITE_WARN_BYTES and conn().dialect == "sqlite")

    @app.route("/about")
    def about():
        return render_template("about.html")

    @app.errorhandler(404)
    def not_found(_e):
        return render_template("base.html", message="Not found."), 404

    @app.errorhandler(400)
    def bad_request(e):
        return render_template("base.html", message=getattr(e, "description", "Bad request.")), 400

    return app
