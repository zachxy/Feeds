"""Local news areas. A local source belongs to one or more areas (stored in
feeds.areas as ",key,key,"), and visitors pick the areas they care about.

Picking a region (one with places under it) also picks every place in it,
so "Dallas–Fort Worth" shows Dallas, Southlake, Grapevine... and the
region-wide outlets. Picking only a place shows that place's own sources.
To add an area, add a row here and its sources to data/local_sources.txt.
"""
AREAS = [  # (key, label, parent key or "")
    ("dfw", "Dallas–Fort Worth (all)", ""),
    ("dallas", "Dallas", "dfw"),
    ("fort-worth", "Fort Worth", "dfw"),
    ("arlington", "Arlington", "dfw"),
    ("southlake", "Southlake", "dfw"),
    ("grapevine", "Grapevine", "dfw"),
    ("colleyville", "Colleyville", "dfw"),
    ("keller", "Keller", "dfw"),
    ("plano", "Plano", "dfw"),
    ("frisco", "Frisco", "dfw"),
]
_BY_KEY = {k: (label, parent) for k, label, parent in AREAS}


def valid(key):
    return key in _BY_KEY


def label(key):
    return _BY_KEY.get(key, (key, ""))[0]


def children(key):
    return [k for k, _, p in AREAS if p == key]


def expand(keys):
    """The chosen areas plus every place inside a chosen region."""
    out = []
    for k in keys:
        if valid(k):
            for x in [k] + children(k):
                if x not in out:
                    out.append(x)
    return out


def regions():
    """[(region key, region label, [(place key, place label)])] for menus."""
    return [(k, label_, [(c, label(c)) for c in children(k)]) for k, label_, p in AREAS if not p]


def where(keys):
    """(sql, params) limiting items to sources in any of these areas
    (expanded), or None when no valid area is given."""
    keys = expand(keys)
    if not keys:
        return None
    likes = " OR ".join("areas LIKE ?" for _ in keys)
    return (f"i.feed_id IN (SELECT id FROM feeds WHERE {likes})",  # only ? placeholders  # nosec B608
            [f"%,{k},%" for k in keys])


def pack(keys):
    """feeds.areas value for a list of keys."""
    keys = [k for k in keys if valid(k)]
    return "," + ",".join(keys) + "," if keys else ""


def unpack(value):
    return [k for k in (value or "").split(",") if k]
