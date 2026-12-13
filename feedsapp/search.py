"""Word search over item titles and summaries.

Query syntax (as on most search engines):
    rail strike          both words (any order; "strikes" also matches)
    "rail strike"        that exact phrase
    rail -strike         rail, but not strike
    rail or bus          either word

PostgreSQL uses its built-in full-text search (websearch_to_tsquery over an
expression GIN index, English stemming). SQLite uses an FTS5 table kept in
step with items by triggers (Porter stemming). Both read the same syntax.
"""
import logging
import re

log = logging.getLogger(__name__)

MAX_QUERY = 200
PG_VECTOR = "to_tsvector('english', i.title || ' ' || i.summary)"
PG_INDEX = ("CREATE INDEX IF NOT EXISTS items_search ON items USING GIN "
            "(to_tsvector('english', title || ' ' || summary))")

SQLITE_SETUP = [
    "CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(title, summary,"
    " content='items', content_rowid='id', tokenize='porter unicode61')",
    "CREATE TRIGGER IF NOT EXISTS items_fts_ins AFTER INSERT ON items BEGIN"
    " INSERT INTO items_fts(rowid, title, summary) VALUES (new.id, new.title, new.summary); END",
    "CREATE TRIGGER IF NOT EXISTS items_fts_del AFTER DELETE ON items BEGIN"
    " INSERT INTO items_fts(items_fts, rowid, title, summary)"
    " VALUES ('delete', old.id, old.title, old.summary); END",
    "CREATE TRIGGER IF NOT EXISTS items_fts_upd AFTER UPDATE OF title, summary ON items BEGIN"
    " INSERT INTO items_fts(items_fts, rowid, title, summary)"
    " VALUES ('delete', old.id, old.title, old.summary);"
    " INSERT INTO items_fts(rowid, title, summary) VALUES (new.id, new.title, new.summary); END",
]


def setup(conn):
    """Create the search index if missing. On SQLite, fill it from existing
    items the first time."""
    if conn.dialect == "postgres":
        conn.execute(PG_INDEX)
        return
    try:
        fresh = "items_fts" not in {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE name = 'items_fts'")}
        for stmt in SQLITE_SETUP:
            conn.execute(stmt)
        if fresh:
            conn.execute("INSERT INTO items_fts(items_fts) VALUES ('rebuild')")
    except Exception as e:          # an SQLite build without FTS5
        log.warning("word search unavailable: %s", e)


def clean(q):
    return re.sub(r"\s+", " ", (q or "")).strip()[:MAX_QUERY]


def parse(q):
    """[(kind, text)] with kind 'word', 'phrase', 'not' or 'or'."""
    out = []
    for m in re.finditer(r'(-?)"([^"]*)"|(\S+)', clean(q)):
        if m.group(2) is not None:
            words = _words(m.group(2))
            if words:
                out.append(("not" if m.group(1) else "phrase", " ".join(words)))
            continue
        tok = m.group(3)
        if tok.lower() == "or":
            out.append(("or", "or"))
            continue
        neg = tok.startswith("-") and len(tok) > 1
        for w in _words(tok):
            out.append(("not" if neg else "word", w))
    return out


def _words(text):
    return re.findall(r"[\w']+", text.lower())


def fts5_query(q):
    """The query in FTS5 syntax, or None if it has nothing to look for.
    Every term is quoted, so stray punctuation can't break the syntax."""
    parts, nots, pending_or = [], [], False
    for kind, text in parse(q):
        if kind == "or":
            pending_or = bool(parts)
            continue
        quoted = '"' + text.replace('"', "") + '"'
        if kind == "not":
            nots.append(quoted)
            continue
        if pending_or:
            parts[-1] = f"({parts[-1]} OR {quoted})"
            pending_or = False
        else:
            parts.append(quoted)
    if not parts:
        return None
    return " AND ".join(parts) + "".join(f" NOT {n}" for n in nots)


def has_terms(q):
    return any(k in ("word", "phrase") for k, _ in parse(q))


def where(dialect, q):
    """(sql, params) restricting items to matches, or None."""
    if not has_terms(q):
        return None
    if dialect == "postgres":
        return f"{PG_VECTOR} @@ websearch_to_tsquery('english', ?)", [clean(q)]
    return "i.id IN (SELECT rowid FROM items_fts WHERE items_fts MATCH ?)", [fts5_query(q)]


def rank_order(dialect, q):
    """(ORDER BY sql, params) for best match first."""
    if dialect == "postgres":
        return (f"ts_rank({PG_VECTOR}, websearch_to_tsquery('english', ?)) DESC, i.sort_key DESC",
                [clean(q)])
    return ("(SELECT bm25(items_fts) FROM items_fts WHERE items_fts MATCH ? AND rowid = i.id),"
            " i.sort_key DESC", [fts5_query(q)])
