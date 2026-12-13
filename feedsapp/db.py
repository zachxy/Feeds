"""Database access for SQLite (default) and PostgreSQL.

Code everywhere writes SQLite-style SQL with ? placeholders. For PostgreSQL a
thin wrapper translates placeholders and `INSERT OR IGNORE`, and returns rows
that can be read by column name or by index, like sqlite3.Row.

Switch to PostgreSQL by setting DATABASE_URL=postgresql://... (see
scripts/migrate_to_postgres.py). The app logs a warning once a SQLite file
passes SQLITE_WARN_BYTES (10 GB).
"""
import logging
import os
import re
import secrets
import sqlite3
import time

from . import config

log = logging.getLogger(__name__)

SCHEMA_VERSION = 2
SQLITE_WARN_BYTES = 10 * 1024 ** 3

# {pk} and {big} are filled in per database.
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS feeds (
    id              {pk},
    url             TEXT NOT NULL UNIQUE,
    title           TEXT NOT NULL DEFAULT '',
    site_url        TEXT NOT NULL DEFAULT '',
    description     TEXT NOT NULL DEFAULT '',
    category        TEXT NOT NULL DEFAULT 'other',
    category_source TEXT NOT NULL DEFAULT 'list',
    needs_review    INTEGER NOT NULL DEFAULT 0,
    source_list     TEXT NOT NULL DEFAULT '',
    region          TEXT NOT NULL DEFAULT '',
    lang            TEXT NOT NULL DEFAULT '',   -- as the feed declares it (ISO 639-1)
    topic           TEXT,                       -- section feeds' topic; '' general, NULL not yet set
    status          TEXT NOT NULL DEFAULT 'ok',
    fail_count      INTEGER NOT NULL DEFAULT 0,
    last_error      TEXT NOT NULL DEFAULT '',
    etag            TEXT NOT NULL DEFAULT '',
    last_modified   TEXT NOT NULL DEFAULT '',
    last_fetched_at {big},
    last_success_at {big},
    last_item_at    {big},
    created_at      {big} NOT NULL
);
CREATE TABLE IF NOT EXISTS items (
    id           {pk},
    feed_id      {big} REFERENCES feeds(id) ON DELETE SET NULL,
    source       TEXT NOT NULL,     -- feed|wayback|gdelt|wikipedia|chronam|wikidata|curated|trove|digitalnz|gallica|europeana|oni|veridian|iarchive
    kind         TEXT NOT NULL,     -- headline|event|archive
    category     TEXT NOT NULL,
    title        TEXT NOT NULL,
    link         TEXT NOT NULL DEFAULT '',
    norm_url     TEXT NOT NULL DEFAULT '',
    uniq_key     TEXT NOT NULL UNIQUE,
    title_key    TEXT NOT NULL DEFAULT '',
    host         TEXT NOT NULL DEFAULT '',
    source_name  TEXT NOT NULL DEFAULT '',
    summary      TEXT NOT NULL DEFAULT '',
    year         {big} NOT NULL,    -- astronomical: 1 BCE = 0
    month        INTEGER,
    day          INTEGER,
    seconds      INTEGER,           -- seconds since midnight UTC
    precision    TEXT NOT NULL,     -- second|day|month|year|decade|century|millennium|million years|billion years
    uncertain    INTEGER NOT NULL DEFAULT 0,
    date_text    TEXT NOT NULL DEFAULT '',
    sort_key     {big} NOT NULL,
    published_at {big},             -- unix seconds, items from feeds/archives only
    fetched_at   {big} NOT NULL,
    lang         TEXT NOT NULL DEFAULT '',  -- ISO 639-1, 'und' = unknown, '' = not yet set
    topic        TEXT                       -- see topics.py; '' general, NULL not yet set
);
CREATE INDEX IF NOT EXISTS items_sort ON items(sort_key);
CREATE INDEX IF NOT EXISTS items_ymd ON items(year, month, day);
CREATE INDEX IF NOT EXISTS items_md ON items(month, day);
CREATE INDEX IF NOT EXISTS items_cat ON items(category, sort_key);
CREATE INDEX IF NOT EXISTS items_kind ON items(kind, sort_key);
CREATE INDEX IF NOT EXISTS items_source ON items(source, sort_key);
CREATE INDEX IF NOT EXISTS items_feed ON items(feed_id, sort_key);
CREATE INDEX IF NOT EXISTS items_host ON items(host, sort_key);
CREATE INDEX IF NOT EXISTS items_norm ON items(norm_url);
CREATE INDEX IF NOT EXISTS items_published ON items(published_at);
-- Full text for the reader view, only where it may be shown (see reader.py).
-- chars = 0 records a failed lazy fetch, retried after a week.
CREATE TABLE IF NOT EXISTS item_bodies (
    item_id     {big} PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
    blocks_json TEXT NOT NULL,
    chars       INTEGER NOT NULL,
    license     TEXT NOT NULL,
    origin      TEXT NOT NULL DEFAULT '',
    fetched_at  BIGINT NOT NULL
);
-- The daily briefing (/today): need-to-know and small talk, one per date,
-- as JSON (see briefing.py). made_by is 'hand' or 'ai'.
CREATE TABLE IF NOT EXISTS briefings (
    brief_date TEXT PRIMARY KEY,
    content    TEXT NOT NULL,
    made_by    TEXT NOT NULL DEFAULT 'hand',
    created_at {big} NOT NULL
);
CREATE TABLE IF NOT EXISTS quizzes (
    id         {pk},
    kind       TEXT NOT NULL DEFAULT 'daily',   -- daily|onthisday|range
    params     TEXT NOT NULL DEFAULT '',
    quiz_date  TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'ready',   -- pending|ready|failed
    created_at {big} NOT NULL,
    UNIQUE (kind, params, quiz_date)
);
CREATE TABLE IF NOT EXISTS questions (
    id           {pk},
    quiz_id      {big} NOT NULL REFERENCES quizzes(id) ON DELETE CASCADE,
    position     INTEGER NOT NULL,
    question     TEXT NOT NULL,
    options_json TEXT NOT NULL,
    answer_index INTEGER NOT NULL,
    explanation  TEXT NOT NULL,
    sources_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS submissions (
    id         {pk},
    url        TEXT NOT NULL,
    note       TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL DEFAULT 'pending',
    created_at {big} NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
    id         {pk},
    username   TEXT NOT NULL UNIQUE,
    pw_hash    TEXT NOT NULL,
    created_at {big} NOT NULL
);
CREATE TABLE IF NOT EXISTS user_feeds (
    user_id {big} NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    feed_id {big} NOT NULL REFERENCES feeds(id) ON DELETE CASCADE,
    PRIMARY KEY (user_id, feed_id)
);
CREATE TABLE IF NOT EXISTS user_categories (
    user_id  {big} NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    category TEXT NOT NULL,
    PRIMARY KEY (user_id, category)
);
CREATE TABLE IF NOT EXISTS user_topics (
    user_id {big} NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    topic   TEXT NOT NULL,
    PRIMARY KEY (user_id, topic)
);
-- Sources a user never wants to see, on any list page.
-- Machine translations of items (title, summary and, when someone asked
-- for the article in translation, its text blocks as JSON).
CREATE TABLE IF NOT EXISTS translations (
    item_id    {big} NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    target     TEXT NOT NULL,
    title      TEXT NOT NULL,
    summary    TEXT NOT NULL DEFAULT '',
    body_json  TEXT NOT NULL DEFAULT '',
    created_at {big} NOT NULL,
    PRIMARY KEY (item_id, target)
);
-- Local news areas a user follows (keys from feedsapp/areas.py).
CREATE TABLE IF NOT EXISTS user_areas (
    user_id {big} NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    area    TEXT NOT NULL,
    PRIMARY KEY (user_id, area)
);
CREATE TABLE IF NOT EXISTS user_hidden_feeds (
    user_id {big} NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    feed_id {big} NOT NULL REFERENCES feeds(id) ON DELETE CASCADE,
    PRIMARY KEY (user_id, feed_id)
);
CREATE TABLE IF NOT EXISTS saved_views (
    id         {pk},
    user_id    {big} NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name       TEXT NOT NULL,
    query      TEXT NOT NULL,     -- path + query string, e.g. /c/science?from=1960s
    created_at {big} NOT NULL,
    UNIQUE (user_id, name)
);
CREATE TABLE IF NOT EXISTS login_failures (
    username TEXT NOT NULL,
    ts       {big} NOT NULL
);
CREATE TABLE IF NOT EXISTS backfill_jobs (
    id           {pk},
    source       TEXT NOT NULL,
    params       TEXT NOT NULL DEFAULT '{{}}',
    state        TEXT NOT NULL DEFAULT 'pending',  -- pending|running|pausing|paused|done|failed
    cursor       {big} NOT NULL DEFAULT 0,         -- index of the next unit
    units_total  {big} NOT NULL DEFAULT 0,
    items_added  {big} NOT NULL DEFAULT 0,
    errors       {big} NOT NULL DEFAULT 0,
    last_message TEXT NOT NULL DEFAULT '',
    created_at   {big} NOT NULL,
    updated_at   {big} NOT NULL
);
CREATE TABLE IF NOT EXISTS backfill_log (
    id      {pk},
    job_id  {big} NOT NULL,
    ts      {big} NOT NULL,
    message TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS wayback_seen (
    feed_id  {big} NOT NULL,
    snapshot TEXT NOT NULL,
    PRIMARY KEY (feed_id, snapshot)
);
"""


def now():
    return int(time.time())


# ---------------------------------------------------------------- PostgreSQL

class Row:
    """Row readable as row["name"], row[0] and dict(row), like sqlite3.Row."""
    __slots__ = ("_names", "_values")

    def __init__(self, names, values):
        self._names, self._values = names, values

    def __getitem__(self, k):
        if isinstance(k, (int, slice)):
            return self._values[k]
        try:
            return self._values[self._names.index(k)]
        except ValueError:
            raise IndexError(f"No item with that key: {k}") from None

    def keys(self):
        return list(self._names)

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)

    def __repr__(self):
        return repr(dict(zip(self._names, self._values)))


def _row_factory(cursor):
    names = [c.name for c in cursor.description] if cursor.description else []
    return lambda values: Row(names, values)


_IGNORE = re.compile(r"^\s*INSERT\s+OR\s+IGNORE\s+INTO", re.I)


def translate(sql):
    """SQLite-style SQL -> psycopg SQL."""
    ignore = bool(_IGNORE.match(sql))
    if ignore:
        sql = _IGNORE.sub("INSERT INTO", sql, count=1)
        m = re.search(r"\bRETURNING\b", sql, re.I)
        if m:
            sql = sql[:m.start()] + "ON CONFLICT DO NOTHING " + sql[m.start():]
        else:
            sql = sql.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
    return sql.replace("%", "%%").replace("?", "%s")


class PGConnection:
    dialect = "postgres"

    def __init__(self, url):
        import psycopg
        self.raw = psycopg.connect(url, row_factory=_row_factory)

    def execute(self, sql, params=()):
        if sql.lstrip().upper().startswith("PRAGMA"):
            return self.raw.cursor()
        cur = self.raw.cursor()
        cur.execute(translate(sql), tuple(params))
        return cur

    def executemany(self, sql, seq):
        cur = self.raw.cursor()
        cur.executemany(translate(sql), [tuple(p) for p in seq])
        return cur

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()

    def close(self):
        self.raw.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, *a):
        if exc_type:
            self.rollback()
        else:
            self.commit()


# ---------------------------------------------------------------- SQLite

class SQLiteConnection(sqlite3.Connection):
    dialect = "sqlite"


def connect(target=None):
    target = target or config.database_url()
    if target.startswith(("postgres://", "postgresql://")):
        return PGConnection(target)
    conn = sqlite3.connect(target, timeout=30, check_same_thread=False,
                           factory=SQLiteConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def schema_sql(dialect):
    if dialect == "postgres":
        return SCHEMA.format(pk="BIGSERIAL PRIMARY KEY", big="BIGINT")
    return SCHEMA.format(pk="INTEGER PRIMARY KEY", big="INTEGER")


def _statements(sql):
    sql = re.sub(r"--[^\n]*", "", sql)
    return [s.strip() for s in sql.split(";") if s.strip()]


def _columns(conn, table):
    if conn.dialect == "postgres":
        rows = conn.execute("SELECT column_name FROM information_schema.columns "
                            "WHERE table_name = ? AND table_schema = current_schema()", (table,))
        return {r[0] for r in rows}
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


# Columns added after a table was first created: (table, column, definition).
ADDED_COLUMNS = [("feeds", "lang", "TEXT NOT NULL DEFAULT ''"),
                 ("items", "lang", "TEXT NOT NULL DEFAULT ''"),
                 ("feeds", "topic", "TEXT"),
                 ("items", "topic", "TEXT"),
                 # Local areas a source covers, as ",dallas,southlake," (see areas.py).
                 ("feeds", "areas", "TEXT NOT NULL DEFAULT ''")]
LATE_INDEXES = ["CREATE INDEX IF NOT EXISTS items_lang ON items(lang, sort_key)",
                "CREATE INDEX IF NOT EXISTS items_topic ON items(topic, sort_key)"]


def init(conn):
    if conn.dialect == "sqlite" and "items" in _tables(conn) and "sort_key" not in _columns(conn, "items"):
        migrate_v1(conn)
    for stmt in _statements(schema_sql(conn.dialect)):
        conn.execute(stmt)
    for table, col, definition in ADDED_COLUMNS:
        if col not in _columns(conn, table):
            log.info("adding column %s.%s", table, col)
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {definition}")
            if (table, col) == ("items", "lang"):
                # Single-language sources need no detection.
                conn.execute("UPDATE items SET lang = 'en' WHERE source IN"
                             " ('wikipedia', 'wikidata', 'curated', 'chronam')")
    for stmt in LATE_INDEXES:
        conn.execute(stmt)
    from . import search
    search.setup(conn)
    conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', ?)",
                 (str(SCHEMA_VERSION),))
    conn.commit()


def _tables(conn):
    if conn.dialect == "postgres":
        return {r[0] for r in conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()")}
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def migrate_v1(conn):
    """v1 (recent headlines only) -> v2 (timeline). Rebuilds items and quizzes."""
    from . import hdate
    log.info("migrating database schema v1 -> v2")
    conn.execute("PRAGMA foreign_keys = OFF")
    # Without legacy_alter_table, SQLite would rewrite the foreign keys in
    # `questions` to point at quizzes_v1, which is dropped below.
    conn.execute("PRAGMA legacy_alter_table = ON")
    conn.execute("ALTER TABLE items RENAME TO items_v1")
    conn.execute("ALTER TABLE quizzes RENAME TO quizzes_v1")
    conn.execute("PRAGMA legacy_alter_table = OFF")
    for stmt in _statements(schema_sql("sqlite")):
        if "INDEX" not in stmt:
            conn.execute(stmt)
    rows = conn.execute("SELECT i.*, f.category FROM items_v1 i LEFT JOIN feeds f ON f.id = i.feed_id").fetchall()
    for r in rows:
        y, m, d, s = hdate.from_unix(r["published_at"])
        conn.execute(
            "INSERT OR IGNORE INTO items (id, feed_id, source, kind, category, title, link, norm_url,"
            " uniq_key, title_key, host, summary, year, month, day, seconds, precision, sort_key,"
            " published_at, fetched_at) VALUES (?,?,'feed','headline',?,?,?,?,?,?,?,?,?,?,?,?,'second',?,?,?)",
            (r["id"], r["feed_id"], r["category"] or "other", r["title"], r["link"], r["norm_url"],
             r["norm_url"], r["title_key"], r["host"], r["summary"], y, m, d, s,
             hdate.sort_key(y, m, d, s), r["published_at"], r["fetched_at"]))
    conn.execute("INSERT INTO quizzes (id, kind, params, quiz_date, status, created_at)"
                 " SELECT id, 'daily', '', quiz_date, 'ready', created_at FROM quizzes_v1")
    conn.execute("DROP TABLE items_v1")
    conn.execute("DROP TABLE quizzes_v1")
    conn.commit()
    conn.execute("PRAGMA foreign_keys = ON")


def get_meta(conn, key, default=None):
    r = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return r[0] if r else default


def set_meta(conn, key, value):
    conn.execute("INSERT INTO meta (key, value) VALUES (?, ?)"
                 " ON CONFLICT (key) DO UPDATE SET value = excluded.value", (key, value))


def secret_key(conn):
    """SECRET_KEY from .env, else one generated once and kept in the database."""
    env = config.env("SECRET_KEY")
    if env:
        return env
    key = get_meta(conn, "secret_key")
    if not key:
        conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('secret_key', ?)",
                     (secrets.token_hex(32),))
        conn.commit()
        key = get_meta(conn, "secret_key")
    return key


def size_bytes(conn, target=None):
    if conn.dialect == "postgres":
        return conn.execute("SELECT pg_database_size(current_database())").fetchone()[0]
    path = target or config.database_url()
    return sum(os.path.getsize(p) for p in (path, path + "-wal") if os.path.exists(p))


def check_size(conn, target=None):
    if conn.dialect == "sqlite":
        n = size_bytes(conn, target)
        if n > SQLITE_WARN_BYTES:
            log.warning("SQLite database is %.1f GB; switch to PostgreSQL "
                        "(scripts/migrate_to_postgres.py)", n / 1024 ** 3)
            return True
    return False


def upsert_feed(conn, url, title="", site_url="", description="", category="other",
                category_source="list", needs_review=0, source_list="", region=""):
    """Insert a feed if new. Returns (id, created)."""
    row = conn.execute("SELECT id FROM feeds WHERE url = ?", (url,)).fetchone()
    if row:
        return row["id"], False
    fid = conn.execute(
        "INSERT INTO feeds (url, title, site_url, description, category, category_source,"
        " needs_review, source_list, region, created_at) VALUES (?,?,?,?,?,?,?,?,?,?) RETURNING id",
        (url, title, site_url, description, category, category_source,
         needs_review, source_list, region, now())).fetchone()[0]
    conn.commit()
    return fid, True
