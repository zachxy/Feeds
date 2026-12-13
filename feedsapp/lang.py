"""Languages of feeds and items.

Each item gets a language code (ISO 639-1, e.g. "en", "es"), from, in order:
  1. its source, for sources in one language (Wikipedia, Wikidata labels, the
     curated list and Chronicling America are read in English);
  2. what its own headline looks like (detect() below), when that is clear;
  3. the language its feed declares (<language> in RSS, xml:lang in Atom,
     "language" in JSON Feed);
  4. "und" (undetermined) when none of these says.

detect() needs no outside service: writing systems settle most non-Latin
languages, and the commonest short words tell Latin-script languages apart.
It answers only when the evidence is clear, so a short headline full of
names gets "" rather than a guess.
"""
import re
import unicodedata

UNKNOWN = "und"

NAMES = {
    "ar": "Arabic", "bg": "Bulgarian", "bn": "Bengali", "ca": "Catalan", "cs": "Czech",
    "da": "Danish", "de": "German", "el": "Greek", "en": "English", "es": "Spanish",
    "fa": "Persian", "fi": "Finnish", "fr": "French", "he": "Hebrew", "hi": "Hindi",
    "hr": "Croatian", "hu": "Hungarian", "id": "Indonesian", "it": "Italian", "ja": "Japanese",
    "ko": "Korean", "ms": "Malay", "my": "Burmese", "nl": "Dutch", "no": "Norwegian",
    "pl": "Polish", "pt": "Portuguese", "ro": "Romanian", "ru": "Russian", "sk": "Slovak",
    "sr": "Serbian", "sv": "Swedish", "sw": "Swahili", "ta": "Tamil", "th": "Thai",
    "tl": "Tagalog", "tr": "Turkish", "uk": "Ukrainian", "ur": "Urdu", "vi": "Vietnamese",
    "zh": "Chinese", UNKNOWN: "unknown",
}

SOURCE_LANG = {"wikipedia": "en", "wikidata": "en", "curated": "en", "chronam": "en",
               "trove": "en", "digitalnz": "en", "gallica": "fr", "oni": "en", "veridian": "en"}

_ALIASES = {"iw": "he", "in": "id", "ji": "yi", "nb": "no", "nn": "no", "jp": "ja",
            "cn": "zh", "kr": "ko", "gr": "el", "ua": "uk", "se": "sv", "dk": "da",
            "fil": "tl", "zho": "zh", "eng": "en", "spa": "es", "fra": "fr", "fre": "fr",
            "deu": "de", "ger": "de", "por": "pt", "rus": "ru", "ara": "ar", "jpn": "ja"}


def normalize(code):
    """'en-US', 'EN_gb', 'eng' -> 'en'. '' for anything unrecognisable."""
    c = re.split(r"[-_\s;,]", (code or "").strip().lower(), maxsplit=1)[0]
    c = _ALIASES.get(c, c)
    return c if re.fullmatch(r"[a-z]{2}", c) else ""


def valid(code):
    return code == UNKNOWN or bool(re.fullmatch(r"[a-z]{2}", code or ""))


def name(code):
    return NAMES.get(code, code)


# ------------------------------------------------------------- detection

# (language, first codepoint, last codepoint) for writing systems used by
# essentially one language in news.
_SCRIPTS = [
    ("ko", 0xAC00, 0xD7AF), ("ko", 0x1100, 0x11FF), ("ja", 0x3040, 0x30FF),
    ("el", 0x0370, 0x03FF), ("he", 0x0590, 0x05FF), ("hi", 0x0900, 0x097F),
    ("bn", 0x0980, 0x09FF), ("ta", 0x0B80, 0x0BFF), ("th", 0x0E00, 0x0E7F),
    ("my", 0x1000, 0x109F),
]
_HAN = (0x4E00, 0x9FFF)
_CYRILLIC = (0x0400, 0x04FF)
_ARABIC = (0x0600, 0x06FF)

# The commonest short words of each language, few enough to be unambiguous.
_WORDS = {
    "en": "the of and to in is for on that with by at from as are was it be this after says new over how why what will has have",
    "es": "el la los las de del y en que por con para una un es se al su más como sobre tras según ha",
    "fr": "le la les des de du et en un une est pour dans sur par au aux avec qui que pas se son après selon",
    "de": "der die das und ist von zu den mit im auf für des nicht ein eine dem sich auch nach bei wird über",
    "it": "il lo la gli le di del della e è un una per con che non sono nel alla dopo come sul",
    "pt": "o a os as de do da dos das e em um uma para com que não no na por mais ao após sobre é",
    "nl": "de het een en van is in op te dat met voor niet zijn aan bij ook naar door na",
    "sv": "och att det som en på är av för med till den har inte om ett efter",
    "da": "og at det som en på er af for med til den har ikke om et efter fra",
    "no": "og at det som en på er av for med til den har ikke om et etter fra",
    "pl": "w i na z do się że nie jest o to po jak przez dla od",
    "tr": "ve bir bu da de için ile olarak daha çok gibi sonra ne",
    "id": "yang dan di ke dari ini untuk dengan pada tidak itu dalam akan adalah oleh",
    "ro": "și de la în cu pe nu din pentru că este o un care mai după",
    "cs": "a v se na je že s z do to o k pro po jako",
    "hu": "a az és hogy nem is egy de meg van ki már",
    "fi": "ja on ei että se oli kun myös mutta tai",
    "ca": "el la els les de i en que per amb una és al del",
    "vi": "và của là có trong được cho với không những người này đã",
    "tl": "ang ng sa na mga at si ay para hindi",
    "sw": "na ya wa kwa ni za katika la",
}
_WORD_SETS = {k: set(v.split()) for k, v in _WORDS.items()}
_TOKEN = re.compile(r"[^\W\d_]+", re.UNICODE)

# Letters that settle a close call between related languages.
_MARKS = [("de", "äöüß"), ("pl", "ąćęłńśźż"), ("tr", "ğışİ"), ("ro", "ăâîșțşţ"),
          ("cs", "ěřůčšž"), ("hu", "őű"), ("pt", "ãõç"), ("es", "ñ¿¡"), ("fr", "œçèêëû"),
          ("sv", "å"), ("da", "æø"), ("vi", "ơưđạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữự")]


def _script_lang(text):
    counts, letters = {}, 0
    for ch in text:
        o = ord(ch)
        if not ch.isalpha():
            continue
        letters += 1
        for lang_, lo, hi in _SCRIPTS:
            if lo <= o <= hi:
                counts[lang_] = counts.get(lang_, 0) + 1
                break
        else:
            if _HAN[0] <= o <= _HAN[1]:
                counts["han"] = counts.get("han", 0) + 1
            elif _CYRILLIC[0] <= o <= _CYRILLIC[1]:
                counts["cyr"] = counts.get("cyr", 0) + 1
            elif _ARABIC[0] <= o <= _ARABIC[1]:
                counts["arab"] = counts.get("arab", 0) + 1
    if not letters:
        return None
    if counts.get("ja"):
        return "ja"                 # kana: Japanese, even mixed with kanji
    best = max(counts, key=counts.get) if counts else None
    if not best or counts[best] < letters * 0.4:
        return None
    if best == "han":
        return "zh"
    if best == "cyr":
        if re.search(r"[іїєґ]", text, re.I):
            return "uk"
        if re.search(r"[ђћџљњј]", text, re.I):
            return "sr"
        if re.search(r"[ъ]", text) and not re.search(r"[ыэё]", text):
            return "bg"
        return "ru"
    if best == "arab":
        if re.search(r"[ٹڈڑںےہ]", text):
            return "ur"
        if re.search(r"[پچژگکی]", text):
            return "fa"
        return "ar"
    return best


def detect(text):
    """Language code for a headline (plus summary), or "" when unclear."""
    text = unicodedata.normalize("NFC", text or "")
    if not text.strip():
        return ""
    s = _script_lang(text)
    if s:
        return s
    words = [w.lower() for w in _TOKEN.findall(text)]
    if len(words) < 3:
        return ""
    scores = {k: sum(1 for w in words if w in ws) for k, ws in _WORD_SETS.items()}
    low = text.lower()
    for k, letters in _MARKS:
        if any(c in low for c in letters):
            scores[k] = scores.get(k, 0) + 1.5
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    (top, a), (_, b) = ranked[0], ranked[1]
    # Clear evidence only: enough common words, and well ahead of the next.
    if a >= 2 and a >= b * 1.5 and a / len(words) >= 0.12:
        return top
    return ""


def for_item(source, title, summary="", feed_lang=""):
    """The language to store for a new item."""
    if source in SOURCE_LANG:
        return SOURCE_LANG[source]
    return detect(f"{title}. {summary}") or normalize(feed_lang) or UNKNOWN


# ------------------------------------------------------------- old rows

def fill_missing(conn, limit=2000):
    """Give a language to items stored before languages were recorded, a
    batch at a time. Returns how many were done (0 when finished)."""
    rows = conn.execute(
        "SELECT i.id, i.source, i.title, i.summary, f.lang AS feed_lang FROM items i"
        " LEFT JOIN feeds f ON f.id = i.feed_id WHERE i.lang = '' LIMIT ?", (limit,)).fetchall()
    by_lang = {}
    for r in rows:
        code = for_item(r["source"], r["title"], r["summary"], r["feed_lang"] or "")
        by_lang.setdefault(code, []).append(r["id"])
    for code, ids in by_lang.items():       # one UPDATE per language, in chunks
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            conn.execute(f"UPDATE items SET lang = ? WHERE id IN ({','.join('?' * len(chunk))})",  # values are ? parameters  # nosec B608
                         (code, *chunk))
    conn.commit()
    return len(rows)


def available(conn):
    """[(code, count)] of languages with items, most common first."""
    rows = conn.execute("SELECT lang, COUNT(*) AS n FROM items WHERE lang <> '' GROUP BY lang"
                        " ORDER BY n DESC").fetchall()
    return [(r["lang"], r["n"]) for r in rows]
