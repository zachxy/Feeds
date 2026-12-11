"""Map source-list categories onto ours, or guess one."""
import logging
import re

from . import config, llm

log = logging.getLogger(__name__)

# awesome-rss-feeds "recommended" folder names -> our categories.
AWESOME_MAP = {
    "news": "news",
    "science": "science", "space": "science", "environment": "science",
    "nature": "science", "animal & wildlife": "science",
    "tech": "tech", "programming": "tech", "web development": "tech",
    "android development": "tech", "ios development": "tech", "android": "tech",
    "apple": "tech", "cyber security": "tech", "ui - ux": "tech",
    "business & economy": "business", "personal finance": "business",
    "startups": "business", "cryptocurrency": "business",
    "sports": "sports", "football": "sports", "cricket": "sports",
    "tennis": "sports", "chess": "sports",
}
for _name in ["beauty", "books", "cars", "diy", "fashion", "food", "funny", "gaming",
              "history", "interior design", "memes", "movies", "music", "photography",
              "television", "travel", "architecture"]:
    AWESOME_MAP[_name] = "other"

SATIRE_FILE = config.BASE_DIR + "/data/satire_sites.txt"


def load_satire_sites(path=SATIRE_FILE):
    """[(url, name)] from a tab-separated list file; '#' lines are comments."""
    out = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#"):
                    url, _, name = line.partition("\t")
                    out.append((url.strip(), name.strip()))
    except FileNotFoundError:
        pass
    return out


def satire_domains(conn=None):
    """Registered domains known to be satire: the bundled list plus any
    feed already labeled satire in the database."""
    from .dedupe import site_of
    doms = {site_of(u) for u, _ in load_satire_sites()}
    if conn is not None:
        for r in conn.execute("SELECT url, site_url FROM feeds WHERE category = 'satire'"):
            doms.add(site_of(r["url"]))
            if r["site_url"]:
                doms.add(site_of(r["site_url"]))
    doms.discard("")
    doms.discard("feedburner.com")
    return doms

# Keywords in a source list's own section names (e.g. news_rss "WP_Opinions").
LABEL_KEYWORDS = [
    (r"satir", "satire"),
    (r"opinion|editorial|op-?ed|column", "opinion"),
    (r"sport|football|soccer|cricket|tennis|nba|nfl", "sports"),
    (r"business|money|market|economy|finance|companynews|wealth", "business"),
    (r"tech", "tech"),
    (r"science|health|environment|space|climate", "science"),
    (r"local|nyregion|^ny$|metro|region", "local"),
    (r"news|world|politic|national|top|latest|domestic|^us$|international", "news"),
    (r"arts|entertain|lifestyle|travel|people|media|culture|music|movie|food", "other"),
]


def from_label(label):
    """Category from a list's own label, or None if the label doesn't say."""
    if not label:
        return None
    key = label.strip().lower()
    if key in config.CATEGORIES:
        return key
    if key in AWESOME_MAP:
        return AWESOME_MAP[key]
    for part in re.split(r"[_\-/:|]+", key):
        for pattern, cat in LABEL_KEYWORDS:
            if re.search(pattern, part):
                return cat
    return None


def heuristic(title, description=""):
    text = f"{title} {description}".lower()
    for pattern, cat in LABEL_KEYWORDS:
        alts = [a for a in pattern.split("|") if "^" not in a]
        if re.search("|".join(alts), text):
            return cat
    return "other"


SCHEMA = {
    "type": "object",
    "properties": {"category": {"type": "string", "enum": config.CATEGORIES}},
    "required": ["category"],
    "additionalProperties": False,
}

SYSTEM = (
    "You label RSS feeds for a news aggregator. Pick the single best category "
    "from the allowed list. Use 'satire' for any parody or humorous fake-news "
    "source, 'opinion' for feeds that are mostly columns, editorials or "
    "commentary, 'local' for a city or regional outlet, 'news' for general "
    "national or world news, and 'other' when nothing fits."
)


def guess(title, description="", url=""):
    """Return (category, source). Always flagged for review by the caller."""
    if llm.available():
        try:
            out = llm.ask_json(
                SYSTEM,
                f"Feed title: {title}\nFeed description: {description}\nFeed URL: {url}",
                SCHEMA, effort="low", max_tokens=4000)
            cat = out.get("category")
            if cat in config.CATEGORIES:
                return cat, "llm"
        except llm.LLMError as e:
            log.warning("LLM category guess failed for %s: %s", url, e)
    return heuristic(title, description), "heuristic"
