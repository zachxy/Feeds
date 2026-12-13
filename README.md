# Feeds

A plain, text-first feed aggregator in the style of Craigslist and early Reddit.
It collects public RSS, Atom and JSON feeds, sorts them by category, lists the
latest headlines and writes a daily current-events quiz. It also keeps a
timeline that goes back as far as records go: old feed items from the Wayback
Machine, GDELT, Wikipedia, digitized newspapers and Wikidata, down to the Big Bang.

- Server-rendered HTML (Flask + Jinja). No JavaScript, ~30 lines of CSS, no images except the publisher's own inside an article.
- SQLite (PostgreSQL when it grows), feedparser, APScheduler, Claude API for
  category guesses and quiz questions.

## Setup

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # then add ANTHROPIC_API_KEY, SITE_URL, CONTACT
python scripts/seed.py        # import feed lists (see below)
python app.py                 # http://127.0.0.1:5000
```

`python app.py` starts the web server and the background jobs:

| job   | when                          | what |
|-------|-------------------------------|------|
| fetch | every 30 minutes (and 5 s after start) | fetch all due feeds |
| quiz  | 06:00 in `TZ_NAME` (server time if empty) | build today's quiz; also runs 20 min after start if today's is missing |

Set `RUN_SCHEDULER=0` to run only the web server, and use cron instead:

```cron
*/30 * * * *  cd /path/to/feeds && .venv/bin/python scripts/run_jobs.py fetch
0 6 * * *     cd /path/to/feeds && .venv/bin/python scripts/run_jobs.py quiz
```

Without an API key the app still runs: categories are guessed with keywords
(still flagged for review) and no quiz is made.

Run the tests with `python -m pytest`. To run them against PostgreSQL too, set
`TEST_DATABASE_URL=postgresql://...` (the tests wipe that database's `public` schema).

## Seeding

`scripts/seed.py` imports, in this order:

1. **Satire** — `data/satire_sites.txt` (compiled from Wikipedia's
   [List of satirical news websites](https://en.wikipedia.org/wiki/List_of_satirical_news_websites)),
   plus the live Wikipedia list when reachable, plus any `--satire-file`.
   Each site's feed is found with `discover()`: the URL itself, then
   `<link rel="alternate">` tags, then `/feed`, `/rss`, `/rss.xml`, `/atom.xml`,
   `/feed.xml`, `/index.xml`, `/feed.json`.
   For Salvatore Attardo's satirical news list (CC BY-NC-SA, non-commercial use
   only), save its site URLs one per line and pass `--satire-file that.txt`.
2. **plenaryapp/awesome-rss-feeds** (OPML, CC0). Folder names map to
   categories (`Tech` → tech, `Business & Economy` → business, `Funny` → other, …).
   Country folders are imported as news, with the country stored as `region`.
3. **f-ewald/news_rss** (`Name_Section;url`). The section is the category
   (`WP_Opinions` → opinion, `WP_Local` → local, `Reuters_Sports` → sports, …).
4. **scripting/feedsForJournalists** (OPML, no categories). Guessed by Claude
   from title and description, flagged for review.

Options: `--source-dir DIR` reads local clones instead of GitHub,
`--no-llm` uses keyword guesses, `--skip-satire`, `--no-wikipedia`.

Satire safety: any feed whose site is in the satire list (or already labeled
satire) is labeled satire whichever list it came from. The Onion, for example,
is in awesome-rss-feeds' "Funny" folder and still ends up as satire.

## Review queue

```sh
python scripts/review.py                    # pending submissions + guessed categories
python scripts/review.py approve 12 [news]  # discover the feed for submission 12 and add it
python scripts/review.py reject 12
python scripts/review.py label 345 satire   # set a category by hand
python scripts/review.py ok 345             # accept a guessed category
```

Guessed categories show a `?` on /feeds. Feeds with an unreviewed guess are
never used for the quiz, so a misfiled satire site can't leak into it.

## How fetching works

- `User-Agent: FeedsBot/1.0 (+CONTACT; feed reader for SITE_URL)`.
- robots.txt is read per host (cached 24 h); 401/403 on robots.txt means stay out.
- At most one request per host every 10 seconds, robots.txt included. Hosts are
  fetched in parallel, each host's feeds in sequence.
- Conditional requests with `If-None-Match` / `If-Modified-Since`; 304 is a success.
- Stored per item: title, link, published time, summary (plain text, ≤ 300 chars),
  and, if the publisher's feed itself carries the full article (500+ characters of
  text), that text for the reader view (see below).
  `content:encoded`, Atom `<content>` and JSON Feed `content_html` are never read.
- Duplicates: dropped when the normalized URL (lowercase host, no `www.`,
  no tracking parameters, no fragment, sorted query, http = https) is already
  stored, or when a title from the *same site* in the last 3 days is ≥ 90 %
  similar. The same story from different outlets is kept on purpose: that's
  independent coverage, and the quiz uses it.
- 5 failures in a row mark a feed `dead`; dead feeds are retried weekly, and one
  success brings them back.

## How the quiz works

1. Take items from the last 24 hours (widened to 48 if there are fewer than 10
   multi-source stories) from feeds in `QUIZ_CATEGORIES` (default `news,local`).
   Satire and opinion are always excluded, as are feeds with unreviewed categories,
   headlines that start with Opinion/Analysis/Editorial, and headlines about
   deaths, attacks, disasters and other tragedies.
2. Group headlines about the same story (shared words), and rank groups by how
   many independent sites covered them.
3. For each group, send only the stored headlines and summaries to Claude, which
   returns JSON: question, 4 options, answer, one-sentence explanation, or `skip`
   for tragedies, uncertain facts, opinion or politics gotchas. Answers are
   validated and options shuffled.
4. Store 10 questions with links to their source articles. Past quizzes stay at
   `/quiz/YYYY-MM-DD`.

LLM calls use `ANTHROPIC_MODEL` (default `claude-opus-5-5`) with structured
JSON output and server-side refusal fallback enabled (`fallbacks: "default"`).

## The historical archive

Every item, recent or ancient, lives in one `items` table and is labeled with
where it came from (`source`) and what it is (`kind`):

| source | kind | what is stored | coverage |
|--------|------|----------------|----------|
| feeds | headline | our own fetches, kept forever | from when you start |
| wayback | headline | items parsed from Internet Archive snapshots of each feed URL | ~1999 on |
| gdelt | headline | GKG article title, URL, date, outlet (no text) | 2015-02 on |
| gdelt | event | most-covered GDELT 1.0 event records, title written from the record's codes | 1979 – 2015-02 |
| wikipedia | event | one item per listed event on Portal:Current events and "<Year>" / "<Year> in <topic>" pages, linked to the article | ~1994 on (Portal); any year (Year pages) |
| chronicling america | archive page | newspaper page title + OCR snippet (≤ 300 chars), link to the page scan | 1756 – 1963 (check loc.gov for current coverage) |
| trove | archive page | Trove (National Library of Australia) article headline + snippet, link to the article | 1803 – 1955 and some later |
| papers past | archive page | Papers Past (National Library of New Zealand, via DigitalNZ) article headline + snippet | 1839 – 1980s |
| gallica | archive page | Gallica (Bibliothèque nationale de France) newspaper issue title, link to the scan | 1600s on; French |
| europeana | archive page | newspaper issues from European national libraries via Europeana | 1600s on; many languages |
| state newspaper archives | archive page | front pages from US state sites on Open ONI (Oregon, Nebraska, or any `base=`) | varies by state |
| state digital newspapers | archive page | articles from US state sites on Veridian (California, Colorado, Illinois, or any `base=`) | varies by state |
| internet archive | archive page | newspaper issues in Internet Archive collections (`collection=newspapers` by default) | varies |
| wikidata | event | items with "point in time" (P585) or "start time" (P580) and an English Wikipedia article | Big Bang to today |
| curated | event | 12 deep-time milestones in `data/deep_time.tsv` (Big Bang, Earth, Moon, ...) | 13.8 billion years ago on |

`curated` is an extra, small source so the far past is never empty while the
Wikidata job runs.

Each line on a list page shows `[satire]` (always, for satire), the kind tag
(`[headline]`, `[event]`, `[archive page]`), the outlet, `via <source>`, the
category and the date. A `*` marks a date that is approximate or came from the
source's own date text (hover to read it).

### Dates

Normal datetime columns can't hold 500 BCE or 4.5 billion years ago, so each
item stores:

- `year` — signed 64-bit, astronomical numbering (1 BCE = 0, 2 BCE = −1)
- `month`, `day`, `seconds` (seconds into the day, UTC) — all nullable
- `precision` — second / day / month / year / decade / century / millennium /
  million years / billion years
- `uncertain` and `date_text` — set when the source says "c.", gives a range,
  or when a feed item had no date (then the fetch or snapshot time is used)
- `sort_key` — one integer for ordering and range queries:
  `((year*16 + month)*32 + day)*86400 + seconds`

Dates are shown only to their precision: "Mar 4, 1865", "490 BCE",
"c. 30th century BCE", "c. 4.54 billion years ago". Wikidata dates before 1582
that Wikidata marks as Julian are shown as Julian dates; sorting uses the
proleptic Gregorian value.

### Browsing

Every list page (`/`, `/c/…`, `/f/…`, `/onthisday`, `/my`) has a GET form, so
every view is a shareable URL:

| parameter | values |
|-----------|--------|
| `from`, `to` | `1865`, `-500` or `500 bce`, `44 BC`, `1865-03`, `1865-03-04`, `-44-03-15`, `1960s`, `1800s`, `19th century`, `5th century bce`, `66 million years ago`, `4.5 bya`, `today`, `this week`, `this month`, `this year`, `this decade`, `this century`, `all time` |
| `sort` | `new` (default), `old`, `random` (+ `seed`), `far` (far past first), `near` (near past first) |
| `cat` | news, satire, science, … |
| `type` | headline, event, archive |
| `lang` | a language code: `en`, `es`, `zh`…; `und` = unknown |
| `zoom` | millennia, centuries, decades, years, months, days: counts per period, each linking into it |
| `page` | 100 items per page |

Without a `to`, lists stop at the end of today, so scheduled future events
don't push out the news; `to=all time` includes them. `far` / `near` sort by
distance from now, so they differ from `old` / `new` only when future-dated
items are included. Random order uses the seed in the URL, so paging and
sharing keep the same order; "shuffle again" picks a new seed.

Long empty stretches in a list are marked "— no items between X and Y —", and
an empty range links to the nearest earlier and later items.

### Languages

Every item has a language (ISO 639-1 code). Single-language sources
(Wikipedia, Wikidata labels, the curated list, Chronicling America) are
English. Other headlines are recognised from their text: writing systems
settle most non-Latin languages, and the commonest short words tell
Latin-script languages apart (`feedsapp/lang.py`, no outside service). When a
headline is too short or full of names to tell, the feed's own declared
language is used (`<language>` in RSS, `xml:lang` in Atom, `language` in JSON
Feed), and otherwise it is `und` (unknown). Items stored before languages
were recorded get one a batch at a time during the scheduled runs. The menu
on each list page lists the languages present, with counts; non-English
headlines carry a small tag such as `[es]`.

### Back-filling

Each source runs as a resumable batch job. A job splits its work into units
(a feed, a month, a day, a file, a time window) and saves its position after
each unit, so it can be paused, killed or crash and carry on later.

```sh
python scripts/backfill.py sources                       # list sources
python scripts/backfill.py create curated                # quick: 12 deep-time items
python scripts/backfill.py create wikidata               # Big Bang to today, in time windows
python scripts/backfill.py create wikipedia-years start_year=1800 end_year=1900
python scripts/backfill.py create wikipedia-current-events start=2004-01
python scripts/backfill.py create wayback min_gap_days=14
python scripts/backfill.py create chronicling-america start=1865-01-01 end=1865-12-31 per_day=10
python scripts/backfill.py create gdelt-articles start=20240101 end=20241231 every=8
python scripts/backfill.py create trove start=1901-01-01 end=1901-01-31 per_day=20      # needs TROVE_API_KEY
python scripts/backfill.py create digitalnz start_year=1900 end_year=1900               # needs DIGITALNZ_API_KEY
python scripts/backfill.py create gallica start=1898-01-01 end=1898-01-31
python scripts/backfill.py create europeana start_year=1848 end_year=1848               # needs EUROPEANA_API_KEY
python scripts/backfill.py create oni site=oregon start=1912-04-01 end=1912-04-30
python scripts/backfill.py create veridian site=california start=1906-04-18 end=1906-04-30
python scripts/backfill.py create iarchive start=1938-01 end=1938-12
python scripts/backfill.py create gdelt-events start=1979-01-01 end=1990-12-31
python scripts/backfill.py run                           # run all pending jobs (one thread each)
python scripts/backfill.py list                          # state, progress, last message
python scripts/backfill.py log 3 50                      # last 50 log lines of job 3
python scripts/backfill.py pause 3                       # stops after the current unit
python scripts/backfill.py resume 3 && python scripts/backfill.py run 3
```

Ctrl-C pauses every running job. Temporary errors (HTTP 429/5xx) retry the
same unit with back-off; other errors skip the unit and are logged; 20 errors
in a row mark the job `failed` (resume it once the cause is fixed). Re-running
a job is safe: items are unique by normalized URL or source ID.

Politeness: one request at a time per source, 1.5 s (Wikipedia) to 5 s
(Wikidata) apart, with the same `User-Agent` as the fetcher; override with
`interval=SECONDS`. Large GDELT files are streamed to `data/cache` and deleted
after use. These documented APIs are called directly (robots.txt is not
consulted for them); feed sites still go through robots.txt.

`/status` shows item counts and date ranges per source, the job list and the
database size.

On a hosted PostgreSQL plan with a size limit, back-fills pause by themselves
when the database reaches `BACKFILL_MAX_DB_MB` (default 400, under Neon's
free 0.5 GB; 0 turns the check off). Raise it after upgrading the plan, then
`scripts/backfill.py resume ID` and `run`.

### Moving to PostgreSQL

SQLite is fine for tens of millions of rows, but when the database passes
about 10 GB the app logs a warning and `/status` shows one. Then:

```sh
pip install "psycopg[binary]"
createdb feeds
python scripts/migrate_to_postgres.py postgresql://user:pass@localhost/feeds
# add DATABASE_URL=postgresql://user:pass@localhost/feeds to .env, restart
```

The same code runs on both; the tests run on both.

## Deploy your own copy (Vercel)

[![Deploy with Vercel](https://vercel.com/button)](https://vercel.com/new/clone?repository-url=https%3A%2F%2Fgithub.com%2Fzachxy%2FFeeds&project-name=feeds&repository-name=feeds&env=CRON_SECRET,ANTHROPIC_API_KEY,TZ_NAME&envDescription=CRON_SECRET%3A%20any%20long%20random%20string.%20ANTHROPIC_API_KEY%3A%20for%20quizzes%20(optional).%20TZ_NAME%3A%20e.g.%20America%2FNew_York&envLink=https%3A%2F%2Fgithub.com%2Fzachxy%2FFeeds%23deploy-your-own-copy-vercel)

The button copies this repository into your GitHub account and deploys it to
Vercel. Then:

1. **Add a database.** In the new Vercel project open **Storage**, add a
   Postgres database (Neon) and connect it. Check under **Settings →
   Environment Variables** that `DATABASE_URL` holds its `postgresql://…`
   string (add it under that name if the integration used another), then
   **Redeploy** (Deployments → ⋯ → Redeploy). Until then every page shows a
   short "setup needed" page.
2. **Nothing else is required.** The first scheduled runs fill the empty
   database by themselves: the approved publishers, the three GitHub lists,
   then the satire sites' feeds, a few steps per run. Feeds with no label in
   their list get keyword guesses flagged for review (`scripts/review.py`).
   Set `AUTO_SEED=0` to turn this off and seed from your computer instead
   (`python scripts/seed.py` with the same `DATABASE_URL` in `.env`).
3. **Run it often (recommended).** On its own, Vercel runs the scheduled work
   once a day (`vercel.json`), so seeding and fetching would take days. For a
   run every 10 minutes, in your copy on GitHub open **Settings → Secrets and
   variables → Actions**: add the variable `FEEDS_URL` (your site address)
   and the secret `CRON_SECRET` (the same value as in Vercel). The workflow in
   `.github/workflows/feeds-cron.yml` then calls `/cron/work`.

`SITE_URL` defaults to the Vercel production address; set it if you use your
own domain. To let others copy your copy in turn, tick **Template repository**
in its GitHub **Settings → General**.

### How it runs on Vercel

Three differences from `python app.py`: the database must be PostgreSQL
(Vercel keeps no files), nothing runs in the background (a schedule calls
`/cron/work` instead), and each call has a time limit (work is done in chunks
that carry on in the next call).

- **Variables:** `CRON_SECRET` (required for `/cron/work`; Vercel's own cron
  sends it), `ANTHROPIC_API_KEY` (quizzes and LLM category guesses), `TZ_NAME`
  (for the 6:00 quiz), `CONTACT`, `SITE_URL`, `WORK_BUDGET_SECONDS`,
  `AUTO_SEED`, `APPROVED_SOURCES_OFF`.
- **Time limit and quizzes.** Each run works for `WORK_BUDGET_SECONDS`
  (default 50, safe under any plan's limit). Quizzes get up to half of each
  run once the budget is 90 or more: questions are written five at a time
  and saved one by one, so a quiz not finished in one run is carried on in
  the next, without asking about the same story twice. To turn quizzes on,
  raise the function time limit in **Settings → Functions** (e.g. 300
  seconds, if your plan allows it) and set `WORK_BUDGET_SECONDS` about 60
  below it (e.g. 240). Until today's quiz is ready, /quiz shows the latest
  finished one; `/status` lists each quiz's progress and its last error.
- **Database size.** Neon's free tier holds the feed list and months of
  headlines; a large history back-fill won't fit. Run back-fills
  (`scripts/backfill.py`) from your computer with the same `DATABASE_URL`.
- About a thousand feeds take several runs to get through, and login cookies
  are https-only.

These settings were written without access to Vercel's documentation. If
Vercel rejects `vercel.json`'s cron entry, delete that file and rely on
GitHub Actions. The deploy button's link format is also unverified; if it
fails, use **Add New → Project** in Vercel and import your fork.

## Accounts and "my feed"

`/login` registers or logs in with a username and password (no email). Logged
in, `/settings` picks the topics, categories and sources that make up `/my`
(it shows anything matching any of them), and any list view can be saved by
name ("1960s science, random"). Without an account the same choices are kept
in a cookie (up to 200 sources, 300 hidden sources and 50 views) and are moved
into the account when you register or log in.

**Hiding a source.** Every headline has a "hide" link; a source's own page
(`/f/<id>`) has "add to my feed", "remove from my feed", "hide everywhere"
and "show again" buttons. A hidden source is left out of every list on the
site for that visitor (its own page still shows it). `/settings` finds sources
by name or address, with "in my feed" and "hide" columns, and lists hidden
sources with a "show again" button.

### Topics

Finer than categories: politics, world, business & money, tech, science,
health, environment & climate, sports, entertainment, music, books & culture,
fashion & beauty, food, travel and gaming (`feedsapp/topics.py`). Each item's
topic comes, in order, from the feed entry's own tags, the section in the
article's link (`/politics/`, `/style/`), the feed's topic when it is a
section feed ("BBC News - Technology"), or words in the headline when they
point clearly one way; otherwise it has none ("general"). No outside service
is used. Every list page has a topic menu and a row of topic links
(`?topic=politics`); items stored before topics existed get one during the
scheduled runs, a few thousand at a time.

Passwords are hashed (werkzeug, scrypt); a username is locked for 15 minutes
after 10 failed logins; every form that changes something carries a CSRF token.

## Daily briefing (/today)

`/today` shows the latest daily briefing, and `/today/YYYY-MM-DD` past ones:
"need to know" (the stories most outlets covered) and "small talk" (sports,
music, film and TV, tech), each story with links to the stored headlines it
came from. For now briefings are written by hand as JSON files in
`data/briefings/` (shape in `feedsapp/briefing.py`) and loaded with

    python scripts/briefing.py load data/briefings/2026-12-13.json

Sources are item ids or text from a headline's title; satire and opinion are
never kept as sources.

**Made automatically each morning.** After 6:00 local time (`TZ_NAME`) the
scheduled job drafts the day's briefing, unless one was written by hand:

- *need to know*: the 7 stories covered by the most separate outlets in the
  last 36 hours, in news topics (politics, world, business, health,
  environment, science, or none);
- *small talk*: sports (4), music, film & TV and tech (2 each), fashion and
  food (1 each), never about deaths, attacks or disasters;
- lists, guides, shopping and live blogs are left out, as are satire,
  opinion and feeds whose category is still a guess.

The draft uses the outlets' own headlines and summaries, so it works without
an API key. With the Claude API set up, each story is then rewritten into a
short summary with extra details (injuries, what's next) and, for small talk,
an "if it comes up" line, using only the stored text. Stories are written a
few at a time and saved as they go; anything left unwritten (a time limit, a
failed call, no API credit) is tried again by later runs that day. `python
scripts/briefing.py make` does the same by hand.

**A quiz for each briefing** (`/quiz/briefing/YYYY-MM-DD`, linked from the
briefing): one question per story, never about deaths, attacks, disasters or
injuries. With the Claude API set up it waits for the briefing to be written,
then the quiz writer makes the questions from each story's stored headlines
and summaries. Without it (no key, or the API refused for lack of credit, in
which case it isn't tried again for 3 hours), fill-in-the-blank questions are
made from the headlines at once: a name or amount at least two outlets agree
on is left out, and the wrong options are names from the briefing's other
stories.

## History quizzes

- `/quiz/history` — "this day in history": 10 questions from items dated
  today's month and day in any year. Written once a day at 06:00 with the
  news quiz (or on the first visit).
- `/quiz/range` — pick any `from` / `to`; the quiz is written in the
  background and kept at `/quiz/r/<id>`. At most `RANGE_QUIZ_DAILY_LIMIT`
  new range quizzes a day (default 20), because each one costs API calls.

Same rules as the news quiz: 4 options, one correct, built only from the
stored title, summary and date text, each linked to its source. Satire,
opinion, feeds with unreviewed categories and GDELT event records (whose titles
are machine-written) are never used, and items from the last 5 years about
deaths, attacks or disasters are skipped.

## Reader view

Every headline links to `/i/<id>`, a plain page inside Feeds with the item's
text, its tags and date, a link to the original, and the items just before
and after it on the timeline. Full text is shown only where it may be:

| source | text shown | licence line on the page |
|--------|------------|--------------------------|
| feeds, wayback | the full article *if the publisher put it in its own feed* (`content:encoded`, Atom `<content>`, JSON Feed `content_html`/`content_text`, or a long `<description>`) | "as published in <feed>'s own feed. © the publisher." |
| chronicling america | the page's OCR text, fetched once from `…/seq-N/ocr.txt` on first view | public domain; OCR may contain errors |
| wikipedia, wikidata events | the article's plain-text extract and lead image, fetched once from the Wikipedia API on first view | CC BY-SA 4.0 with a link to the licence; image links to its file page |
| everything else (GDELT, teaser-only feeds) | the stored summary | — |

Article web pages are never fetched or scraped. The text is rebuilt as plain
HTML (paragraphs, headings, quotes, list items) with no markup, scripts or
links from the source. Images stay on the publisher's server and are linked
with `referrerpolicy="no-referrer"`; only `/i/` pages allow images
(`img-src https:` in the CSP), only https images are kept, tracking pixels
are dropped, and each page is capped at 100,000 characters and 30 images.
A failed lazy fetch shows the summary and is retried after a week. The quizzes
still use only titles and summaries.

### Approved sources: whole articles from publishers that allow it

A few publishers license their articles for republishing. For those sites
only, the article page fetches the story from the publisher's own page,
keeps just the article text (no menus, sharing buttons, related links or
ads), and shows the credit line and licence the publisher asks for, plus a
`rel="canonical"` link to the original. The list lives in
`feedsapp/licensed.py`:

| Source | Licence | Notes |
|---|---|---|
| The Conversation | CC BY-ND 4.0 | no edits: an article too long to show whole isn't shown; images off |
| KFF Health News | CC BY-NC-ND 4.0 | non-commercial use only; no edits; images off |
| Global Voices | CC BY 3.0 | images on |
| Wikinews | CC BY 2.5 | feed found on the site |
| NASA | public domain (US government) | news releases; images on |
| NIH news releases | public domain (US government) | images off |

Images are off where photos often come from agencies the licence doesn't
cover. Pages are fetched with robots.txt respected, at most one request per
host per 10 seconds, once per article; a failed fetch shows the summary and
is retried a week later. Satire is never fetched this way.

**Check each publisher's current terms before relying on this.** Some ask for
things a plain-text page doesn't do, such as including their tracking pixel
or republishing within a time limit; ProPublica is left out for that reason.
Turn any source off with `APPROVED_SOURCES_OFF=theconversation,kffhealthnews`
or `"enabled": False` in the file. BBC, CNN, Reuters, AP, the New York Times
and similar outlets don't allow republishing and stay as summary plus link.
To add the approved feeds to an existing database:
`python scripts/seed.py --only-approved`.

## Pages

| path | what |
|------|------|
| `/` | latest items, 100 per page, plus the browsing controls above |
| `/c/<category>` | one category |
| `/feeds` | every feed; `?sort=name\|site\|category\|items\|updated\|status&dir=asc\|desc` |
| `/f/<id>` | one feed's items |
| `/i/<id>` | one item in plain text (reader view), with a link to the original |
| `/onthisday` | items dated today's month and day across all years (`?month=3&day=4`) |
| `/my`, `/settings` | your feed and its settings |
| `/login` | log in or register |
| `/quiz`, `/quiz/YYYY-MM-DD` | news quiz (POST to check answers) |
| `/quiz/history`, `/quiz/range` | history quizzes |
| `/submit` | suggest a feed |
| `/status` | archive counts per source, back-fill jobs, database size |
| `/about` | how feeds and the archive are sourced and labeled |

## What could not be checked here

This code was written in a sandbox that could reach GitHub but not
archive.org, GDELT, Wikipedia, loc.gov or Wikidata. The importers were written
from the services' documented formats and tested against small hand-made
samples, not live responses. Before a long back-fill, run each source for a
short range and look at the results. The assumptions most likely to need a fix:

- **Wayback**: CDX JSON layout and the `id_` raw-snapshot URL form.
- **GDELT**: column positions in the GKG 2.0 and Events 1.0 files, and the
  `<PAGE_TITLE>` tag in the GKG extras column.
- **Chronicling America**: the loc.gov JSON field names (the old
  chroniclingamerica.loc.gov API is supported with `api=legacy`) and the
  current date coverage.
- **Open newspaper archives** (`feedsapp/history/newspapers.py`): written from
  each service's documentation without reaching it. Most likely to need a fix:
  Trove's date query and `X-API-KEY` header, DigitalNZ's collection filter and
  `Authentication-Token` header, Gallica's SRU query for daily issues,
  Europeana's `theme=newspaper` and `X-Api-Key` header, Veridian's search
  parameters and XML element names (the least certain), and the Internet
  Archive collection name. Keys go in headers, never URLs, so they don't reach
  job logs. Free keys: Trove (trove.nla.gov.au, "Using the API"), DigitalNZ
  (digitalnz.org/developers), Europeana (pro.europeana.eu, "Get your API key");
  put them in `.env` (and in Vercel only if jobs run there).
- **Wikidata**: year numbering of BCE dates in query results, Julian/Gregorian
  handling, and whether the windowed queries finish within the query timeout.
- **Wikipedia**: page-structure parsing of Current events and Year pages, which
  varies between years.

## Schema (version 2)

```
feeds                                   items  (every headline, event and archive page)
-----------------------------           ---------------------------------------------
id              PK          <---+       id            PK
url             UNIQUE          +------ feed_id       FK feeds.id, NULL for non-feed items
title, site_url, description            source        feed|wayback|gdelt|wikipedia|chronam|wikidata|curated
category        news|satire|...         kind          headline|event|archive
category_source list|llm|heuristic|manual category    copied from the feed, or guessed per item
needs_review    0/1                     title, link, summary (<= 300 chars), source_name
source_list, region                     norm_url, title_key, host        (dedupe)
status          ok|dead                 uniq_key      UNIQUE  (norm_url or "<source>:<id>")
fail_count, last_error                  year          BIGINT, astronomical (1 BCE = 0)
etag, last_modified                     month, day, seconds              nullable
last_fetched_at, last_success_at        precision     second|day|month|year|decade|century|
last_item_at, created_at                              millennium|million years|billion years
     ^                                  uncertain 0/1, date_text
     |                                  sort_key      BIGINT  (ordering and ranges)
user_feeds (user_id, feed_id)           published_at, fetched_at          unix time, if known
user_categories (user_id, category)
     |                                  indexes: sort_key; (year,month,day); (month,day);
     v                                  (category,sort_key); (kind,sort_key); (source,sort_key);
users                                   (feed_id,sort_key); (host,sort_key); norm_url
-----------------------------
id PK, username UNIQUE, pw_hash         quizzes                       questions
created_at                              ----------------------        -----------------------
     |                                  id         PK   <-------+     id           PK
saved_views                             kind       daily|onthisday|range  quiz_id FK
(user_id, name, query) UNIQUE           params     "" | "MM-DD" | "lo..hi" position, question
login_failures (username, ts)           quiz_date  YYYY-MM-DD         options_json, answer_index
                                        status     pending|ready|failed  explanation
submissions                             UNIQUE(kind, params, quiz_date) sources_json
-----------------------------
id, url, note, status, created_at       backfill_jobs                 backfill_log
                                        ----------------------        -----------------------
meta (key, value)                       id, source, params (JSON)     job_id, ts, message
  schema_version, secret_key            state pending|running|pausing|paused|done|failed
                                        cursor, units_total, items_added, errors
wayback_seen (feed_id, snapshot)        last_message, created_at, updated_at

item_bodies (reader view text, only where licensed)
-----------------------------
item_id PK/FK items.id, blocks_json [{t: p|h|q|li|pre|img, x | src, alt}],
chars (0 = failed lazy fetch), license feed|wayback|chronam|wikipedia, origin, fetched_at
```

A version-1 database (from before the archive) is upgraded in place the first
time the new code opens it.

## Layout

```
app.py                 python app.py
feedsapp/config.py     .env settings, category list
feedsapp/db.py         schema, connection
feedsapp/polite.py     HTTP client: robots.txt, per-host rate limit, size cap
feedsapp/parse.py      feed bytes -> items (feedparser + JSON Feed)
feedsapp/dedupe.py     URL normalization, title similarity
feedsapp/fetcher.py    fetch job, failures, dead feeds
feedsapp/opml.py       OPML importer
feedsapp/discover.py   find a site's feed
feedsapp/categorize.py list-label mapping, LLM guess, satire list
feedsapp/llm.py        Claude API wrapper
feedsapp/quiz.py       story selection, question generation (news and history)
feedsapp/jobs.py       APScheduler jobs
feedsapp/web.py        routes
feedsapp/hdate.py      deep-time dates: sort keys, parsing "500 bce", precise display
feedsapp/items.py      the one place items are inserted
feedsapp/reader.py     reader view: feed full text, Wikipedia and OCR text, HTML -> plain blocks
feedsapp/browse.py     date range, sort, filters, zoom counts, gaps
feedsapp/accounts.py   users, cookie settings, saved views, CSRF
feedsapp/history/      back-fill job runner and one module per source
scripts/               seed.py, review.py, run_jobs.py, backfill.py, migrate_to_postgres.py
vercel.json            Vercel: daily backup run of /cron/work (12:30 UTC, after 6 am in US time zones)
.github/workflows/     feeds-cron.yml: calls /cron/work every 10 minutes
tests/                 parser, dedupe, fetch, quiz, web, dates, sources, jobs, archive pages
```

## Search and filters

Every list page has a search box over item titles and summaries, the whole
archive included: `rail strike` (both words; "strikes" matches too),
`"rail strike"` (that phrase), `rail -strike` (leave out), `rail or bus`.
Searching sorts by best match unless another order is picked. PostgreSQL uses
its full-text search over a GIN index (`items_search`, about 17 MB for 150,000
items); SQLite uses an FTS5 table kept in step by triggers. Both are created by
`db.init`; on a large PostgreSQL database, create the index once by hand first
(it took 6 seconds for 150,000 items) so a cold start doesn't build it.

Under "more filters": sort, kind (news headlines, history events, old
newspaper pages), language, source (matches source names, e.g. `bbc`), and
one-click rows for categories, topics and dates (recent decades and
centuries), plus the timeline (counts per period). The category, topic, kind and language
choices show counts under the filters in use (each menu ignores its own
choice, so it shows what picking another would give), and choices with
nothing are left out. On PostgreSQL the four menus are counted in one pass
(GROUPING SETS; about 0.3 s over 150,000 items) and cached for five minutes. A line above the results
lists each active filter with a ✕ that removes just it, the number of items
(counted up to 1,000), and "clear all". A date that can't be read gets a
suggested fix ("did you mean 1865?").

## Speed reading the briefing (/today/read)

`/today/read` (or `/today/<date>/read`) shows the briefing one word at a time
in a fixed spot, with the letter the eye should rest on in red (RSVP). It pauses
longer at commas and full stops and between stories. Controls: play/pause
(space, or tap the word), back and forward a sentence (← →) or a story ([ ]),
and speed from 150 to 3,000 words a minute (↑ ↓, remembered in the browser).
Section links (and { } keys, and section buttons) jump between "Need to know" and
the small-talk sections; the story list is grouped by section. It
is the one page that runs JavaScript, because nothing else can time words; its
inline script is allowed by a per-request nonce, and without JavaScript the page
links to the normal briefing.


### Speed reading any list of headlines

Every list page (home, categories, a feed, my feed, on this day, search
results, any date range or sort) has a **speed-read these headlines** link.
It opens the same list with `read=1` added, so every filter carries over, and
reads the page's 100 headlines one after another with the same controls,
skipping by headline instead of by story. Sections group the headlines by
time ("last hour", "1960s", "5th century BCE"), or in blocks of 20 for random
and best-match order.

- **Stop and read:** the "stop and read article" button (or `o`) pauses and
  opens the headline's article page in Feeds. That page shows
  **← keep speed-reading**, which goes back and carries on, playing, from the
  next headline (`at=` and `play=1` in the address). The browser's back
  button also returns to the headline you stopped on, paused.
- **Paging:** at the end of the 100, a playing reader moves on to the next 100
  by itself.
- **Satire:** satire headlines are read with "[satire]" as their first word
  and show the red [satire] tag while on screen.

The keep-reading link only ever points at a speed-reader page on this site.

## UI/UX checks (uitest/)

`python uitest/run.py` builds a demo database (every category and item kind,
satire, other languages, very long titles, dead feeds, history back to the Big
Bang, a reader article, quizzes, a briefing and an account `demo` /
`demo-password`), starts the app on a spare port with background jobs off, and
loads 33 pages on a phone (375 px) and a desktop (1280 px) screen. It needs
Node.js with Playwright, and `npm install` in `uitest/` once (for axe-core).

Each page is checked for: status code, server time, page weight under 200 KB,
no sideways scrolling, no JavaScript, no images outside articles, CSS under 50
lines, white background, system font, default link colours, no shadows,
rounding or animation, one h1 and heading order, text at least 12 px, form
controls at least 24 px tall, no empty links, satire always labelled, readable
line length, and accessibility (axe-core, WCAG 2.2 AA). It also answers a quiz,
uses the date form, hides a source, logs in, and follows every internal link.
Screenshots and `report.txt` go to `uitest/out/`; the exit code is 1 if any
check fails.

## Security checks (sectest/)

`python sectest/run.py` attacks a local copy of the site and prints a report
(also saved to `sectest/out/report.txt`); it exits with 1 if anything fails.
`--quick` skips the two dependency audits, which need the internet. It needs
`pip install bandit pip-audit` and, for the browser check, the same Node and
Playwright setup as `uitest/` (`cd uitest && npm install`).

It builds the UI harness's sample database, then plants script and HTML
payloads in every field outside sources or visitors can set (feed titles,
headlines, summaries, links, article text, quiz and briefing text,
suggestions), and checks:

- **Headers and cookies:** a strict Content-Security-Policy with no unsafe
  script sources, no framing, `nosniff`, no referrer, no server version, and
  on Vercel HSTS plus `Secure`, `HttpOnly`, `SameSite` session cookies.
- **CSRF:** every POST route the app has (read from Flask's route list, so new
  ones are covered automatically) must refuse a missing or forged token. Only
  the quiz-grading forms, which change nothing, are exempt.
- **XSS:** no payload appears unescaped on 21 pages or in any of 15 query
  parameters; no `javascript:`/`data:` links; templates never evaluate
  `{{ }}` from data. Every page is also loaded in Chromium **with the CSP
  turned off**, so an escaping bug can't hide behind the CSP.
- **SQL injection:** 12 classic payloads in 13 parameters on 3 pages: no
  server errors, no database error text, and search can't be widened.
- **Open redirects** through `next=` and saved views, **accounts** (slow
  password hashes, one message for unknown user and wrong password, new
  session at login, POST-only logout, lockout after 10 failures, minimum
  password length), the **cron endpoint** (secret only in the header, compared
  in constant time, looks absent otherwise), **files** (`/.env`, `/feeds.db`,
  source code) never served, request bodies over 256 KB refused, and no
  tracebacks on error pages.
- **SSRF:** the outgoing HTTP client refuses private, loopback, link-local and
  cloud-metadata addresses (including tricks like `0x7f000001`, `2130706433`,
  `[::ffff:127.0.0.1]`), non-http schemes, and redirects into any of them.
- **Code and history:** bandit (medium and high), no template that turns
  escaping off, no request value formatted into SQL, `.env` and databases
  git-ignored, a scan of **every commit** for API keys, database passwords
  and tokens, then pip-audit on `requirements.txt` and npm audit on the
  harness tools.

SQL that bandit flags but that only formats fixed column names, `?`
placeholders or clauses built from those is marked `# nosec B608`.

Not covered: Vercel's and Neon's own settings, denial of service, and a DNS
answer that changes between the SSRF check and the request (the check runs
on every redirect hop, which covers the common cases).

## Local news by area

Local sources are listed in `data/local_sources.txt` (one line each: areas,
name, site, and optionally feed addresses to try first), with the areas
defined in `feedsapp/areas.py`. It starts with Dallas–Fort Worth: Dallas,
Fort Worth, Arlington, Southlake, Grapevine, Colleyville, Keller, Plano and
Frisco.

- **Importing:** the scheduled work imports a few new list lines per run, so
  a deploy picks the list up on its own. `python scripts/seed_local.py` does
  them all at once and prints what happened; `--status` only prints, and
  `--retry` tries skipped sources again. Each source is tagged with its
  areas and filed under "local". Sources with no feed, or whose robots.txt
  forbids it, are skipped and shown as such.
- **Choosing areas:** the local page (/c/local) asks new visitors which areas
  they want, and then shows only those, with links to each area, "all local
  news" and "change your areas". The choice is kept in the account or, without
  one, in the cookie, and can be changed in settings ("local news areas").
  Followed areas are also part of "my feed".
- **Regions and places:** ticking "Dallas–Fort Worth (all)" includes every
  place in it plus region-wide outlets (TV stations, KERA). Ticking a place,
  such as Southlake, shows only that place's own sources (city hall, school
  district, local papers and magazines).
- **Any list:** every list page's "more filters" has an **area** menu
  (`?area=southlake`).

To add a place, add a row to `AREAS` in `feedsapp/areas.py` and its sources to
the list file.

### France: Saint-Béat-Lez and the areas around it

Areas form a tree: France (national news) → Occitanie → Haute-Garonne (31)
→ Comminges → Saint-Béat-Lez (31440), and Toulouse. With **"also show news
from the wider areas around them"** ticked (the default), following only
Saint-Béat-Lez also brings Comminges, Haute-Garonne, Occitanie and national
French news, but not every other town. The same works for Dallas–Fort Worth:
following Southlake also brings the region-wide outlets. French national
outlets already imported from the country lists are tagged "France" too.

## Translation (optional, no AI)

Foreign-language headlines and articles can be shown in English through a
free machine-translation service, chosen by environment variable:

| Service | Set | Free allowance |
|---|---|---|
| LibreTranslate (recommended) | `LIBRETRANSLATE_URL` (and `LIBRETRANSLATE_API_KEY` if your server needs one) | unlimited on your own server |
| DeepL API Free | `DEEPL_API_KEY` | 500,000 characters a month |
| MyMemory (used when neither is set) | nothing | about 5,000 characters a day |

`deploy/libretranslate/` has a ready-made setup for a free Hugging Face
Space. `TRANSLATE_DAILY_CHARS` overrides the daily character budget.

- **Settings → translation:** "show English translations" turns English
  headlines on in every list and the speed reader, marked "[translated from
  fr]" with the original on hover, and opens articles in English.
- **Automatic:** each scheduled run translates the titles of new
  foreign-language headlines from local-area sources, within the budget.
- **On request:** foreign-language article pages have a "translate into
  English" button (title, summary and as much of the stored text as the
  day's budget allows), kept for everyone and labelled as a machine
  translation with a link back to the original. When the budget is used up
  the page offers Google Translate instead (that opens Google's site).
