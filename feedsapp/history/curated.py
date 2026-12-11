"""A short, hand-checked list of deep-time milestones (data/deep_time.tsv),
so the far end of the timeline isn't empty if Wikidata lacks them. Items are
labeled "curated" and link to the Wikipedia article that gives each figure."""
import os

from .. import config, hdate, items
from .jobs import Source

PATH = os.path.join(config.BASE_DIR, "data", "deep_time.tsv")


def load(path=PATH, now_year=None):
    now_year = now_year or hdate.current_year()
    out = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.startswith("#") or not line.strip():
                continue
            ago, prec, unc, title, article, cat = line.rstrip("\n").split("\t")
            out.append({"title": title, "year": now_year - int(ago), "precision": prec,
                        "uncertain": unc == "1", "category": cat,
                        "link": "https://en.wikipedia.org/wiki/" + article,
                        "date_text": f"about {int(ago):,} years before {now_year}",
                        "uniq_key": "curated:" + article})
    return out


class CuratedSource(Source):
    name = "curated"
    description = "a few deep-time milestones from data/deep_time.tsv"

    def make_client(self):
        return None

    def plan(self, conn):
        return ["all"]

    def run_unit(self, conn, unit):
        return sum(items.add(conn, source="curated", kind="event", source_name="curated list", **it)
                   for it in load())
