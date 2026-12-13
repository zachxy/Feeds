"""Simple accounts (username + password) and "my feed" preferences.

Logged-in users keep preferences in the database. Visitors without an
account get the same features stored in Flask's signed session cookie.
"""
import hashlib
import re
import secrets

from flask import abort, request, session
from werkzeug.security import check_password_hash, generate_password_hash

from . import areas, config, db, topics

USERNAME = re.compile(r"^[A-Za-z0-9_-]{3,30}$")
MAX_FAILURES = 10
FAILURE_WINDOW = 15 * 60
MAX_COOKIE_FEEDS = 200
MAX_HIDDEN = 300
MAX_VIEWS = 50


# scrypt where available; some Pythons (Apple's 3.9, built on LibreSSL) lack it.
PW_METHOD = "scrypt" if hasattr(hashlib, "scrypt") else "pbkdf2:sha256:600000"


class AccountError(ValueError):
    pass


# ---------------------------------------------------------------- CSRF

def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return session["csrf"]


def check_csrf():
    sent = request.form.get("csrf", "")
    if not sent or not secrets.compare_digest(sent, session.get("csrf", "")):
        abort(400, "form expired; go back, reload and try again")


# ---------------------------------------------------------------- users

def create_user(conn, username, password):
    if not USERNAME.match(username or ""):
        raise AccountError("Usernames are 3–30 letters, digits, _ or -.")
    if len(password or "") < 8:
        raise AccountError("Passwords need at least 8 characters.")
    if conn.execute("SELECT 1 FROM users WHERE lower(username) = lower(?)", (username,)).fetchone():
        raise AccountError("That username is taken.")
    uid = conn.execute("INSERT INTO users (username, pw_hash, created_at) VALUES (?,?,?) RETURNING id",
                       (username, generate_password_hash(password, method=PW_METHOD), db.now())).fetchone()[0]
    conn.commit()
    return uid


def authenticate(conn, username, password):
    """Returns user id or raises AccountError. Locks a username for 15
    minutes after 10 failed tries."""
    now = db.now()
    key = (username or "").lower()
    fails = conn.execute("SELECT COUNT(*) FROM login_failures WHERE username = ? AND ts > ?",
                         (key, now - FAILURE_WINDOW)).fetchone()[0]
    if fails >= MAX_FAILURES:
        raise AccountError("Too many failed logins. Try again in 15 minutes.")
    row = conn.execute("SELECT id, pw_hash FROM users WHERE lower(username) = ?", (key,)).fetchone()
    if row and check_password_hash(row["pw_hash"], password or ""):
        conn.execute("DELETE FROM login_failures WHERE username = ?", (key,))
        conn.commit()
        return row["id"]
    conn.execute("INSERT INTO login_failures (username, ts) VALUES (?,?)", (key, now))
    conn.commit()
    raise AccountError("Wrong username or password.")


def login(uid, username):
    prefs = session.get("prefs")
    session.clear()
    session["uid"], session["username"] = uid, username
    if prefs:
        session["carry_prefs"] = prefs   # merged into the account by the caller


def current_user():
    if "uid" in session:
        return {"id": session["uid"], "username": session.get("username", "")}
    return None


# ---------------------------------------------------------------- prefs

def _cookie_prefs():
    p = session.get("prefs") or {}
    return {"feeds": [int(x) for x in p.get("feeds", [])][:MAX_COOKIE_FEEDS],
            "cats": [c for c in p.get("cats", []) if c in config.CATEGORIES],
            "topics": [t for t in p.get("topics", []) if topics.valid(t)],
            "areas": [a for a in p.get("areas", []) if areas.valid(a)],
            "wider": p.get("wider", True) is not False,
            "translate": bool(p.get("translate")),
            "hidden": [int(x) for x in p.get("hidden", [])][:MAX_HIDDEN],
            "views": p.get("views", [])[:MAX_VIEWS]}


def get_prefs(conn, user):
    if not user:
        return _cookie_prefs()
    uid = user["id"]
    return {
        "feeds": [r[0] for r in conn.execute("SELECT feed_id FROM user_feeds WHERE user_id=?", (uid,))],
        "cats": [r[0] for r in conn.execute("SELECT category FROM user_categories WHERE user_id=?", (uid,))],
        "topics": [r[0] for r in conn.execute("SELECT topic FROM user_topics WHERE user_id=?", (uid,))
                   if topics.valid(r[0])],
        **_area_prefs([r[0] for r in conn.execute("SELECT area FROM user_areas WHERE user_id=?", (uid,))]),
        "hidden": [r[0] for r in conn.execute("SELECT feed_id FROM user_hidden_feeds WHERE user_id=?",
                                              (uid,))],
        "views": [{"id": r["id"], "name": r["name"], "query": r["query"]} for r in conn.execute(
            "SELECT id, name, query FROM saved_views WHERE user_id=? ORDER BY name", (uid,))],
    }


# Two settings ride along in user_areas as rows that are not area keys:
# "~narrow" (only the chosen areas, not the wider areas around them) and
# "~translate" (show English translations of headlines when there are any).
NARROW, TRANSLATE = "~narrow", "~translate"


def _area_prefs(rows):
    return {"areas": sorted((r for r in rows if areas.valid(r)), key=lambda k: [a[0] for a in areas.AREAS].index(k)),
            "wider": NARROW not in rows, "translate": TRANSLATE in rows}


def set_areas(conn, user, keys, wider=True):
    """Replace the local areas a visitor follows."""
    keys = [k for k in dict.fromkeys(keys or []) if areas.valid(k)]
    if not user:
        p = _cookie_prefs()
        p["areas"], p["wider"] = keys, bool(wider)
        session["prefs"] = p
        return
    translate = get_prefs(conn, user)["translate"]
    conn.execute("DELETE FROM user_areas WHERE user_id=?", (user["id"],))
    for k in keys + ([] if wider else [NARROW]) + ([TRANSLATE] if translate else []):
        conn.execute("INSERT OR IGNORE INTO user_areas (user_id, area) VALUES (?,?)", (user["id"], k))
    conn.commit()


def set_translate(conn, user, on):
    if not user:
        p = _cookie_prefs()
        p["translate"] = bool(on)
        session["prefs"] = p
        return
    conn.execute("DELETE FROM user_areas WHERE user_id=? AND area=?", (user["id"], TRANSLATE))
    if on:
        conn.execute("INSERT INTO user_areas (user_id, area) VALUES (?,?)", (user["id"], TRANSLATE))
    conn.commit()


def set_selection(conn, user, cats=None, feeds=None, feed_scope=None, topic_keys=None):
    """Replace chosen categories, topics and/or the chosen feeds within
    feed_scope (the feed ids shown on the settings page; None = all)."""
    cats = [c for c in (cats or []) if c in config.CATEGORIES] if cats is not None else None
    if topic_keys is not None:
        topic_keys = [t for t in topic_keys if topics.valid(t)]
    if not user:
        p = _cookie_prefs()
        if cats is not None:
            p["cats"] = cats
        if topic_keys is not None:
            p["topics"] = topic_keys
        if feeds is not None:
            keep = [f for f in p["feeds"] if feed_scope is not None and f not in feed_scope]
            p["feeds"] = (keep + list(feeds))[:MAX_COOKIE_FEEDS]
        session["prefs"] = p
        return
    uid = user["id"]
    if topic_keys is not None:
        conn.execute("DELETE FROM user_topics WHERE user_id=?", (uid,))
        for t in topic_keys:
            conn.execute("INSERT OR IGNORE INTO user_topics (user_id, topic) VALUES (?,?)", (uid, t))
    if cats is not None:
        conn.execute("DELETE FROM user_categories WHERE user_id=?", (uid,))
        for c in cats:
            conn.execute("INSERT OR IGNORE INTO user_categories (user_id, category) VALUES (?,?)", (uid, c))
    if feeds is not None:
        if feed_scope is None:
            conn.execute("DELETE FROM user_feeds WHERE user_id=?", (uid,))
        else:
            for f in feed_scope:
                conn.execute("DELETE FROM user_feeds WHERE user_id=? AND feed_id=?", (uid, f))
        for f in feeds:
            conn.execute("INSERT OR IGNORE INTO user_feeds (user_id, feed_id)"
                         " SELECT ?, id FROM feeds WHERE id = ?", (uid, f))
    conn.commit()


def set_source(conn, user, feed_id, action):
    """One source: 'add' to / 'remove' from my feed, 'hide' everywhere or
    'unhide'. Hiding also takes it out of my feed."""
    if not conn.execute("SELECT 1 FROM feeds WHERE id = ?", (feed_id,)).fetchone():
        raise AccountError("No such source.")
    if not user:
        p = _cookie_prefs()
        feeds, hidden = p["feeds"], p["hidden"]
        if action == "add" and feed_id not in feeds:
            if len(feeds) >= MAX_COOKIE_FEEDS:
                raise AccountError(f"Up to {MAX_COOKIE_FEEDS} sources without an account.")
            feeds.append(feed_id)
            hidden[:] = [f for f in hidden if f != feed_id]
        elif action == "remove":
            feeds[:] = [f for f in feeds if f != feed_id]
        elif action == "hide" and feed_id not in hidden:
            if len(hidden) >= MAX_HIDDEN:
                raise AccountError(f"Up to {MAX_HIDDEN} hidden sources without an account.")
            hidden.append(feed_id)
            feeds[:] = [f for f in feeds if f != feed_id]
        elif action == "unhide":
            hidden[:] = [f for f in hidden if f != feed_id]
        session["prefs"] = p
        return
    uid = user["id"]
    if action in ("add", "unhide"):
        conn.execute("DELETE FROM user_hidden_feeds WHERE user_id=? AND feed_id=?", (uid, feed_id))
    if action in ("remove", "hide"):
        conn.execute("DELETE FROM user_feeds WHERE user_id=? AND feed_id=?", (uid, feed_id))
    if action == "add":
        conn.execute("INSERT OR IGNORE INTO user_feeds (user_id, feed_id) VALUES (?,?)", (uid, feed_id))
    if action == "hide":
        conn.execute("INSERT OR IGNORE INTO user_hidden_feeds (user_id, feed_id) VALUES (?,?)",
                     (uid, feed_id))
    conn.commit()


def valid_view_query(q):
    """Only local list pages may be saved (no open redirects)."""
    return bool(re.match(r"^/(?!/)[A-Za-z0-9/_-]*(\?[^\s]*)?$", q or "")) and len(q) < 1000


def save_view(conn, user, name, query):
    name = (name or "").strip()[:60]
    if not name:
        raise AccountError("Give the view a name.")
    if not valid_view_query(query):
        raise AccountError("That page can't be saved as a view.")
    if not user:
        p = _cookie_prefs()
        p["views"] = [v for v in p["views"] if v["name"] != name]
        if len(p["views"]) >= MAX_VIEWS:
            raise AccountError("Too many saved views.")
        p["views"].append({"name": name, "query": query})
        p["views"].sort(key=lambda v: v["name"].lower())
        session["prefs"] = p
        return
    conn.execute("DELETE FROM saved_views WHERE user_id=? AND name=?", (user["id"], name))
    conn.execute("INSERT INTO saved_views (user_id, name, query, created_at) VALUES (?,?,?,?)",
                 (user["id"], name, query, db.now()))
    conn.commit()


def delete_view(conn, user, name):
    if not user:
        p = _cookie_prefs()
        p["views"] = [v for v in p["views"] if v["name"] != name]
        session["prefs"] = p
        return
    conn.execute("DELETE FROM saved_views WHERE user_id=? AND name=?", (user["id"], name))
    conn.commit()


def merge_cookie_prefs(conn, user):
    """After login/registration, copy what the visitor chose before."""
    p = session.pop("carry_prefs", None)
    if not p or not user:
        return
    have = get_prefs(conn, user)
    if p.get("cats"):
        set_selection(conn, user, cats=sorted(set(have["cats"]) | set(p["cats"])))
    if p.get("topics"):
        set_selection(conn, user, topic_keys=sorted(set(have["topics"]) | set(p["topics"])))
    if p.get("areas"):
        set_areas(conn, user, sorted(set(have["areas"]) | set(p["areas"])), wider=p.get("wider", True) is not False)
    if p.get("translate"):
        set_translate(conn, user, True)
    for f in p.get("hidden", []):
        try:
            set_source(conn, user, int(f), "hide")
        except (AccountError, ValueError):
            pass
    if p.get("feeds"):
        new = [f for f in p["feeds"] if f not in have["feeds"]]
        set_selection(conn, user, feeds=new, feed_scope=new)
    for v in p.get("views", []):
        try:
            save_view(conn, user, v["name"], v["query"])
        except AccountError:
            pass
