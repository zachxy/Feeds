import os

from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(os.path.join(BASE_DIR, ".env"))

CATEGORIES = ["news", "satire", "science", "tech", "business",
              "sports", "local", "opinion", "other"]
# Never allowed as quiz sources, whatever QUIZ_CATEGORIES says.
QUIZ_FORBIDDEN = {"satire", "opinion"}


def env(name, default=""):
    return os.environ.get(name, default)


def database_path():
    p = env("DATABASE", "feeds.db")
    return p if os.path.isabs(p) else os.path.join(BASE_DIR, p)


def database_url():
    """DATABASE_URL (postgresql://...) if set, else the SQLite file path."""
    return env("DATABASE_URL") or database_path()


def site_url():
    """SITE_URL, or on Vercel the project's production address."""
    if env("SITE_URL"):
        return env("SITE_URL")
    if env("VERCEL_PROJECT_PRODUCTION_URL"):
        return "https://" + env("VERCEL_PROJECT_PRODUCTION_URL")
    return "http://localhost:5000"


def user_agent():
    site = site_url()
    contact = env("CONTACT", site.rstrip("/") + "/about")
    return f"FeedsBot/1.0 (+{contact}; feed reader for {site})"


def quiz_categories():
    cats = [c.strip() for c in env("QUIZ_CATEGORIES", "news,local").split(",")]
    return [c for c in cats if c in CATEGORIES and c not in QUIZ_FORBIDDEN]


def model():
    return env("ANTHROPIC_MODEL", "claude-opus-5-5")


def serverless():
    """True on Vercel (or with SERVERLESS=1): no background threads or
    scheduler, no local files; scheduled work comes in through /cron/work."""
    return bool(env("VERCEL")) or env("SERVERLESS") == "1"
