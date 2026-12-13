"""Local news areas, as a tree: a country or metro at the top, then regions,
départements or counties, then towns. A source belongs to one or more areas
(feeds.areas holds ",key,key,"), and visitors pick the areas they follow.

- Picking an area always includes every area inside it (picking Haute-Garonne
  includes Comminges and Saint-Béat-Lez).
- With "wider" on (the default), it also includes the areas it sits in, but
  only their own sources: picking Saint-Béat-Lez then also brings the
  Comminges, Haute-Garonne and Occitanie outlets and national French news,
  without every other town in France.

To add an area, add a row here and its sources to data/local_sources.txt.
"""
AREAS = [  # (key, label, parent key or "", category for its own sources)
    ("dfw", "Dallas–Fort Worth area", "", "local"),
    ("dallas", "Dallas", "dfw", "local"),
    ("fort-worth", "Fort Worth", "dfw", "local"),
    ("arlington", "Arlington", "dfw", "local"),
    ("southlake", "Southlake", "dfw", "local"),
    ("grapevine", "Grapevine", "dfw", "local"),
    ("colleyville", "Colleyville", "dfw", "local"),
    ("keller", "Keller", "dfw", "local"),
    ("plano", "Plano", "dfw", "local"),
    ("frisco", "Frisco", "dfw", "local"),
    ("fr", "France (national news)", "", "news"),
    ("occitanie", "Occitanie (region)", "fr", "local"),
    ("haute-garonne", "Haute-Garonne (31)", "occitanie", "local"),
    ("toulouse", "Toulouse", "haute-garonne", "local"),
    ("comminges", "Comminges, Saint-Gaudens and the Pyrenees valleys", "haute-garonne", "local"),
    ("saint-beat", "Saint-Béat-Lez (31440)", "comminges", "local"),
]
_BY_KEY = {k: (label, parent, cat) for k, label, parent, cat in AREAS}


def valid(key):
    return key in _BY_KEY


def label(key):
    return _BY_KEY.get(key, (key, "", ""))[0]


def parent(key):
    return _BY_KEY.get(key, ("", "", ""))[1]


def children(key):
    return [k for k, _, p, _ in AREAS if p == key]


def descendants(key):
    out = []
    for c in children(key):
        out += [c] + descendants(c)
    return out


def ancestors(key):
    out, p = [], parent(key)
    while p:
        out.append(p)
        p = parent(p)
    return out


def expand(keys, wider=False):
    """The chosen areas, every area inside them and, with wider, the areas
    they sit in."""
    out = []
    for k in keys:
        if valid(k):
            for x in [k] + descendants(k) + (ancestors(k) if wider else []):
                if x not in out:
                    out.append(x)
    return out


def tree():
    """[(key, label, depth)] in display order, for menus and pickers."""
    out = []

    def walk(key, depth):
        out.append((key, label(key), depth))
        for c in children(key):
            walk(c, depth + 1)
    for k, _, p, _ in AREAS:
        if not p:
            walk(k, 0)
    return out


def category_for(keys):
    """'news' for a source that is only national, else 'local'."""
    cats = {_BY_KEY[k][2] for k in keys if valid(k)}
    return "news" if cats == {"news"} else "local"


def where(keys, wider=False):
    """(sql, params) limiting items to sources in any of these areas
    (expanded), or None when no valid area is given."""
    keys = expand(keys, wider)
    if not keys:
        return None
    likes = " OR ".join("areas LIKE ?" for _ in keys)
    return (f"i.feed_id IN (SELECT id FROM feeds WHERE {likes})",  # only ? placeholders  # nosec B608
            [f"%,{k},%" for k in keys])


def pack(keys):
    """feeds.areas value for a list of keys."""
    keys = [k for k in dict.fromkeys(keys) if valid(k)]
    return "," + ",".join(keys) + "," if keys else ""


def unpack(value):
    return [k for k in (value or "").split(",") if k]
