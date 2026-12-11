"""Internet Archive Wayback Machine: recover old items from past snapshots
of each feed URL.

CDX API (https://github.com/internetarchive/wayback/tree/master/wayback-cdx-server):
output=json returns a list of rows, the first row being the field names; with
showResumeKey=true and more results left, an empty row and then [resumeKey]
follow. Raw archived bytes come from /web/<timestamp>id_/<url>.
"""
import json
from datetime import datetime, timezone
from urllib.parse import quote

from ..fetcher import store_items
from ..parse import parse_feed
from .jobs import Source, check_response

CDX = "https://web.archive.org/cdx/search/cdx"
PAGE = 5000


def cdx_url(feed_url, resume_key=None, limit=PAGE, start=None, end=None):
    q = (f"{CDX}?url={quote(feed_url, safe='')}&output=json&fl=timestamp,original,statuscode,digest"
         f"&filter=statuscode:200&collapse=digest&limit={limit}&showResumeKey=true")
    if start:
        q += f"&from={start}"
    if end:
        q += f"&to={end}"
    if resume_key:
        q += f"&resumeKey={quote(resume_key, safe='')}"
    return q


def parse_cdx(text):
    """-> (list of {timestamp, original, ...}, resume_key or None)"""
    text = text.strip()
    if not text:
        return [], None
    rows = json.loads(text)
    if not rows:
        return [], None
    header, out, resume = rows[0], [], None
    body = rows[1:]
    if len(body) >= 2 and body[-2] == [] and len(body[-1]) == 1:
        resume = body[-1][0]
        body = body[:-2]
    for r in body:
        if len(r) == len(header):
            out.append(dict(zip(header, r)))
    return out, resume


def ts_to_unix(ts):
    ts = (ts + "00000000000000")[:14]
    return int(datetime.strptime(ts, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc).timestamp())


def thin(snapshots, min_gap_days):
    """Keep at most one snapshot per min_gap_days (snapshots sorted by time)."""
    out, last = [], None
    for s in snapshots:
        t = ts_to_unix(s["timestamp"])
        if last is None or t - last >= min_gap_days * 86400:
            out.append(s)
            last = t
    return out


def snapshot_url(ts, original):
    return f"https://web.archive.org/web/{ts}id_/{original}"


class WaybackSource(Source):
    name = "wayback"
    description = "old feed items from Internet Archive snapshots of each feed URL"
    interval = 4.0

    def prepare(self, conn):
        if not self.params.get("feeds"):
            rows = conn.execute("SELECT id FROM feeds ORDER BY id").fetchall()
            self.params["feeds"] = [r[0] for r in rows]
        self.params.setdefault("min_gap_days", 7)
        return self.params

    def plan(self, conn):
        return [str(f) for f in self.params["feeds"]]

    def run_unit(self, conn, unit):
        feed = conn.execute("SELECT * FROM feeds WHERE id=?", (int(unit),)).fetchone()
        if not feed:
            return 0
        snaps, resume = [], None
        while True:
            r = check_response(self.client.get(cdx_url(feed["url"], resume)))
            if r.status_code != 200:
                break
            page, resume = parse_cdx(r.text)
            snaps += page
            if not resume:
                break
        snaps.sort(key=lambda s: s["timestamp"])
        seen = {r[0] for r in conn.execute("SELECT snapshot FROM wayback_seen WHERE feed_id=?", (feed["id"],))}
        added = 0
        for s in thin(snaps, float(self.params.get("min_gap_days", 7))):
            if s["timestamp"] in seen:
                continue
            resp = check_response(self.client.get(snapshot_url(s["timestamp"], s["original"])))
            if resp.status_code == 200:
                try:
                    _, items = parse_feed(resp.content, now=ts_to_unix(s["timestamp"]))
                except ValueError:
                    items = []
                day = s["timestamp"][:8]
                added += store_items(conn, feed["id"], items, source="wayback",
                                     date_text=f"undated in feed; seen in archive snapshot "
                                               f"{day[:4]}-{day[4:6]}-{day[6:]}")
            conn.execute("INSERT OR IGNORE INTO wayback_seen (feed_id, snapshot) VALUES (?,?)",
                         (feed["id"], s["timestamp"]))
            conn.commit()
        return added
