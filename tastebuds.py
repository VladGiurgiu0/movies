#!/usr/bin/env python3
"""
tastebuds.py - a small local browser app to rate movies into movies.md
========================================================================

WHAT IT DOES
    Opens a clean page in your browser that shows one movie at a time
    (poster + title + short synopsis + a TMDb link) with these actions:

        Liked              seen and liked        -> movies.md  (code 3)
        Indifferent        seen, not memorable   -> movies.md  (code 2)
        Disliked           seen and disliked     -> movies.md  (code 1)
        Not seen           haven't seen it       -> movies.md  (code 0)
        Add to Watchlist   want to watch later   -> watchlist.md

    Anything already in movies.md OR watchlist.md is never shown again.

CHANNELS
    Candidates come from "channels" - pools defined by genres + keywords + a
    style (Popular / Acclaimed / Hidden gems). Edit them live from the
    "Channels" button in the top bar, or by hand in channels.json (created next
    to this script on first run). Disabled channels are skipped.

ONE-TIME SETUP  (about 2 minutes, free)
    1. Make a free account at https://www.themoviedb.org/signup
    2. Go to https://www.themoviedb.org/settings/api and request an
       "API Key (Developer)". Approval is instant.
    3. Put the "API Key (v3 auth)" in EITHER:
         a) a file called  tmdb_key.txt  in your data folder (~/Tastebuds), OR
         b) an env var:  export TMDB_API_KEY=your_key_here

HOW TO RUN
    python3 tastebuds.py
    (a browser tab opens automatically; press Ctrl+C in the terminal to stop)

KEYBOARD SHORTCUTS
    3 / L = liked    2 / I = indifferent    1 / D = disliked    0 / N / Space = not seen
    W = add to watchlist     U = undo the last action     C = open Channels

No third-party packages required. Python 3.8+.
"""

import os
import re
import sys
import json
import random
import hashlib
import secrets
import tempfile
import subprocess
import threading
import time
import webbrowser
import urllib.parse
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def _ensure_ca_certs():
    """A packaged app (PyInstaller) carries its own Python, whose OpenSSL may
    look for root certificates in a folder that doesn't exist on this
    computer — then every HTTPS call to TMDb fails. If the default store comes
    up empty, point OpenSSL at certifi's bundle, which ships inside the app.
    Source installs are left alone. Returns True if it switched."""
    if not getattr(sys, "frozen", False):
        return False
    try:
        import ssl
        if ssl.create_default_context().cert_store_stats().get("x509_ca", 0):
            return False
        import certifi
        os.environ["SSL_CERT_FILE"] = certifi.where()
        return True
    except Exception:
        return False


_ensure_ca_certs()   # before the first HTTPS request (recommender included)

# --------------------------------------------------------------------------
# Config / paths
# --------------------------------------------------------------------------
VERSION = "1.1.0"   # bump together with the release tag (v1.0.0 -> builds the downloads)
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))   # where the CODE lives
# Where the DATA lives — one rule everywhere (terminal, app, recommender):
#   1. an explicit TASTEBUDS_HOME always wins;
#   2. else a library already sitting next to the code keeps working (legacy);
#   3. else — fresh setups — a tidy ~/Tastebuds, so the clone stays clean code.
# Either way your files are plain and visible; you own them.
_home_env = os.environ.get("TASTEBUDS_HOME")
if _home_env:
    DATA_DIR = os.path.abspath(os.path.expanduser(_home_env))
elif os.path.exists(os.path.join(SCRIPT_DIR, "movies.md")):
    DATA_DIR = SCRIPT_DIR
else:
    DATA_DIR = os.path.expanduser("~/Tastebuds")
MD_PATH = os.path.join(DATA_DIR, "movies.md")
WATCHLIST_PATH = os.path.join(DATA_DIR, "watchlist.md")
NOT_INTERESTED_PATH = os.path.join(DATA_DIR, "not-interested.md")
NOT_INTERESTED_LEGACY_PATH = os.path.join(DATA_DIR, "dismissed.md")  # migrated on first run
CHANNELS_PATH = os.path.join(DATA_DIR, "channels.json")
ML_DIR = os.path.join(SCRIPT_DIR, "ml-recommender")            # code
ML_DATA_DIR = os.path.join(DATA_DIR, "ml-recommender")         # its caches + model
RECOMMEND_PY = os.path.join(ML_DIR, "recommend.py")
DIRECTOR_CACHE_PATH = os.path.join(DATA_DIR, "director_cache.json")
POSTER_CACHE_PATH = os.path.join(DATA_DIR, "poster_cache.json")   # cached poster paths (watchlist view)
FRIENDS_PATH = os.path.join(DATA_DIR, "friends.json")   # multi-friend list [{name, likes}]
FRIEND_PATH = os.path.join(DATA_DIR, "friend.json")     # legacy single-friend file (migrated on read)
PROVIDERS_PATH = os.path.join(DATA_DIR, "providers.json")  # {region, providers:[ids]} streaming filter
PROVIDERS_CACHE_PATH = os.path.join(ML_DATA_DIR, "providers_cache.json")  # where each film streams (kept a week)
FESTIVAL_CACHE_PATH = os.path.join(DATA_DIR, "festival_cache.json")       # films per festival (kept a month)
KEY_PATH = os.path.join(DATA_DIR, "tmdb_key.txt")          # where a pasted TMDb key is stored
WEIGHTS_PATH = os.path.join(DATA_DIR, "model_weights.json")  # per-reaction training weights
TABLE_END_MARKER = "<!-- TABLE-END -->"

MD_ID_COL = 5          # TMDb ID column index in movies.md rows
WATCH_ID_COL = 3       # TMDb ID column index in watchlist.md rows
NOT_INTERESTED_ID_COL = 3   # TMDb ID column index in not-interested.md rows

# rating code -> status label written to movies.md
STATUS = {"3": "Liked", "2": "Indifferent", "1": "Disliked", "0": "Not seen"}

# Templates to (re)create data files if they are missing. movies.md and
# watchlist.md are git-ignored (personal data), so they regenerate per user.
MOVIES_TEMPLATE = """# My Movie Ratings

A personal movie taste log. The companion script `tastebuds.py` appends rows here.

## Rating code

| Code | Meaning                  | Used for                                  |
|------|--------------------------|-------------------------------------------|
| 3    | Seen & **liked**         | Strong positive signal                    |
| 2    | Seen & **indifferent**   | Forgettable - weak / neutral signal       |
| 1    | Seen & **disliked**      | Negative signal                           |
| 0    | **Not seen** (shortlist) | Pre-vetted candidate to maybe watch later |

<!-- TABLE-START: do not delete this marker. The script appends rows below the header. -->

| Rating | Status | Title | Year | Genres | TMDb ID | Link | Rated on |
|--------|--------|-------|------|--------|---------|------|----------|

<!-- TABLE-END -->
"""

WATCHLIST_TEMPLATE = """# My Watchlist

Films saved from the rater to watch later. The rater skips anything already listed.

<!-- TABLE-START: do not delete this marker. The script appends rows below the header. -->

| Title | Year | Genres | TMDb ID | Link | Added on |
|-------|------|--------|---------|------|----------|

<!-- TABLE-END -->
"""

NOT_INTERESTED_TEMPLATE = """# Not interested

Films marked "Not interested" from the Recommendations panel. They won't be
recommended or shown for rating again.

<!-- TABLE-START: do not delete this marker. The script appends rows below the header. -->

| Title | Year | Genres | TMDb ID | Link | Marked on |
|-------|------|--------|---------|------|-----------|

<!-- TABLE-END -->
"""

WATCH_REGION = "AT"    # default region for the streaming filter (editable in the UI)
LANGUAGE = "en-US"
IMG_BASE = "https://image.tmdb.org/t/p/w500"
IMG_BASE_W92 = "https://image.tmdb.org/t/p/w92"   # small provider logos
TMDB_API = "https://api.themoviedb.org/3"
MAX_PAGE = 18          # random page within a channel, for variety

# Style presets: a friendly label -> sort + quality thresholds.
STYLES = {
    "popular":   {"sort": "popularity.desc",   "vote_count_gte": 60,  "vote_avg_gte": 6.0},
    "acclaimed": {"sort": "vote_average.desc",  "vote_count_gte": 100, "vote_avg_gte": 7.0},
    "gems":      {"sort": "vote_average.desc",  "vote_count_gte": 30,  "vote_avg_gte": 6.5},
}

# A fresh install starts with NO channels — the first-run onboarding (or the
# Channels panel) creates the user's own first channel, so nobody inherits a
# stranger's taste.


# --------------------------------------------------------------------------
# API key
# --------------------------------------------------------------------------
def load_api_key():
    key = os.environ.get("TMDB_API_KEY", "").strip()
    if key:
        return key
    if os.path.exists(KEY_PATH):
        with open(KEY_PATH, "r", encoding="utf-8") as f:
            return f.read().strip()
    return ""


API_KEY = load_api_key()
TOKEN = secrets.token_hex(16)   # minted per run; the page embeds it and /api/* requires it


def _test_key(key):
    """Hit a cheap authenticated TMDb endpoint; raises on a bad key / no network."""
    url = TMDB_API + "/configuration?" + urllib.parse.urlencode({"api_key": key})
    req = urllib.request.Request(url, headers={"User-Agent": "tastebuds/1.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        resp.read()


def save_api_key(key):
    """Validate a pasted TMDb key against the API, then persist it to tmdb_key.txt
    and activate it for this running process. Returns (ok, message)."""
    global API_KEY, _genre_map
    key = (key or "").strip()
    if not (10 <= len(key) <= 200):
        return False, "That doesn't look like a TMDb key."
    try:
        _test_key(key)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return False, "TMDb didn't accept that key — double-check you copied the v3 key."
        return False, "Couldn't reach TMDb just now. Check your connection and try again."
    except Exception:
        return False, "Couldn't reach TMDb just now. Check your connection and try again."
    try:
        _atomic_write(KEY_PATH, key + "\n")
    except Exception:
        return False, "Couldn't save the key file."
    API_KEY = key
    _genre_map = None   # re-fetch the genre list with the new key
    return True, "ok"


# --------------------------------------------------------------------------
# Channels: load / save / sanitize
# --------------------------------------------------------------------------
_io_lock = threading.Lock()


def _num(v, default):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _numf(v, default):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


FESTIVAL_LEVELS = ("shown", "nominated", "won")   # each one includes the next


def sanitize_channel(c):
    # A channel is one of four kinds:
    #   "discover" - genres + keywords + style (the original; also covers Genre-only
    #                and Keyword-only channels). Legacy channels (no "kind") map here.
    #   "person"   - films a person was cast OR crew on (TMDb with_people).
    #   "movie"    - TMDb "more like this" neighbours of a seed film.
    #   "festival" - films shown, nominated, or awarded at a festival (Wikidata).
    kind = c.get("kind") if c.get("kind") in ("discover", "person", "movie", "festival") else "discover"
    style = c.get("style") if c.get("style") in STYLES else None
    preset = STYLES.get(style, {})
    out = {
        "kind": kind,
        "name": (str(c.get("name", "")).strip() or "Untitled")[:80],
        "enabled": bool(c.get("enabled", True)),
        "style": style or "custom",
        "vote_count_gte": _num(c.get("vote_count_gte", preset.get("vote_count_gte")), 40),
        "vote_avg_gte": _numf(c.get("vote_avg_gte", preset.get("vote_avg_gte")), 6.0),
        "sort": str(c.get("sort", preset.get("sort", "popularity.desc"))),
    }
    if kind == "person":
        out["person_id"] = _num(c.get("person_id"), 0)
        out["person_name"] = str(c.get("person_name", "")).strip()[:80]
    elif kind == "movie":
        out["movie_id"] = _num(c.get("movie_id"), 0)
        out["movie_title"] = str(c.get("movie_title", "")).strip()[:120]
    elif kind == "festival":
        fid = str(c.get("festival_id") or "")
        out["festival_id"] = fid if re.match(r"Q\d+$", fid) else ""
        out["festival_name"] = str(c.get("festival_name", "")).strip()[:120]
        out["level"] = c.get("level") if c.get("level") in FESTIVAL_LEVELS else "shown"
    else:
        genres = c.get("genres", [])
        keywords = c.get("keywords", [])
        out["genres"] = [int(g) for g in genres if str(g).strip().isdigit()][:5] if isinstance(genres, list) else []
        out["keywords"] = [str(k).strip() for k in keywords if str(k).strip()][:6] if isinstance(keywords, list) else []
        # how multiple keywords combine: "any" = OR (wider), "all" = AND (narrow).
        # Default "all" preserves the behaviour of channels saved before this field existed.
        out["match"] = "any" if c.get("match") == "any" else "all"
    return out


def save_channels(channels):
    _atomic_write(CHANNELS_PATH, json.dumps(channels, indent=2, ensure_ascii=False))


def load_channels():
    if os.path.exists(CHANNELS_PATH):
        try:
            with open(CHANNELS_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                return [sanitize_channel(c) for c in data if isinstance(c, dict)]
        except Exception:
            pass
    return []   # fresh install: no channels until onboarding / the UI creates one


# --------------------------------------------------------------------------
# TMDb client (stdlib only)
# --------------------------------------------------------------------------
def tmdb_get(path, params):
    params = dict(params)
    params["api_key"] = API_KEY
    url = f"{TMDB_API}/{path}?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "tastebuds/1.0"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == 2:      # 429 = "slow down": wait, then retry
                raise
            time.sleep(1.0 + attempt)


_genre_map = None
def genre_map():
    global _genre_map
    if _genre_map is None:
        try:
            data = tmdb_get("genre/movie/list", {"language": LANGUAGE})
            _genre_map = {g["id"]: g["name"] for g in data.get("genres", [])}
        except Exception:
            _genre_map = {}
    return _genre_map


_keyword_cache = {}
def resolve_keyword(name):
    name = name.strip().lower()
    if name in _keyword_cache:
        return _keyword_cache[name]
    try:
        data = tmdb_get("search/keyword", {"query": name})
        results = data.get("results", [])
        kid = results[0]["id"] if results else None
    except Exception:
        kid = None
    _keyword_cache[name] = kid
    return kid


def _movie_from_tmdb(m):
    if not m.get("poster_path"):
        return None
    gm = genre_map()
    year = (m.get("release_date") or "")[:4]
    ids = m["genre_ids"] if "genre_ids" in m else [g.get("id") for g in m.get("genres") or []]
    genres = ", ".join(gm.get(gid, "") for gid in ids if gm.get(gid))
    return {
        "id": m["id"],
        "title": m.get("title") or m.get("original_title") or "Untitled",
        "year": year,
        "genres": genres or "-",
        "overview": m.get("overview") or "",
        "poster": IMG_BASE + m["poster_path"],
        "link": f"https://www.themoviedb.org/movie/{m['id']}",
        "rating": round(m.get("vote_average", 0), 1),
    }


def fetch_channel(channel):
    """Return a shuffled list of candidate movie dicts from one channel.
    Branches on channel kind: 'movie' uses TMDb's per-film recommendations;
    'person' and 'discover' both use discover/movie with different filters."""
    if channel.get("kind") == "movie":
        return _fetch_movie_seed(channel)
    if channel.get("kind") == "festival":
        return _fetch_festival(channel)

    params = {
        "language": LANGUAGE,
        "include_adult": "false",
        "sort_by": channel.get("sort", "popularity.desc"),
        "vote_count.gte": channel.get("vote_count_gte", 40),
        "vote_average.gte": channel.get("vote_avg_gte", 6.0),
        "page": random.randint(1, MAX_PAGE),
    }
    if channel.get("kind") == "person":
        if not channel.get("person_id"):
            return []
        params["with_people"] = str(channel["person_id"])   # cast OR crew
    else:
        if channel.get("genres"):
            params["with_genres"] = ",".join(str(g) for g in channel["genres"])
        kw_ids = [resolve_keyword(n) for n in channel.get("keywords", [])]
        kw_ids = [k for k in kw_ids if k]
        if kw_ids:
            joiner = "|" if channel.get("match") == "any" else ","   # any = OR, all = AND
            params["with_keywords"] = joiner.join(str(k) for k in kw_ids)

    # Streaming filter: only films available on the user's selected platforms
    # (their subscriptions, in their country). Applies to every discover pull, so
    # both the rater and the recommender (which reuses this) respect it.
    prefs = load_providers()
    if prefs["region"] and prefs["providers"]:
        params["watch_region"] = prefs["region"]
        params["with_watch_providers"] = "|".join(str(p) for p in prefs["providers"])
        params["with_watch_monetization_types"] = "flatrate"

    data = tmdb_get("discover/movie", params)
    results = data.get("results", [])
    if not results and params["page"] != 1:
        params["page"] = 1
        data = tmdb_get("discover/movie", params)
        results = data.get("results", [])

    out = []
    for m in results:
        mv = _movie_from_tmdb(m)
        if mv:
            mv["channel"] = channel["name"]
            out.append(mv)
    random.shuffle(out)
    return out


def _fetch_movie_seed(channel):
    """Candidates = TMDb's neighbours of a seed film (its 'recommendations', then
    'similar' as a fallback). That endpoint takes no discover filters, so the
    streaming filter is applied afterwards, film by film; the model ranks what
    comes back."""
    mid = channel.get("movie_id")
    if not mid:
        return []
    out = []
    for endpoint in ("recommendations", "similar"):
        results = []
        for page in (random.randint(1, 3), 1):
            try:
                data = tmdb_get(f"movie/{mid}/{endpoint}", {"language": LANGUAGE, "page": page})
            except Exception:
                continue
            results = data.get("results", [])
            if results:
                break
        for m in results:
            mv = _movie_from_tmdb(m)
            if mv:
                mv["channel"] = channel["name"]
                out.append(mv)
        if out:
            break
    keep = available_ids([m["id"] for m in out])
    out = [m for m in out if m["id"] in keep]
    random.shuffle(out)
    return out


# --------------------------------------------------------------------------
# Festivals and awards
#
# TMDb shows awards on its website but doesn't offer them to apps yet, so these
# channels ask Wikidata, the free database behind Wikipedia: no key, no account.
# Wikidata knows which films were shown, nominated, or awarded at a festival,
# and stores each film's TMDb id; everything else about the film then comes from
# TMDb as usual. The list of films is kept for a month (festival_cache.json).
# --------------------------------------------------------------------------
WIKIDATA_API = "https://www.wikidata.org/w/api.php"
WIKIDATA_QUERY = "https://query.wikidata.org/sparql"
FESTIVAL_TTL = 30 * 86400
FESTIVAL_RETRY = 600         # after a failed lookup, don't make every card wait for the next one
FESTIVAL_PATIENCE = 20       # seconds a card waits for a first lookup before saying "still looking"
_festival_lock = threading.Lock()
_festival_failed = {}        # festival id -> when Wikidata last didn't answer
_festival_empty = {}         # festival id -> when Wikidata last knew no films for it
_festival_jobs = {}          # festival id -> {"done": Event, "found": n, "waited": bool}


class FestivalPending(Exception):
    """The films of this festival are still being looked up."""


LOG = lambda msg: None       # app/launch.py points this at app.log


def _wikidata_get(url, params, timeout=20):
    # Wikimedia asks every program to say what it is and where it lives
    req = urllib.request.Request(url + "?" + urllib.parse.urlencode(params), headers={
        "User-Agent": "Tastebuds/%s (https://github.com/%s)" % (VERSION, REPO),
        "Accept": "application/sparql-results+json, application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _wikidata_search(text, limit):
    return _wikidata_get(WIKIDATA_API, {
        "action": "wbsearchentities", "search": text, "language": "en", "uselang": "en",
        "type": "item", "limit": limit, "format": "json"}).get("search") or []


def search_festivals(q):
    """Festivals and awards by name: [{id, name, about}]. Raises if Wikidata
    can't be reached, so the panel can say so."""
    q = (q or "").strip()
    if not q:
        return []
    out, seen = [], set()
    for text in (q, q + " film festival"):
        for r in _wikidata_search(text, 20):
            name, about = r.get("label") or "", r.get("description") or ""
            if r.get("id") in seen or not re.search(
                    r"festival|award|prize|berlinale|mostra", (name + " " + about).lower()):
                continue
            seen.add(r["id"])
            out.append({"id": r["id"], "name": name, "about": about})
        if out:
            break
    return out[:8]


def _festival_award_ids(name):
    """Prizes named after the festival ("Sundance Special Jury Prize", "Academy
    Award for Best Picture"): not all of them are linked to it on Wikidata."""
    stem = name[:-1] if name.lower().endswith("awards") else re.split(
        r"\s+(?:international\s+)?film festival", re.sub(r"^\d{4}\s+", "", name), flags=re.I)[0]
    if len(stem) < 4:
        return []
    return [r["id"] for r in _wikidata_search(stem, 50)
            if re.search(r"award|prize", ((r.get("label") or "") + " " + (r.get("description") or "")).lower())
            and re.match(r"Q\d+$", str(r.get("id")))]


# How Wikidata says that a film was shown, nominated, or awarded. ?e is the
# festival or something that belongs to it (an edition, a prize, its organizer).
# Premieres are recorded as a publication date with the edition as its place, or
# as an event; prizes carry "conferred by", a location, or their ceremony.
_GIVEN = "pq:P1027|pq:P276|pq:P805"
FESTIVAL_ROUTES = (
    ("shown", "?film wdt:P5072 ?e ."),
    ("shown", "?s pq:P291 ?e . ?film p:P577 ?s ."),
    ("shown", "?film wdt:P793 ?e ."),
    ("shown", "?s pq:P5072 ?e . ?film p:P793 ?s ."),
    ("won", "?film wdt:P166 ?e ."),
    ("won", "?s %s ?e . ?film p:P166 ?s ." % _GIVEN),
    ("nominated", "?film wdt:P1411 ?e ."),
    ("nominated", "?s %s ?e . ?film p:P1411 ?s ." % _GIVEN),
)


def festival_members_query(festival_id):
    """Everything that belongs to a festival: editions, prizes, organizer."""
    return """SELECT DISTINCT ?e WHERE {
  { ?e wdt:P179 wd:%(f)s } UNION { ?e wdt:P31 wd:%(f)s } UNION { ?e wdt:P361 wd:%(f)s }
  UNION { ?e wdt:P1027 wd:%(f)s } UNION { wd:%(f)s wdt:P664 ?e } }""" % {"f": festival_id}


def festival_route_query(route, members):
    """One way a film can belong to the festival, as one small question. The
    inner SELECT finds the films first; only then are their TMDb ids looked up.
    (All ways in one big question took Wikidata over a minute.)"""
    return """SELECT DISTINCT ?tmdb WHERE {
  { SELECT DISTINCT ?film WHERE { VALUES ?e { %s } %s } }
  ?film wdt:P4947 ?tmdb . }""" % (" ".join("wd:" + m for m in members), route)


def _wikidata_ask(query, var, timeout):
    rows = _wikidata_get(WIKIDATA_QUERY, {"query": query, "format": "json"}, timeout=timeout)
    return [r[var]["value"] for r in rows["results"]["bindings"] if var in r]


def _look_up_festival(festival_id, name, found=lambda n: None):
    """Ask Wikidata for a festival's films. Returns ({level: set of TMDb ids},
    complete?). Raises if nothing could be learned."""
    try:
        members = _festival_award_ids(name)
    except Exception:
        members = []                              # a bonus; the rest works without it
    try:
        members += [u.rsplit("/", 1)[-1] for u in
                    _wikidata_ask(festival_members_query(festival_id), "e", 45)]
        complete = True
    except Exception:
        complete = False
    members = [m for m in dict.fromkeys([festival_id] + members) if re.match(r"Q\d+$", m)]
    by = {k: set() for k in FESTIVAL_LEVELS}
    parts = [members[i:i + 80] for i in range(0, len(members), 80)]

    def ask(job):
        how, route, part = job
        for attempt in range(2):
            try:
                return how, _wikidata_ask(festival_route_query(route, part), "tmdb", 45)
            except Exception:
                time.sleep(1.5)
        return how, None
    # three at a time: Wikidata asks programs not to send many at once
    with ThreadPoolExecutor(max_workers=3) as ex:
        for how, ids in ex.map(ask, [(h, r, p) for h, r in FESTIVAL_ROUTES for p in parts]):
            if ids is None:
                complete = False
                continue
            by[how].update(int(t) for t in ids if t.isdigit())
            found(len(set().union(*by.values())))
    if not complete and not any(by.values()):
        raise OSError("Wikidata didn't answer")
    return by, complete


def _festival_cache():
    try:
        with open(FESTIVAL_CACHE_PATH, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _cached_festival(festival_id):
    """(films, still fresh?) from the cache, or (None, False)."""
    ent = _festival_cache().get(festival_id)
    if not (isinstance(ent, dict) and all(isinstance(ent.get(k), list) for k in FESTIVAL_LEVELS)):
        return None, False
    return ({k: ent[k] for k in FESTIVAL_LEVELS},
            time.time() - ent.get("ts", 0) < ent.get("ttl", FESTIVAL_TTL))


def _festival_job(festival_id, name):
    """Start looking a festival up in the background (once), so that nothing has
    to hold a connection open for it. Returns the running job."""
    with _festival_lock:
        job = _festival_jobs.get(festival_id)
        if job:
            return job
        job = _festival_jobs[festival_id] = {"done": threading.Event(), "found": 0, "waited": False}

    def work():
        t0 = time.time()
        try:
            by, complete = _look_up_festival(festival_id, name, lambda n: job.update(found=n))
            by["nominated"] |= by["won"]
            by["shown"] |= by["nominated"]
            ent = {k: sorted(by[k]) for k in FESTIVAL_LEVELS}
            with _festival_lock:
                cache = _festival_cache()
                old = len((cache.get(festival_id) or {}).get("shown") or [])
                # half an answer is worth keeping for a day, but never over a fuller one
                if ent["shown"] and (complete or len(ent["shown"]) >= old):
                    cache[festival_id] = dict(ent, ts=time.time(), name=name,
                                              ttl=FESTIVAL_TTL if complete else 86400)
                    _atomic_write(FESTIVAL_CACHE_PATH, json.dumps(cache))
            if not ent["shown"]:
                _festival_empty[festival_id] = time.time()
            _festival_failed.pop(festival_id, None)
            LOG("festival %s: %d shown, %d nominated, %d awarded%s (%.0f s)" % (
                name or festival_id, len(ent["shown"]), len(ent["nominated"]), len(ent["won"]),
                "" if complete else ", incomplete", time.time() - t0))
        except Exception as e:
            _festival_failed[festival_id] = time.time()
            LOG("festival %s: no answer from Wikidata after %.0f s (%s)" % (
                name or festival_id, time.time() - t0, str(e)[:120]))
        finally:
            with _festival_lock:
                _festival_jobs.pop(festival_id, None)
            job["done"].set()

    threading.Thread(target=work, daemon=True).start()
    return job


def festival_status(festival_id, name="", retry=False):
    """For the Channels panel, answered at once: {"state": "ready", "counts"} |
    {"state": "looking", "found": so far} | {"state": "error"}."""
    if not re.match(r"Q\d+$", str(festival_id or "")):
        return {"state": "ready", "counts": {k: 0 for k in FESTIVAL_LEVELS}}
    films, fresh = _cached_festival(festival_id)
    if films:
        if not fresh:
            _festival_job(festival_id, name)      # refresh quietly; the old list does for now
        return {"state": "ready", "counts": {k: len(v) for k, v in films.items()}}
    if retry:
        _festival_failed.pop(festival_id, None)
        _festival_empty.pop(festival_id, None)
    if time.time() - _festival_empty.get(festival_id, 0) < FESTIVAL_RETRY:
        return {"state": "ready", "counts": {k: 0 for k in FESTIVAL_LEVELS}}
    job = _festival_jobs.get(festival_id)
    if not job and time.time() - _festival_failed.get(festival_id, 0) < FESTIVAL_RETRY:
        return {"state": "error"}
    if not job:
        job = _festival_job(festival_id, name)
    return {"state": "looking", "found": job["found"]}


def festival_films(festival_id, name="", patience=None):
    """{"shown": [ids], "nominated": [ids], "won": [ids]}: TMDb ids, where a
    winner also counts as nominated and shown. An old list is used while a new
    one is looked up. Without any list yet: waits a little, then raises
    FestivalPending (the lookup goes on), or OSError if Wikidata doesn't answer."""
    if not re.match(r"Q\d+$", str(festival_id or "")):
        return {k: [] for k in FESTIVAL_LEVELS}
    films, fresh = _cached_festival(festival_id)
    recently_failed = time.time() - _festival_failed.get(festival_id, 0) < FESTIVAL_RETRY
    if films:
        if not fresh and not recently_failed:
            _festival_job(festival_id, name)
        return films
    if recently_failed:
        raise OSError("Wikidata didn't answer a moment ago")
    if time.time() - _festival_empty.get(festival_id, 0) < FESTIVAL_RETRY:
        return {k: [] for k in FESTIVAL_LEVELS}
    job = _festival_job(festival_id, name)
    if job["waited"] or not job["done"].wait(FESTIVAL_PATIENCE if patience is None else patience):
        job["waited"] = True                      # one long wait per lookup is enough
        raise FestivalPending(name)
    films, _ = _cached_festival(festival_id)
    if films:
        return films
    if festival_id in _festival_failed:
        raise OSError("Wikidata didn't answer")
    return {k: [] for k in FESTIVAL_LEVELS}


def _fetch_festival(channel):
    """Candidates = a random handful of the festival's films you haven't logged."""
    films = festival_films(channel.get("festival_id"), channel.get("festival_name", ""))
    pool = films[channel.get("level", "shown")]
    with _io_lock:
        logged = rated_ids() | watchlist_ids() | not_interested_ids()
        seen = seen_rated_ids() | watchlist_ids() | not_interested_ids()
    fresh = [i for i in pool if i not in logged] or [i for i in pool if i not in seen]
    prefs = load_providers()
    filtered = bool(prefs["region"] and prefs["providers"])
    ids = random.sample(fresh, min(len(fresh), 80 if filtered else 20))
    keep = available_ids(ids)
    ids = [i for i in ids if i in keep][:20]

    def look_up(i):
        try:
            return _movie_from_tmdb(tmdb_get("movie/%d" % i, {"language": LANGUAGE}))
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise
            return None                           # e.g. removed from TMDb
        except Exception:
            return None
    genre_map()                                   # once, before the parallel lookups need it
    with ThreadPoolExecutor(max_workers=6) as ex:
        out = [m for m in ex.map(look_up, ids) if m]
    for m in out:
        m["channel"] = channel["name"]
    return out


# --------------------------------------------------------------------------
# Markdown table read / write
# --------------------------------------------------------------------------
def _replace_retry(src, dst, attempts=8):
    """os.replace() with a short retry: on Windows the target can be locked for
    a moment by another program (an editor, a sync client, antivirus)."""
    import time as _time
    for i in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == attempts - 1:
                raise
            _time.sleep(0.05 * (i + 1))


def _atomic_write(path, text):
    """Write atomically: temp file in the same dir, then os.replace()."""
    d = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp_", suffix=".swap")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        _replace_retry(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except Exception:
            pass
        raise


def ensure_file(path, template):
    if not os.path.exists(path):
        _atomic_write(path, template)


def _read_lines(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.readlines()


def _table_lines(path):
    """Only the data rows between the TABLE-START and TABLE-END markers
    (so legend tables or other content are never parsed as data)."""
    if not os.path.exists(path):
        return []
    out = []
    inside = False
    for line in _read_lines(path):
        if "TABLE-START" in line:
            inside = True
            continue
        if TABLE_END_MARKER in line:
            break
        if inside and line.strip().startswith("|"):
            out.append(line)
    return out


def _ids_in(path, id_col):
    ids = set()
    for line in _table_lines(path):
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) > id_col and cells[id_col].isdigit():
            ids.add(int(cells[id_col]))
    return ids


def rated_ids():
    return _ids_in(MD_PATH, MD_ID_COL)


def seen_rated_ids():
    """Only films actually watched (rating 1/2/3) — leaves the 0-shortlist out,
    so it can re-enter the rater when the Channels toggle asks for it."""
    ids = set()
    for line in _table_lines(MD_PATH):
        c = [x.strip() for x in line.strip().strip("|").split("|")]
        if len(c) > MD_ID_COL and c[MD_ID_COL].isdigit() and c[0] in ("1", "2", "3"):
            ids.add(int(c[MD_ID_COL]))
    return ids


def record_rating(movie, rating):
    """Rate a film, replacing any earlier movies.md row for it (a re-shown
    shortlist film must move to its new status, not duplicate)."""
    remove_row_by_id(MD_PATH, MD_ID_COL, int(movie["id"]))
    append_rating(movie, rating)


def watchlist_ids():
    return _ids_in(WATCHLIST_PATH, WATCH_ID_COL)


def not_interested_ids():
    return _ids_in(NOT_INTERESTED_PATH, NOT_INTERESTED_ID_COL)


def stats():
    counts = {"3": 0, "2": 0, "1": 0, "0": 0}
    watch, notint = watchlist_ids(), not_interested_ids()
    for line in _table_lines(MD_PATH):
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) > MD_ID_COL and cells[MD_ID_COL].isdigit() and cells[0] in counts:
            if cells[0] == "0" and int(cells[MD_ID_COL]) in (watch | notint):
                continue          # moved on to the watchlist / not-interested list
            counts[cells[0]] += 1
    counts["watch"] = len(watch)
    counts["notint"] = len(notint)
    return counts


def _insert_row(path, row):
    lines = _read_lines(path)
    for i, line in enumerate(lines):
        if TABLE_END_MARKER in line:
            lines.insert(i, row)
            break
    else:
        lines.append(row)
    _atomic_write(path, "".join(lines))


def append_rating(movie, rating):
    ensure_file(MD_PATH, MOVIES_TEMPLATE)
    rating = str(rating)
    status = STATUS.get(rating, "?")
    title = str(movie.get("title", "")).replace("|", "/")
    genres = str(movie.get("genres", "")).replace("|", "/")
    row = (f"| {rating} | {status} | {title} | {movie.get('year','')} | "
           f"{genres} | {movie['id']} | {movie.get('link','')} | {date.today().isoformat()} |\n")
    _insert_row(MD_PATH, row)


def append_watchlist(movie):
    ensure_file(WATCHLIST_PATH, WATCHLIST_TEMPLATE)
    title = str(movie.get("title", "")).replace("|", "/")
    genres = str(movie.get("genres", "")).replace("|", "/")
    row = (f"| {title} | {movie.get('year','')} | {genres} | {movie['id']} | "
           f"{movie.get('link','')} | {date.today().isoformat()} |\n")
    _insert_row(WATCHLIST_PATH, row)


def append_not_interested(movie):
    ensure_file(NOT_INTERESTED_PATH, NOT_INTERESTED_TEMPLATE)
    title = str(movie.get("title", "")).replace("|", "/")
    genres = str(movie.get("genres", "")).replace("|", "/")
    row = (f"| {title} | {movie.get('year','')} | {genres} | {movie['id']} | "
           f"{movie.get('link','')} | {date.today().isoformat()} |\n")
    _insert_row(NOT_INTERESTED_PATH, row)


def remove_row_by_id(path, id_col, movie_id):
    if not os.path.exists(path):
        return
    lines = _read_lines(path)
    kept = [line for line in lines if _row_id(line, id_col) != movie_id]
    if len(kept) != len(lines):
        _atomic_write(path, "".join(kept))


def _row_id(line, id_col):
    """The TMDb id in one table row, or None if the line isn't a film."""
    s = line.strip()
    if not s.startswith("|"):
        return None
    cells = [c.strip() for c in s.strip("|").split("|")]
    return int(cells[id_col]) if len(cells) > id_col and cells[id_col].isdigit() else None


# --------------------------------------------------------------------------
# Exact undo: remember a film's row(s) before a change, put them back after.
# The original line returns word for word (its date included) to its original
# place in the file, so undoing leaves the file exactly as it was.
# --------------------------------------------------------------------------
def _film_files():
    return ((MD_PATH, MD_ID_COL), (WATCHLIST_PATH, WATCH_ID_COL),
            (NOT_INTERESTED_PATH, NOT_INTERESTED_ID_COL))


def _table_end(lines):
    """Index of the TABLE-END marker (or the end of the file without one)."""
    return next((i for i, line in enumerate(lines) if TABLE_END_MARKER in line), len(lines))


_row_order = {}     # path -> every film row seen this session, in file order


def _known_order(path, rows):
    """File order including rows that have moved away since: two neighbours can
    leave and return in any order and still end up side by side as before."""
    order = _row_order.setdefault(path, [])
    known = set(order)
    if all(r in known for r in rows):
        return order
    added, prev = {}, None                  # previous known row -> the new rows after it
    for r in rows:
        if r in known:
            prev = r
        else:
            added.setdefault(prev, []).append(r)
    newest = added.pop(prev, [])            # the app only ever adds at the end
    order[:] = added.pop(None, []) + [x for o in order for x in (o, *added.get(o, ()))] + newest
    return order


def film_snapshot(movie_id):
    """Every row this film has right now: [{path, line, after, gap}]. `after`
    holds the rows that belong below it, which is how its place is found again
    even if others came or went in the meantime; `gap` counts the blank lines
    between it and the end of the table. Call with _io_lock held."""
    snap = []
    for path, col in _film_files():
        lines = _read_lines(path) if os.path.exists(path) else []
        lines = lines[:_table_end(lines)]
        ids = [_row_id(line, col) for line in lines]
        if movie_id not in ids:
            continue
        order = _known_order(path, [ln for ln, rid in zip(lines, ids) if rid is not None])
        for i, rid in enumerate(ids):
            if rid == movie_id:
                snap.append({"path": path, "col": col, "line": lines[i],
                             "after": order[order.index(lines[i]) + 1:],
                             "gap": sum(1 for r in ids[i + 1:] if r is None)})
    return snap


def restore_film(movie_id, snap):
    """Undo: take the film out of every list, then put its old rows back.
    An empty snapshot means it wasn't logged before. Call with _io_lock held."""
    for path, col in _film_files():
        remove_row_by_id(path, col, movie_id)
    for s in snap:
        lines = _read_lines(s["path"])
        end, after = _table_end(lines), set(s["after"])
        pos = next((i for i, line in enumerate(lines[:end]) if line in after), None)
        if pos is None:                               # it was the last film: count from the end
            pos, gap = end, s["gap"]
            while gap > 0 and pos > 0:
                pos -= 1
                gap -= _row_id(lines[pos], s["col"]) is None
        lines.insert(pos, s["line"])
        _atomic_write(s["path"], "".join(lines))


_undo_tickets = {}      # ticket -> (movie id, snapshot), for the lists and the recommender
UNDO_TICKETS_MAX = 500


def undo_ticket(movie_id, snap):
    ticket = secrets.token_hex(8)
    _undo_tickets[ticket] = (movie_id, snap)
    while len(_undo_tickets) > UNDO_TICKETS_MAX:
        _undo_tickets.pop(next(iter(_undo_tickets)))
    return ticket


def redeem_undo(ticket):
    """Reverse the change this ticket was handed out for. Returns the film's id,
    or None if the ticket is unknown (already used, or the app restarted).
    Call with _io_lock held."""
    entry = _undo_tickets.get(str(ticket or ""))
    if entry is None:
        return None
    restore_film(*entry)
    _undo_tickets.pop(str(ticket), None)     # only once it's safely back on disk
    return entry[0]


# --------------------------------------------------------------------------
# Library editing (search + change a film's status)
# --------------------------------------------------------------------------
def _library_entries():
    """All logged films, keyed by id, with their current status."""
    by_id = {}
    for line in _table_lines(MD_PATH):  # | Rating | Status | Title | Year | Genres | TMDb ID | Link | ... |
        c = [x.strip() for x in line.strip().strip("|").split("|")]
        if len(c) > MD_ID_COL and c[MD_ID_COL].isdigit() and c[0] in ("0", "1", "2", "3"):
            by_id[int(c[MD_ID_COL])] = {"id": int(c[MD_ID_COL]), "title": c[2], "year": c[3],
                                        "genres": c[4], "link": c[6] if len(c) > 6 else "", "status": c[0]}
    for path, st in ((WATCHLIST_PATH, "watchlist"), (NOT_INTERESTED_PATH, "not-interested")):
        for line in _table_lines(path):  # | Title | Year | Genres | TMDb ID | Link | ... |
            c = [x.strip() for x in line.strip().strip("|").split("|")]
            if len(c) > 3 and c[3].isdigit():
                by_id[int(c[3])] = {"id": int(c[3]), "title": c[0], "year": c[1],
                                    "genres": c[2], "link": c[4] if len(c) > 4 else "", "status": st}
    return by_id


def find_movies(q):
    """Unified search: your library first (with its status), then TMDb matches you
    haven't logged yet (status None). Dedupes by id, so a film already in your
    library appears once, with its current status."""
    q = (q or "").strip()
    if not q:
        return []
    ql = q.lower()
    lib = _library_entries()
    results = []
    seen = set()
    for e in sorted(lib.values(), key=lambda x: x["title"].lower()):
        if ql in e["title"].lower():
            d = dict(e); d["in_library"] = True
            results.append(d); seen.add(e["id"])
    if API_KEY:
        try:
            data = tmdb_get("search/movie", {"query": q, "include_adult": "false", "language": LANGUAGE})
            gm = genre_map()
            for m in data.get("results", [])[:25]:
                mid = m.get("id")
                if mid is None or mid in seen:
                    continue
                genres = ", ".join(gm.get(g, "") for g in m.get("genre_ids", []) if gm.get(g))
                results.append({
                    "id": mid, "title": m.get("title") or m.get("original_title") or "Untitled",
                    "year": (m.get("release_date") or "")[:4], "genres": genres,
                    "link": f"https://www.themoviedb.org/movie/{mid}",
                    "status": None, "in_library": False,
                })
                seen.add(mid)
        except Exception:
            pass
    return results[:40]


def set_status(movie, status):
    """Move a film to a new status: remove it from every file, then add to the
    target. Returns an undo ticket."""
    mid = int(movie["id"])
    if status not in ("0", "1", "2", "3", "watchlist", "not-interested"):
        raise ValueError("unknown status")       # never delete without a destination
    with _io_lock:
        snap = film_snapshot(mid)
        remove_row_by_id(MD_PATH, MD_ID_COL, mid)
        remove_row_by_id(WATCHLIST_PATH, WATCH_ID_COL, mid)
        remove_row_by_id(NOT_INTERESTED_PATH, NOT_INTERESTED_ID_COL, mid)
        if status in ("0", "1", "2", "3"):
            append_rating(movie, status)
        elif status == "watchlist":
            append_watchlist(movie)
        elif status == "not-interested":
            append_not_interested(movie)
        return undo_ticket(mid, snap)


def remove_from_list(movie_id, name="watchlist"):
    """Take a film off the watchlist, or off the not-interested list (it may
    then be suggested again). Returns an undo ticket."""
    path, col = {"watchlist": (WATCHLIST_PATH, WATCH_ID_COL),
                 "not-interested": (NOT_INTERESTED_PATH, NOT_INTERESTED_ID_COL)}[name]
    with _io_lock:
        snap = film_snapshot(movie_id)
        remove_row_by_id(path, col, movie_id)
        return undo_ticket(movie_id, snap)


# --------------------------------------------------------------------------
# Seed search (for building movie / person / keyword channels)
# --------------------------------------------------------------------------
def search_movies(q):
    """TMDb title search for a seed-film picker: [{id, title, year, rating}]."""
    q = (q or "").strip()
    if not q or not API_KEY:
        return []
    try:
        data = tmdb_get("search/movie", {"query": q, "include_adult": "false", "language": LANGUAGE})
    except Exception:
        return []
    out = []
    for m in data.get("results", [])[:10]:
        if m.get("id") is None:
            continue
        out.append({"id": m["id"],
                    "title": m.get("title") or m.get("original_title") or "Untitled",
                    "year": (m.get("release_date") or "")[:4],
                    "rating": round(m.get("vote_average", 0), 1)})
    return out


def search_people(q):
    """TMDb person search for a person-channel picker: [{id, name, dept}]."""
    q = (q or "").strip()
    if not q or not API_KEY:
        return []
    try:
        data = tmdb_get("search/person", {"query": q, "include_adult": "false", "language": LANGUAGE})
    except Exception:
        return []
    out = []
    for p in data.get("results", [])[:10]:
        if p.get("id") is None:
            continue
        out.append({"id": p["id"], "name": p.get("name", ""),
                    "dept": p.get("known_for_department", "")})
    return out


def search_keywords(q):
    """TMDb keyword search with each tag's film count, so the user can pick a real,
    well-populated tag instead of a blind top hit: [{id, name, count}]."""
    q = (q or "").strip()
    if not q or not API_KEY:
        return []
    try:
        data = tmdb_get("search/keyword", {"query": q})
    except Exception:
        return []
    out = []
    for k in data.get("results", [])[:6]:
        kid = k.get("id")
        if kid is None:
            continue
        count = None
        try:
            c = tmdb_get("discover/movie", {"with_keywords": str(kid), "vote_count.gte": 0})
            count = c.get("total_results")
        except Exception:
            count = None
        out.append({"id": kid, "name": k.get("name", ""), "count": count})
    return out


# --------------------------------------------------------------------------
# Share / friends (export your likes, import friends' — one database per friend)
# --------------------------------------------------------------------------
def liked_export():
    """Your liked films, in a small shareable shape."""
    return [{"id": e["id"], "title": e["title"], "year": e["year"], "genres": e["genres"], "link": e["link"]}
            for e in _library_entries().values() if e["status"] == "3"]


SHARE_VERSION = 2   # share-file payload format


def _portable_model():
    """Your trained model in a friend-portable shape (vocab + weights + scaling +
    schema version), or None when no model has been trained yet."""
    path = os.path.join(ML_DATA_DIR, "model.json")
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            m = json.load(f)
        vocab = m.get("vocab")
        # when a factorization machine is active locally, its linear twin travels
        # instead — friends' importers validate (and score) the linear shape
        src = m.get("linear") if (m.get("kind") == "fm" and isinstance(m.get("linear"), dict)) else m
        theta, mu, sd = src.get("theta"), src.get("mu"), src.get("sd")
        if not (isinstance(vocab, list) and isinstance(theta, list) and len(theta) == len(vocab) + 1):
            return None
        if not all(isinstance(v, list) and len(v) == len(vocab) for v in (mu, sd)):
            return None
        return {"schema": str(m.get("version", "v1")), "vocab": vocab, "theta": theta,
                "mu": mu, "sd": sd, "cv": src.get("cv") or m.get("cv")}
    except Exception:
        return None


def share_export():
    """Everything a friend needs — likes, dislikes, watchlist, seen ids, and (when
    trained) your taste model — in one portable, versioned payload."""
    lib = list(_library_entries().values())
    def pick(e):
        return {"id": e["id"], "title": e["title"], "year": e["year"],
                "genres": e["genres"], "link": e["link"]}
    out = {"app": "tastebuds", "version": SHARE_VERSION,
           "likes":     [pick(e) for e in lib if e["status"] == "3"],
           "dislikes":  [pick(e) for e in lib if e["status"] == "1"],
           "watchlist": [pick(e) for e in lib if e["status"] == "watchlist"],
           "seen":      sorted(e["id"] for e in lib if e["status"] in ("1", "2", "3"))}
    model = _portable_model()
    if model:
        out["model"] = model
    return out


def save_share_file(name=""):
    """Write your taste file into the data folder and show it in Finder or
    Explorer. (The app's window can't download files the way a browser does.)
    Returns the file name."""
    name = str(name or "").strip()[:60]
    payload = dict(share_export(), name=name, exported=date.today().isoformat())
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    fname = (slug + "-" if slug else "") + "tastebuds.json"
    path = os.path.join(DATA_DIR, fname)
    _atomic_write(path, json.dumps(payload, ensure_ascii=False))
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-R", path])
        elif os.name == "nt":
            subprocess.Popen('explorer /select,"%s"' % path)
        else:
            subprocess.Popen(["xdg-open", DATA_DIR])
    except Exception:
        pass
    return fname


def _web_link(url):
    """A friend's file is someone else's data: keep http(s) links, drop the rest."""
    url = str(url or "")
    return url if url.startswith(("https://", "http://")) else ""


def _clean_friend(data):
    """Sanitize one imported friend record: name, capped film lists, seen ids,
    and (when present and well-formed) their portable taste model. Old likes-only
    share files import fine — the extra fields just stay empty."""
    name = (str(data.get("name") or "").strip() or "a friend")[:60]

    def films(key, cap):
        out = []
        for m in (data.get(key) or [])[:cap]:   # cap an imported file to a sane size
            if isinstance(m, dict) and str(m.get("id", "")).isdigit():
                out.append({"id": int(m["id"]), "title": str(m.get("title", "")), "year": str(m.get("year", "")),
                            "genres": m.get("genres", ""), "link": _web_link(m.get("link"))})
        return out

    fr = {"name": name, "likes": films("likes", 5000), "dislikes": films("dislikes", 5000),
          "watchlist": films("watchlist", 2000),
          "seen": sorted({int(x) for x in (data.get("seen") or [])[:20000]
                          if (isinstance(x, int) and x > 0)
                          or (isinstance(x, str) and x.isdigit())})}
    mdl = data.get("model")
    if isinstance(mdl, dict):
        vocab, theta, mu, sd = mdl.get("vocab"), mdl.get("theta"), mdl.get("mu"), mdl.get("sd")
        if (isinstance(vocab, list) and isinstance(theta, list) and 0 < len(vocab) <= 20000
                and len(theta) == len(vocab) + 1
                and all(isinstance(v, list) and len(v) == len(vocab) for v in (mu, sd))
                and all(isinstance(t, (int, float)) for t in theta)):
            fr["model"] = {"schema": str(mdl.get("schema", "")), "vocab": [str(v) for v in vocab],
                           "theta": [float(t) for t in theta],
                           "mu": [float(v) for v in mu], "sd": [float(v) for v in sd],
                           "cv": mdl.get("cv") if isinstance(mdl.get("cv"), dict) else None}
    return fr


def load_friends():
    """All imported friends as a list. Migrates a legacy single friend.json into
    the multi-friend friends.json the first time it's read."""
    if not os.path.exists(FRIENDS_PATH) and os.path.exists(FRIEND_PATH):
        try:
            with open(FRIEND_PATH, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict) and d.get("likes") is not None:
                _atomic_write(FRIENDS_PATH, json.dumps([_clean_friend(d)], ensure_ascii=False))
        except Exception:
            pass
    if os.path.exists(FRIENDS_PATH):
        try:
            with open(FRIENDS_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                return [d for d in data if isinstance(d, dict) and d.get("likes") is not None]
        except Exception:
            return []
    return []


def friends_info():
    """Lightweight list for the UI: name + counts + whether a model came along."""
    return [{"name": d.get("name") or "a friend", "count": len(d.get("likes") or []),
             "watch": len(d.get("watchlist") or []), "model": bool(d.get("model"))}
            for d in load_friends()]


def save_friend(data):
    """Add or replace one friend (keyed by name) in friends.json."""
    if not (isinstance(data, dict) and isinstance(data.get("likes"), list)):
        raise ValueError("not a taste file")
    fr = _clean_friend(data)
    friends = [d for d in load_friends() if (d.get("name") or "a friend") != fr["name"]]
    friends.append(fr)
    _atomic_write(FRIENDS_PATH, json.dumps(friends, ensure_ascii=False))
    return {"name": fr["name"], "count": len(fr["likes"]), "friends": friends_info()}


def remove_friend(name=None):
    """Remove one friend by name, or all friends when name is None."""
    if name is None:
        friends = []
    else:
        friends = [d for d in load_friends() if (d.get("name") or "a friend") != name]
    _atomic_write(FRIENDS_PATH, json.dumps(friends, ensure_ascii=False))
    return friends_info()


# --------------------------------------------------------------------------
# Streaming providers (filter discover to what you can actually stream)
# --------------------------------------------------------------------------
def load_providers():
    if os.path.exists(PROVIDERS_PATH):
        try:
            with open(PROVIDERS_PATH, "r", encoding="utf-8") as f:
                d = json.load(f)
            region = str(d.get("region") or "").upper()[:2]
            ids = [int(x) for x in (d.get("providers") or []) if str(x).strip().isdigit()]
            return {"region": region, "providers": ids}
        except Exception:
            pass
    return {"region": "", "providers": []}


def save_providers(region, providers):
    region = str(region or "").upper()[:2]
    ids, seen = [], set()
    for x in (providers or []):
        if str(x).strip().isdigit() and int(x) not in seen:
            seen.add(int(x)); ids.append(int(x))
    ids = ids[:40]
    _atomic_write(PROVIDERS_PATH, json.dumps({"region": region, "providers": ids}, ensure_ascii=False))
    return {"region": region, "providers": ids}


PROVIDERS_TTL = 7 * 86400   # availability moves slowly; re-check weekly
_providers_cache_lock = threading.Lock()


def available_ids(ids, prefs=None):
    """"Where you watch" for films that didn't come from TMDb discover (which
    filters by itself): the ones you can stream on your services. All of them
    if the filter is off. A film whose lookup fails stays in: better a maybe
    than a film wrongly dropped."""
    ids = list(ids)
    prefs = prefs or load_providers()
    region, mine = prefs.get("region"), {int(x) for x in prefs.get("providers") or []}
    if not (region and mine and ids):
        return set(ids)
    with _providers_cache_lock:
        try:
            with open(PROVIDERS_CACHE_PATH, "r", encoding="utf-8") as f:
                cache = json.load(f)
        except Exception:
            cache = {}
    now = time.time()

    def known(i):
        e = cache.get("%d:%s" % (i, region))
        return e if isinstance(e, dict) and now - e.get("ts", 0) <= PROVIDERS_TTL else None

    def look_up(i):
        try:
            d = tmdb_get("movie/%d/watch/providers" % i, {}) or {}
            flat = ((d.get("results") or {}).get(region) or {}).get("flatrate") or []
            return {"ts": now, "flatrate": [int(p["provider_id"]) for p in flat if p.get("provider_id") is not None]}
        except Exception:
            return None

    todo = [i for i in dict.fromkeys(ids) if known(i) is None]
    fresh = {}
    if todo:
        with ThreadPoolExecutor(max_workers=6) as ex:
            fresh = {i: e for i, e in zip(todo, ex.map(look_up, todo)) if e}
    if fresh:
        with _providers_cache_lock:
            try:                                  # merge: another lookup may have saved meanwhile
                with open(PROVIDERS_CACHE_PATH, "r", encoding="utf-8") as f:
                    cache = json.load(f)
            except Exception:
                pass
            cache.update({"%d:%s" % (i, region): e for i, e in fresh.items()})
            try:
                os.makedirs(os.path.dirname(PROVIDERS_CACHE_PATH), exist_ok=True)
                _atomic_write(PROVIDERS_CACHE_PATH, json.dumps(cache))
            except Exception:
                pass
    out = set()
    for i in ids:
        e = fresh.get(i) or known(i)
        if e is None or set(e.get("flatrate") or []) & mine:
            out.add(i)
    return out


# --------------------------------------------------------------------------
# Model training weights (how strongly each reaction counts)
# --------------------------------------------------------------------------
DEFAULT_WEIGHTS = {"like": 1.0, "indifferent": 0.5, "disliked": 1.0, "not_interested": 0.3}


def load_weights():
    w = dict(DEFAULT_WEIGHTS)
    if os.path.exists(WEIGHTS_PATH):
        try:
            with open(WEIGHTS_PATH, "r", encoding="utf-8") as f:
                d = json.load(f)
            for k in w:
                if k in d:
                    w[k] = max(0.0, min(2.0, float(d[k])))
        except Exception:
            pass
    return w


def save_weights(d):
    w = load_weights()
    for k in DEFAULT_WEIGHTS:
        if isinstance(d, dict) and k in d:
            try:
                w[k] = max(0.0, min(2.0, float(d[k])))
            except (TypeError, ValueError):
                pass
    _atomic_write(WEIGHTS_PATH, json.dumps(w, ensure_ascii=False))
    return w


def list_providers(region):
    """Streaming services available in `region`, ordered by TMDb display priority."""
    region = str(region or "").upper()[:2]
    if not API_KEY or not region:
        return []
    try:
        data = tmdb_get("watch/providers/movie", {"language": LANGUAGE, "watch_region": region})
    except Exception:
        return []
    provs = sorted(data.get("results", []), key=lambda p: p.get("display_priority", 999))
    out = []
    for p in provs[:60]:
        out.append({"id": p.get("provider_id"), "name": p.get("provider_name", ""),
                    "logo": (IMG_BASE_W92 + p["logo_path"]) if p.get("logo_path") else ""})
    return out


# --------------------------------------------------------------------------
# First-run onboarding
# --------------------------------------------------------------------------
def needs_onboarding():
    """True only on a genuinely fresh start: no channels yet and nothing logged."""
    try:
        if load_channels():
            return False
        return len(rated_ids()) == 0 and len(watchlist_ids()) == 0
    except Exception:
        return False


# --------------------------------------------------------------------------
# Candidate buffer + session state
# --------------------------------------------------------------------------
_buffer = []
_shown_session = set()
_last_shown = None
_action_stack = []
_buf_lock = threading.Lock()
_rec_seen = {}   # profile -> set of recommendation ids already shown this session (kept fresh)


_shortlist_flag = False   # last include-shortlist mode; flipping it flushes the buffer


def next_candidate(include_shortlist=False):
    global _last_shown, _shortlist_flag
    with _buf_lock:
        if include_shortlist != _shortlist_flag:   # mode changed -> drop stale buffer
            _buffer.clear()
            _shortlist_flag = include_shortlist
        chans = [c for c in load_channels() if c.get("enabled", True)]
        if not chans:
            return {"error": "nochannels"}
        with _io_lock:
            already = ((seen_rated_ids() if include_shortlist else rated_ids())
                       | watchlist_ids() | not_interested_ids() | _shown_session)
        attempts, fetched, last_err, pending = 0, False, None, None
        while not _buffer and chans and attempts < 14:
            attempts += 1
            channel = random.choice(chans)
            try:
                cands = fetch_channel(channel)
                fetched = True
            except urllib.error.HTTPError as e:
                if e.code in (401, 403):
                    return {"error": "auth"}
                fetched = True          # TMDb answered; just not with films
                continue
            except FestivalPending as e:
                pending = str(e)
                chans = [c for c in chans if c is not channel]     # the others needn't wait for it
                continue
            except Exception as e:
                last_err = e
                continue
            for c in cands:
                if c["id"] not in already:
                    _buffer.append(c)
        if not _buffer:
            if pending is not None and not fetched:
                return {"error": "festival", "detail": pending}
            if not fetched and last_err is not None:   # never reached TMDb at all
                return {"error": "network", "detail": str(last_err)[:200]}
            return None
        movie = _buffer.pop(0)
        _shown_session.add(movie["id"])
        _last_shown = movie
        return movie


# --------------------------------------------------------------------------
# Director lookup (one small cached call per shown film)
# --------------------------------------------------------------------------
_director_cache = None
def _directors():
    global _director_cache
    if _director_cache is None:
        _director_cache = {}
        if os.path.exists(DIRECTOR_CACHE_PATH):
            try:
                with open(DIRECTOR_CACHE_PATH, "r", encoding="utf-8") as f:
                    _director_cache = json.load(f)
            except Exception:
                _director_cache = {}
    return _director_cache


def fetch_director(movie_id):
    cache = _directors(); key = str(movie_id)
    if key in cache:
        return cache[key]
    if not API_KEY:
        return None
    try:
        data = tmdb_get(f"movie/{movie_id}/credits", {})
    except Exception:
        return None          # couldn't ask (offline, busy): don't remember that as "none"
    director = next((c["name"] for c in data.get("crew", []) if c.get("job") == "Director"), None)
    cache[key] = director
    try:
        _atomic_write(DIRECTOR_CACHE_PATH, json.dumps(cache))
    except Exception:
        pass
    return director


def _director_cached(movie_id):
    """Director from the cache only (no network) — for fast list rendering."""
    return _directors().get(str(movie_id))


# --------------------------------------------------------------------------
# Poster lookup (cached; used by the watchlist view)
# --------------------------------------------------------------------------
_poster_cache = None
def _posters():
    global _poster_cache
    if _poster_cache is None:
        _poster_cache = {}
        if os.path.exists(POSTER_CACHE_PATH):
            try:
                with open(POSTER_CACHE_PATH, "r", encoding="utf-8") as f:
                    _poster_cache = json.load(f)
            except Exception:
                _poster_cache = {}
    return _poster_cache


def _poster_cached(movie_id):
    """Poster URL from the cache only (no network); None if not cached or none exists."""
    p = _posters().get(str(movie_id))
    return (IMG_BASE + p) if p else None


_details_cache = {}
def fetch_details(movie_id):
    """Poster + synopsis for one film, cache-first. Fills in candidates that
    arrive bare — e.g. recommendations sourced from your 0-shortlist when the
    discover pool runs dry late in a session."""
    if movie_id in _details_cache:
        return _details_cache[movie_id]
    out = {"poster": _poster_cached(movie_id), "overview": ""}
    if API_KEY:
        try:
            d = tmdb_get(f"movie/{movie_id}", {"language": LANGUAGE})
            p = d.get("poster_path")
            if p:
                out["poster"] = IMG_BASE + p
            out["overview"] = d.get("overview") or ""
        except Exception:
            return out       # couldn't ask: show what we have, try again next time
    _details_cache[movie_id] = out
    return out


def fetch_poster(movie_id):
    """Poster URL, cache-first then one TMDb fetch (cached so it never re-hits)."""
    cache = _posters(); key = str(movie_id)
    if key in cache:
        return (IMG_BASE + cache[key]) if cache[key] else None
    if not API_KEY:
        return None
    try:
        path = tmdb_get(f"movie/{movie_id}", {}).get("poster_path")
    except Exception:
        return None          # couldn't ask (offline, busy): try again next time
    cache[key] = path
    try:
        _atomic_write(POSTER_CACHE_PATH, json.dumps(cache))
    except Exception:
        pass
    return (IMG_BASE + path) if path else None


def get_watchlist():
    """Saved films, newest first, enriched from caches only (posters fill in lazily
    via /api/poster so the sheet opens instantly)."""
    items = []
    for line in _table_lines(WATCHLIST_PATH):   # | Title | Year | Genres | TMDb ID | Link | Added on |
        c = [x.strip() for x in line.strip().strip("|").split("|")]
        if len(c) > WATCH_ID_COL and c[WATCH_ID_COL].isdigit():
            mid = int(c[WATCH_ID_COL])
            items.append({"id": mid, "title": c[0], "year": c[1], "genres": c[2],
                          "link": c[4] if len(c) > 4 else f"https://www.themoviedb.org/movie/{mid}",
                          "poster": _poster_cached(mid), "director": _director_cached(mid)})
    items.reverse()   # most recently added on top
    return items


def get_not_interested():
    """Films you dismissed, newest first, in the same shape as the other lists."""
    items = []
    for line in _table_lines(NOT_INTERESTED_PATH):   # | Title | Year | Genres | TMDb ID | Link | Marked on |
        c = [x.strip() for x in line.strip().strip("|").split("|")]
        if len(c) > NOT_INTERESTED_ID_COL and c[NOT_INTERESTED_ID_COL].isdigit():
            mid = int(c[NOT_INTERESTED_ID_COL])
            items.append({"id": mid, "title": c[0], "year": c[1], "genres": c[2],
                          "link": c[4] if len(c) > 4 else f"https://www.themoviedb.org/movie/{mid}",
                          "poster": _poster_cached(mid), "director": _director_cached(mid)})
    items.reverse()
    return items


def get_rated(status):
    """Films you rated with a given status ('3' liked … '0' not seen), newest
    first, enriched from caches only (posters fill in lazily via /api/poster)."""
    items = []
    moved_on = (watchlist_ids() | not_interested_ids()) if status == "0" else set()   # as in stats()
    for line in _table_lines(MD_PATH):   # | Rating | Status | Title | Year | Genres | TMDb ID | Link | ... |
        c = [x.strip() for x in line.strip().strip("|").split("|")]
        if len(c) > MD_ID_COL and c[MD_ID_COL].isdigit() and c[0] == status:
            mid = int(c[MD_ID_COL])
            if mid in moved_on:
                continue
            items.append({"id": mid, "title": c[2], "year": c[3], "genres": c[4],
                          "link": c[6] if len(c) > 6 else f"https://www.themoviedb.org/movie/{mid}",
                          "poster": _poster_cached(mid), "director": _director_cached(mid)})
    items.reverse()   # most recently rated on top
    return items


# --------------------------------------------------------------------------
# ML recommender bridge (runs ml-recommender/recommend.py as a subprocess so
# the rater itself stays dependency-free)
# --------------------------------------------------------------------------
def _run_recommender_inproc(extra_args):
    """The recommender without a subprocess — for the packaged app, where
    sys.executable is the app binary, not Python (PyInstaller). Reuses
    recommend.py's own CLI entry via argv + captured stdout, so behavior and
    output stay identical to the subprocess path."""
    import io
    import contextlib
    if ML_DIR not in sys.path:
        sys.path.insert(0, ML_DIR)
    try:
        import recommend
    except ImportError as e:
        if "numpy" in str(e).lower():
            return False, ("NumPy isn't installed (the recommender needs it). In Terminal:\n"
                           "pip install -r ml-recommender/requirements.txt")
        return False, str(e)
    argv, out = sys.argv, io.StringIO()
    try:
        sys.argv = ["recommend.py", "--json"] + list(extra_args)
        with contextlib.redirect_stdout(out):
            recommend.main()
    except SystemExit as e:
        if e.code not in (0, None):
            return False, "Something went wrong while working out recommendations (code %s)." % e.code
    except Exception as e:
        return False, str(e)
    finally:
        sys.argv = argv
    try:
        return True, json.loads(out.getvalue().strip().splitlines()[-1])
    except Exception:
        return False, "Couldn't parse the recommender's output."


_recommender_lock = threading.Lock()


def run_recommender(extra_args, timeout=600):
    """One run at a time. In the packaged app a run borrows this process's argv
    and stdout, so two at once would read each other's answers; and a second
    run that waits finds the freshly trained model instead of training its own."""
    with _recommender_lock:
        return _run_recommender(extra_args, timeout)


def _run_recommender(extra_args, timeout):
    if getattr(sys, "frozen", False) or os.environ.get("TASTEBUDS_INPROC") == "1":
        return _run_recommender_inproc(extra_args)
    if not os.path.exists(RECOMMEND_PY):
        return False, "The ml-recommender folder isn't here."
    try:
        proc = subprocess.run([sys.executable, RECOMMEND_PY, "--json"] + extra_args,
                              cwd=ML_DIR, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, "This took too long, so Tastebuds stopped it. Please try again."
    except Exception as e:
        return False, str(e)
    if proc.returncode != 0:
        err = proc.stderr or ""
        if "ModuleNotFoundError" in err and "numpy" in err:
            return False, ("NumPy isn't installed (the recommender needs it). In Terminal:\n"
                           "pip install -r ml-recommender/requirements.txt")
        tail = "\n".join(err.strip().splitlines()[-3:])
        return False, tail or "The recommender failed."
    out = (proc.stdout or "").strip()
    try:
        return True, json.loads(out)
    except Exception:
        try:
            return True, json.loads(out.splitlines()[-1])
        except Exception:
            return False, "Couldn't parse the recommender's output."


# --------------------------------------------------------------------------
# LAN mode + QR pairing (all stdlib, like the rest of the rater)
#
# Off by default: the server binds 127.0.0.1 with a fresh token per run, as
# always. Pairing switches on only when asked for — "Pair a phone" -> "Turn on
# pairing" starts a second listener on this machine's LAN address (enable_lan),
# for this session only. With --lan (or TASTEBUDS_LAN=1) the whole server binds
# the local network from the start instead. Either way the port is stable and
# the pairing token PERSISTENT, so a phone's home-screen icon keeps working
# across restarts. Non-local visitors must present the token
# (?t=...) to get the page — delivered by scanning the QR in "Pair a phone".
# The Host-header check still pins requests to loopback or our advertised LAN
# IP, so DNS-rebinding stays closed.
# --------------------------------------------------------------------------
LAN_MODE = False
LAN_IP = None
LAN_HOST = None      # Bonjour .local name — the stable way to reach this machine
LAN_PORT = None
LAN_PORT_DEFAULT = 8765
LAN_TOKEN_PATH = os.path.join(DATA_DIR, "lan_token.txt")
PAIR_TOKEN = None    # what paired devices present (persistent); the local window keeps TOKEN
_LAN_SERVER = None   # the on-demand pairing listener; None when off or fixed by --lan
PAIRING_PATH = os.path.join(DATA_DIR, "pairing.json")   # {"on_start": bool} — Pair panel checkbox
_PAIR_WANTED = False  # the user's switch; the watcher keeps a listener up while it's on
_lan_lock = threading.Lock()
_lan_watcher = None
LAN_WATCH_SECONDS = 5


def lan_ip():
    """This machine's LAN address (no packets sent)."""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.254.254.254", 1))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def lan_hostname():
    """This machine's Bonjour (.local) name — pairing against the NAME means
    home-screen icons survive IP changes. On macOS the authoritative source is
    `scutil --get LocalHostName` (socket.gethostname() often returns a
    router-assigned name like something.fritz.box, which is NOT resolvable as
    .local). The name is only advertised if it actually resolves here;
    otherwise pairing falls back to the numeric IP."""
    import socket
    name = None
    if sys.platform == "darwin":
        try:
            r = subprocess.run(["scutil", "--get", "LocalHostName"],
                               capture_output=True, text=True, timeout=3)
            if r.returncode == 0:
                name = r.stdout.strip()
        except Exception:
            pass
    if not name:
        name = (socket.gethostname() or "").split(".")[0].strip()
    if not name or name.lower() == "localhost":
        return None
    host = name.lower() + ".local"
    try:
        socket.getaddrinfo(host, None)   # advertise only what resolves
    except Exception:
        return None
    return host


def persistent_token():
    """The pairing token for LAN mode — minted once, kept in your data folder."""
    try:
        with open(LAN_TOKEN_PATH, "r", encoding="utf-8") as f:
            t = f.read().strip()
        if len(t) == 32 and all(c in "0123456789abcdef" for c in t):
            return t
    except Exception:
        pass
    t = secrets.token_hex(16)
    try:
        _atomic_write(LAN_TOKEN_PATH, t)
    except Exception:
        pass
    return t


def pair_url():
    """The QR's URL: the .local name when available (stable), else the IP."""
    if not LAN_MODE:
        return None
    host = LAN_HOST or LAN_IP
    return f"http://{host}:{LAN_PORT}/?t={PAIR_TOKEN}"


def pair_url_ip():
    """Numeric-address fallback (some non-Apple devices don't resolve .local)."""
    return f"http://{LAN_IP}:{LAN_PORT}/?t={PAIR_TOKEN}" if LAN_MODE else None


def _usable_lan_ip(ip):
    return bool(ip) and not ip.startswith("127.")   # lan_ip() falls back to loopback offline


def enable_lan(port=None):
    """Turn pairing on for this session: a second listener on this machine's
    LAN address, sharing the same handler; the local window keeps its own
    loopback server and token. Returns (ok, message)."""
    global LAN_MODE, LAN_IP, LAN_HOST, LAN_PORT, PAIR_TOKEN, _LAN_SERVER
    if LAN_MODE:
        return True, "on"
    ip = lan_ip()
    if not _usable_lan_ip(ip):
        return False, "No network found. Connect this computer to Wi-Fi and try again."
    p = int(port or LAN_PORT_DEFAULT)
    try:
        srv = ThreadingHTTPServer((ip, p), Handler)
    except OSError:
        return False, "Port %d is busy on this computer, so pairing can't start." % p
    LAN_IP, LAN_PORT = ip, p
    LAN_HOST = lan_hostname()
    PAIR_TOKEN = persistent_token()
    _LAN_SERVER = srv
    LAN_MODE = True          # last: the Host check only admits LAN names from here on
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return True, "on"


def disable_lan():
    """Turn on-demand pairing off again (paired icons work again next time)."""
    global LAN_MODE, LAN_IP, LAN_HOST, LAN_PORT, _LAN_SERVER
    if not LAN_MODE:
        return True, "off"
    srv = _LAN_SERVER
    if srv is None:
        return False, "Pairing was switched on at startup (--lan) and stays on until you quit."
    LAN_MODE = False         # first: stop admitting LAN requests
    _LAN_SERVER = None
    LAN_IP = LAN_HOST = LAN_PORT = None
    try:
        srv.shutdown()
        srv.server_close()
    except Exception:
        pass
    return True, "off"


def pair_on_start():
    """Did the user tick 'Keep pairing on when Tastebuds starts'? (default: no)"""
    try:
        with open(PAIRING_PATH, "r", encoding="utf-8") as f:
            return bool(json.load(f).get("on_start"))
    except Exception:
        return False


def set_pair_on_start(on):
    _atomic_write(PAIRING_PATH, json.dumps({"on_start": bool(on)}) + "\n")


def want_pairing(on):
    """The user's on/off switch. While on, a watcher keeps the listener up:
    it starts pairing once a network appears and follows Wi-Fi changes."""
    global _PAIR_WANTED
    with _lan_lock:
        _PAIR_WANTED = bool(on)
        result = enable_lan() if on else disable_lan()
    if on:
        _start_lan_watcher()
    return result


def lan_tick():
    """One watcher step. Moving to another Wi-Fi gives this computer a new
    address; the listener moves with it, and since paired devices use the
    .local name, their home-screen icons keep working on the new network."""
    with _lan_lock:
        if not _PAIR_WANTED:
            return None
        if not LAN_MODE:                       # no network when switched on / at launch
            return "started" if enable_lan()[0] else None
        if _LAN_SERVER is None:                # --lan: already on every address
            return None
        ip = lan_ip()
        if _usable_lan_ip(ip) and ip != LAN_IP:
            port = LAN_PORT
            disable_lan()
            return "moved" if enable_lan(port)[0] else None
    return None


def _start_lan_watcher():
    global _lan_watcher
    if _lan_watcher is not None:
        return

    def loop():
        import time as _time
        while True:
            _time.sleep(LAN_WATCH_SECONDS)
            try:
                lan_tick()
            except Exception:
                pass

    _lan_watcher = threading.Thread(target=loop, daemon=True)
    _lan_watcher.start()


def start_saved_pairing():
    """At launch: switch pairing on if the user asked for that in the Pair panel."""
    if LAN_MODE or not pair_on_start():
        return None
    return want_pairing(True)[0]


def open_data_folder():
    """Show the data folder in Finder / Explorer / the desktop's file manager."""
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", DATA_DIR])
        elif os.name == "nt":
            os.startfile(DATA_DIR)   # noqa: only exists on Windows
        else:
            subprocess.Popen(["xdg-open", DATA_DIR])
        return True
    except Exception:
        return False


# --------------------------------------------------------------------------
# Updates (About > Check for updates)
#
# Nothing is contacted until the user presses the button. Then: ask GitHub for
# the newest published release; if it is newer and this is a downloaded app,
# fetch the installer for this computer, check it against the SHA-256 checksum
# GitHub publishes for it, hand it to the system, and quit so the installer can
# replace the app. A copy that runs from the code folder is only told about the
# new version (it updates with git). Your data folder is never touched.
#
# The two file names below are the ones .github/workflows/release.yml uploads.
# --------------------------------------------------------------------------
REPO = "VladGiurgiu0/movies"
RELEASE_API = "https://api.github.com/repos/%s/releases/latest" % REPO
RELEASE_PAGE = "https://github.com/%s/releases/latest" % REPO
RELEASE_FILES = "https://github.com/%s/releases/download/" % REPO
UPDATE_FILES = {"darwin": "Tastebuds-Mac.dmg", "win32": "Tastebuds-Windows-Setup.exe"}
QUIT_APP = None        # set by app/launch.py: closes the app window and quits
_update_lock = threading.Lock()
_update = {"state": "idle"}   # idle | downloading | ready | installing | error


def _version_tuple(v):
    m = re.match(r"v?(\d+)\.(\d+)\.(\d+)$", str(v or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None


def can_install_updates():
    """Only a downloaded app can swap itself for a newer download."""
    return bool(getattr(sys, "frozen", False)) and sys.platform in UPDATE_FILES


def check_for_update():
    """Ask GitHub for the newest release. Returns a dict for the About panel."""
    req = urllib.request.Request(RELEASE_API, headers={
        "User-Agent": "tastebuds/" + VERSION, "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            rel = json.loads(resp.read().decode("utf-8"))
        latest = _version_tuple(rel.get("tag_name"))
        if latest is None:
            raise ValueError("unexpected answer")
    except urllib.error.HTTPError as e:
        busy = e.code in (403, 429)
        return {"ok": False, "page": RELEASE_PAGE, "error":
                "GitHub is busy right now. Please try again in an hour." if busy
                else "Couldn't check for updates. Please try again later."}
    except Exception:
        return {"ok": False, "page": RELEASE_PAGE, "error":
                "Couldn't check for updates. Check your internet connection and try again."}
    page = str(rel.get("html_url") or "")
    out = {"ok": True, "current": VERSION, "latest": ".".join(map(str, latest)),
           "newer": latest > _version_tuple(VERSION),
           "page": page if page.startswith("https://github.com/") else RELEASE_PAGE,
           "can_install": False, "size": 0}
    if out["newer"] and can_install_updates():
        for a in rel.get("assets") or []:
            if (a.get("name") == UPDATE_FILES[sys.platform]
                    and str(a.get("browser_download_url") or "").startswith(RELEASE_FILES)
                    and re.match(r"sha256:[0-9a-f]{64}$", str(a.get("digest") or ""))):
                out["can_install"], out["size"] = True, int(a.get("size") or 0)
                with _update_lock:
                    same = _update["state"] == "ready" and _update.get("version") == out["latest"]
                    if _update["state"] not in ("downloading", "installing") and not same:
                        _update.clear()
                        _update.update(state="idle", version=out["latest"], name=a["name"],
                                       url=a["browser_download_url"], total=out["size"],
                                       sha256=a["digest"].split(":", 1)[1], done=0)
                break
    return out


def update_status():
    with _update_lock:
        return {k: _update.get(k) for k in ("state", "version", "done", "total", "error")}


def _sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def start_update_download():
    """Fetch the installer found by check_for_update(), in the background."""
    with _update_lock:
        if _update["state"] in ("downloading", "ready"):
            return True, ""
        if not _update.get("url"):
            return False, "Check for updates first."
        _update.update(state="downloading", done=0, error="")
        job = dict(_update)
    threading.Thread(target=_download_update, args=(job,), daemon=True).start()
    return True, ""


def _download_update(job):
    def finish(**kw):
        with _update_lock:
            _update.update(kw)
    folder = os.path.join(tempfile.gettempdir(), "tastebuds-update")
    path = os.path.join(folder, job["name"])
    try:
        os.makedirs(folder, exist_ok=True)
        req = urllib.request.Request(job["url"], headers={"User-Agent": "tastebuds/" + VERSION})
        done = 0
        with urllib.request.urlopen(req, timeout=30) as resp, open(path, "wb") as f:
            for block in iter(lambda: resp.read(1 << 18), b""):
                f.write(block)
                done += len(block)
                finish(done=done)
        if _sha256_of(path) != job["sha256"]:
            os.remove(path)
            finish(state="error", error="The download was damaged, so Tastebuds deleted it. Please try again.")
            return
        finish(state="ready", path=path)
    except Exception:
        finish(state="error", error="The download stopped. Check your internet connection and try again.")


def install_update():
    """Open the checked installer, then quit so it can replace the app.
    Returns (ok, message)."""
    with _update_lock:
        if _update["state"] != "ready":
            return False, "Download the update first."
        path, sha = _update["path"], _update["sha256"]
    try:
        if _sha256_of(path) != sha:          # still the file we checked?
            raise ValueError("changed")
        if sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            os.startfile(path)               # noqa: only exists on Windows
    except Exception:
        with _update_lock:
            _update.update(state="idle", done=0)
        return False, "Couldn't open the installer. Please download the update again."
    with _update_lock:
        _update["state"] = "installing"
    if QUIT_APP is not None:                 # leave time for the page to say goodbye
        t = threading.Timer(2.0, QUIT_APP)
        t.daemon = True
        t.start()
    return True, ""


# ---- QR encoder (byte mode, ECC level M, versions 1-10) --------------------
_QR_DATA_CW = {1: 16, 2: 28, 3: 44, 4: 64, 5: 86, 6: 108, 7: 124, 8: 154, 9: 182, 10: 216}
_QR_BLOCKS = {1: [(1, 16, 10)], 2: [(1, 28, 16)], 3: [(1, 44, 26)], 4: [(2, 32, 18)],
              5: [(2, 43, 24)], 6: [(4, 27, 16)], 7: [(4, 31, 18)],
              8: [(2, 38, 22), (2, 39, 22)], 9: [(3, 36, 22), (2, 37, 22)],
              10: [(4, 43, 26), (1, 44, 26)]}
_QR_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34],
             7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46], 10: [6, 28, 50]}
_QR_REMAINDER = {1: 0, 2: 7, 3: 7, 4: 7, 5: 7, 6: 7, 7: 0, 8: 0, 9: 0, 10: 0}

_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a, b):
    return 0 if (a == 0 or b == 0) else _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_ecc(data, n_ecc):
    gen = [1]                                  # product of (x - a^i), highest power first
    for i in range(n_ecc):
        nxt = gen + [0]                        # gen * x
        for j, g in enumerate(gen):            # + gen * a^i
            nxt[j + 1] ^= _gf_mul(g, _GF_EXP[i])
        gen = nxt
    rem = [0] * n_ecc
    for d in data:
        factor = d ^ rem[0]
        rem = rem[1:] + [0]
        for j in range(n_ecc):
            rem[j] ^= _gf_mul(gen[j + 1], factor)
    return rem


def _bch_remainder(data, poly, poly_bits, total_bits):
    v = data << (poly_bits - 1)
    for i in range(total_bits - 1, poly_bits - 2, -1):
        if v & (1 << i):
            v ^= poly << (i - (poly_bits - 1))
    return v


def _qr_matrix(payload):
    """payload: bytes. Returns the module matrix (list of rows of 0/1)."""
    version = next((v for v in range(1, 11) if _QR_DATA_CW[v] - 2 >= len(payload)), None)
    if version is None:
        raise ValueError("payload too long for QR v10")
    n_data = _QR_DATA_CW[version]
    # --- bit stream: mode 0100, 8-bit count (v1-9) / 16-bit (v10), data, terminator, pad
    bits = "0100" + format(len(payload), "016b" if version >= 10 else "08b")
    bits += "".join(format(b, "08b") for b in payload)
    bits += "0" * min(4, n_data * 8 - len(bits))
    if len(bits) % 8:
        bits += "0" * (8 - len(bits) % 8)
    pads = ("11101100", "00010001")
    i = 0
    while len(bits) < n_data * 8:
        bits += pads[i % 2]; i += 1
    cw = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    # --- split into blocks, compute ECC, interleave
    blocks, eccs, pos = [], [], 0
    for count, dlen, elen in _QR_BLOCKS[version]:
        for _ in range(count):
            block = cw[pos:pos + dlen]; pos += dlen
            blocks.append(block); eccs.append(_rs_ecc(block, elen))
    final = []
    for i in range(max(len(b) for b in blocks)):
        for b in blocks:
            if i < len(b):
                final.append(b[i])
    for i in range(len(eccs[0])):
        for e in eccs:
            final.append(e[i])
    stream = "".join(format(b, "08b") for b in final) + "0" * _QR_REMAINDER[version]
    # --- module matrix with function patterns
    size = 17 + 4 * version
    M = [[None] * size for _ in range(size)]

    def put_finder(r, c):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                rr, cc = r + dr, c + dc
                if 0 <= rr < size and 0 <= cc < size:
                    inside = 0 <= dr <= 6 and 0 <= dc <= 6
                    ring = inside and (dr in (0, 6) or dc in (0, 6))
                    core = inside and 2 <= dr <= 4 and 2 <= dc <= 4
                    M[rr][cc] = 1 if (ring or core) else 0
    put_finder(0, 0); put_finder(0, size - 7); put_finder(size - 7, 0)
    for i in range(8, size - 8):                       # timing
        v = 1 if i % 2 == 0 else 0
        if M[6][i] is None: M[6][i] = v
        if M[i][6] is None: M[i][6] = v
    ac = _QR_ALIGN[version]                            # alignment (skip the 3 finder corners
    skip = {(6, 6), (6, ac[-1]) if ac else None, (ac[-1], 6) if ac else None}
    for r in ac:                                       #  only — patterns MAY sit on timing)
        for c in ac:
            if (r, c) in skip:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    M[r + dr][c + dc] = 1 if (max(abs(dr), abs(dc)) in (0, 2)) else 0
    M[size - 8][8] = 1                                 # dark module
    fmt_rc = ([(8, c) for c in list(range(0, 6)) + [7, 8]] + [(r, 8) for r in [7] + list(range(5, -1, -1))],
              [(size - 1 - r, 8) for r in range(7)] + [(8, size - 8 + c) for c in range(8)])
    for r, c in fmt_rc[0] + fmt_rc[1]:                 # reserve format areas
        if M[r][c] is None:
            M[r][c] = 0
    if version >= 7:                                   # version info
        vbits = (version << 12) | _bch_remainder(version, 0x1F25, 13, 18)
        for i in range(18):
            b = (vbits >> i) & 1
            M[size - 11 + i % 3][i // 3] = b
            M[i // 3][size - 11 + i % 3] = b
    # --- data placement (zigzag), remember which modules are data
    data_pos = []
    r, c, up, k = size - 1, size - 1, True, 0
    while c > 0:
        if c == 6:
            c -= 1
        rng = range(size - 1, -1, -1) if up else range(size)
        for r in rng:
            for cc in (c, c - 1):
                if M[r][cc] is None:
                    M[r][cc] = int(stream[k]) if k < len(stream) else 0
                    data_pos.append((r, cc)); k += 1
        up = not up; c -= 2

    def masked(mask):
        mm = [row[:] for row in M]
        for (r, c) in data_pos:
            if ((r + c) % 2 == 0 if mask == 0 else
                r % 2 == 0 if mask == 1 else
                c % 3 == 0 if mask == 2 else
                (r + c) % 3 == 0 if mask == 3 else
                (r // 2 + c // 3) % 2 == 0 if mask == 4 else
                (r * c) % 2 + (r * c) % 3 == 0 if mask == 5 else
                ((r * c) % 2 + (r * c) % 3) % 2 == 0 if mask == 6 else
                ((r + c) % 2 + (r * c) % 3) % 2 == 0):
                mm[r][c] ^= 1
        fmt = (0b00 << 3) | mask                       # ECC M = '00'
        f = ((fmt << 10) | _bch_remainder(fmt, 0x537, 11, 15)) ^ 0x5412
        fb = [(f >> i) & 1 for i in range(14, -1, -1)]
        coords1 = [(8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
                   (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8)]
        coords2 = [(size - 1, 8), (size - 2, 8), (size - 3, 8), (size - 4, 8),
                   (size - 5, 8), (size - 6, 8), (size - 7, 8),
                   (8, size - 8), (8, size - 7), (8, size - 6), (8, size - 5),
                   (8, size - 4), (8, size - 3), (8, size - 2), (8, size - 1)]
        for (rr, cc), b in zip(coords1, fb):
            mm[rr][cc] = b
        for (rr, cc), b in zip(coords2, fb):
            mm[rr][cc] = b
        return mm

    def penalty(mm):
        p = 0
        for rows in (mm, list(map(list, zip(*mm)))):   # N1 rows + cols
            for row in rows:
                run, prev = 0, None
                for v in row + [None]:
                    if v == prev:
                        run += 1
                    else:
                        if prev is not None and run >= 5:
                            p += 3 + run - 5
                        run, prev = 1, v
        for r in range(size - 1):                      # N2
            for c in range(size - 1):
                if mm[r][c] == mm[r][c + 1] == mm[r + 1][c] == mm[r + 1][c + 1]:
                    p += 3
        pat1 = [1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0]
        pat2 = pat1[::-1]
        for rows in (mm, list(map(list, zip(*mm)))):   # N3
            for row in rows:
                for i in range(size - 10):
                    seg = row[i:i + 11]
                    if seg == pat1 or seg == pat2:
                        p += 40
        dark = sum(sum(row) for row in mm)             # N4
        p += 10 * (abs(dark * 100 // (size * size) - 50) // 5)
        return p

    best = min(range(8), key=lambda m: penalty(masked(m)))
    return masked(best)


def qr_svg(text, scale=6, border=3):
    """The QR for a piece of text, as a crisp standalone SVG."""
    M = _qr_matrix(text.encode("utf-8"))
    n = len(M) + 2 * border
    cells = "".join(f'<rect x="{c + border}" y="{r + border}" width="1" height="1"/>'
                    for r, row in enumerate(M) for c, v in enumerate(row) if v)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n} {n}" '
            f'width="{n * scale}" height="{n * scale}" shape-rendering="crispEdges">'
            f'<rect width="{n}" height="{n}" fill="#ffffff"/><g fill="#000000">{cells}</g></svg>')


# --------------------------------------------------------------------------
# Web page
# --------------------------------------------------------------------------
PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Tastebuds</title>
<link rel="manifest" href="/manifest.json">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
<link rel="icon" type="image/png" href="/favicon.png">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="default">
<meta name="apple-mobile-web-app-title" content="Tastebuds">
<meta name="theme-color" content="#f5f5f7" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#000000" media="(prefers-color-scheme: dark)">
<style>
  :root{
    --bg:#f5f5f7; --card:#ffffff; --txt:#1d1d1f; --muted:#86868b;
    --line:rgba(0,0,0,.10); --shadow:0 18px 50px rgba(0,0,0,.12);
    --blue:#0071e3; --red:#d70015; --gray-tint:rgba(120,120,128,.14);
    /* button palette (constant across light/dark) */
    --teal:#128f86; --amber:#e7a531; --coral:#dd5a44; --violet:#6f51e0; --graphite:#45454c;
  }
  @media (prefers-color-scheme: dark){
    :root{
      --bg:#000000; --card:#1c1c1e; --txt:#f5f5f7; --muted:#98989d;
      --line:rgba(255,255,255,.12); --shadow:0 18px 55px rgba(0,0,0,.6);
      --blue:#0a84ff; --red:#ff453a; --gray-tint:rgba(120,120,128,.26);
    }
  }
  *{box-sizing:border-box}
  html,body{height:100%}
  /* Keyboard focus: a ring drawn as a shadow, because shadows follow each
     button's own rounded corners in every engine (older WebKit draws outlines
     as plain rectangles). The transparent outline shows in high-contrast mode. */
  :where(a,button){border-radius:6px}
  :is(a,button,select,input:not([type=checkbox]):not([type=range]):not([type=file])):focus-visible{
    outline:2px solid transparent;box-shadow:0 0 0 2px var(--card),0 0 0 4px var(--blue)}
  body{
    margin:0;background:var(--bg);color:var(--txt);
    font-family:system-ui,"Helvetica Neue",Arial,sans-serif;
    -webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility;min-height:100%;
  }
  .page{max-width:820px;margin:0 auto;padding:24px 18px 60px}
  .rail{flex:0 0 132px;position:sticky;top:24px;display:flex;flex-direction:column;align-items:center}
  .col{flex:1;min-width:0;display:flex;flex-direction:column;gap:16px}
  .step{display:flex;flex-direction:column;align-items:center;cursor:pointer;text-align:center}
  .step .dot{width:34px;height:34px;border-radius:50%;background:var(--gray-tint);color:var(--muted);
             display:flex;align-items:center;justify-content:center;font-weight:700;font-size:15px;transition:.2s}
  .step .lbl{font-size:12px;font-weight:600;color:var(--txt);margin-top:6px;letter-spacing:-.01em;line-height:1.2}
  .step.active .dot{background:var(--teal);color:#fff}
  .step:not(.active){opacity:.5}
  .rail .line{width:2px;height:84px;background:var(--line);margin:6px 0}
  .win{background:var(--card);border:1px solid var(--line);border-radius:22px;padding:22px;box-shadow:var(--shadow);scroll-margin-top:18px}
  .win-head{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;margin-bottom:14px}
  .win-head>.hd-left{display:flex;align-items:center;gap:8px;flex-wrap:wrap;flex:1;min-width:0}
  .explore-row{display:flex;align-items:center;gap:10px;margin:0 0 12px;flex-wrap:wrap}
  .explore-row #rec-meta{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .win-title{font-size:17px;font-weight:600;letter-spacing:-.02em}
  .wnum{display:inline-flex;width:26px;height:26px;border-radius:50%;background:var(--gray-tint);color:var(--txt);
        font-weight:700;font-size:13px;align-items:center;justify-content:center;flex:0 0 auto}
  .win-sub{font-size:12px;color:var(--muted);letter-spacing:-.01em}
  .srcchip{display:inline-block;align-self:flex-start;background:rgba(18,143,134,.12);color:var(--teal);font-size:11.5px;font-weight:600;
           padding:3px 10px;border-radius:980px;margin-bottom:10px;letter-spacing:-.01em}
  .cardfoot{display:flex;justify-content:space-between;align-items:center;margin-top:12px}
  #rec-body{min-height:542px}
  .loading{min-height:542px;display:flex;flex-direction:column;align-items:center;justify-content:center;
           color:var(--muted);font-size:14px;letter-spacing:-.01em;text-align:center}
  .dots{display:flex;gap:7px;margin-bottom:14px}
  .dots span{width:9px;height:9px;border-radius:50%;background:var(--violet);opacity:.25;animation:dotpulse 1s infinite ease-in-out}
  .dots span:nth-child(2){animation-delay:.15s}
  .dots span:nth-child(3){animation-delay:.3s}
  @keyframes dotpulse{0%,80%,100%{opacity:.25;transform:translateY(0)}40%{opacity:1;transform:translateY(-6px)}}
  .rec-foot{display:flex;justify-content:center;margin-top:16px}
  .refresh-btn{appearance:none;border:none;border-radius:13px;padding:12px 20px;font:inherit;font-size:14.5px;
               font-weight:600;color:#fff;background:var(--blue);cursor:pointer;display:inline-flex;
               align-items:center;gap:9px;letter-spacing:-.01em;transition:filter .15s ease, transform .06s ease}
  .refresh-btn:hover{filter:brightness(1.06)}
  .refresh-btn:active{transform:translateY(1px)}
  .drawer-head{cursor:pointer;margin-bottom:0}
  .chev{color:var(--muted);transition:transform .18s ease;display:inline-block;font-size:13px}
  .drawer.open .chev{transform:rotate(90deg)}
  .drawer-body{display:none;margin-top:16px}
  .drawer.open .drawer-body{display:block}
  .slider-row{display:flex;align-items:center;gap:10px;margin:2px 0 14px}
  .slider-row span{font-size:11.5px;color:var(--muted);letter-spacing:-.01em}
  .slider-row input[type=range]{flex:1;accent-color:var(--violet)}
  .primarybtn{appearance:none;border:none;border-radius:12px;padding:11px 16px;font:inherit;font-size:14px;
              font-weight:600;color:#fff;background:var(--teal);cursor:pointer;letter-spacing:-.01em}
  .primarybtn.violet{background:var(--violet)}
  .primarybtn:hover{filter:brightness(1.06)}
  .bar{width:100%;max-width:860px;display:flex;justify-content:space-between;
       align-items:center;gap:14px;padding:24px 24px 8px}
  .bar .left{display:flex;align-items:center;gap:12px}
  .bar .name{font-size:15px;font-weight:600;letter-spacing:-.01em;white-space:nowrap}
  .ghost{appearance:none;background:var(--gray-tint);border:none;color:var(--txt);
         font:inherit;font-size:12.5px;font-weight:560;padding:6px 12px;border-radius:980px;
         cursor:pointer;letter-spacing:-.01em}
  .ghost:hover{filter:brightness(1.05)}
  .card{width:100%;max-width:860px;background:var(--card);border:1px solid var(--line);
        border-radius:26px;padding:30px;margin:0;box-shadow:var(--shadow)}
  .row{display:flex;gap:30px;height:390px}
  .poster{height:100%;width:auto;flex:0 0 auto;border-radius:16px;background:rgba(120,120,128,.12);
          aspect-ratio:2/3;object-fit:cover;box-shadow:0 10px 30px rgba(0,0,0,.22)}
  .meta{min-width:0;flex:1;display:flex;flex-direction:column;min-height:0}
  .meta h1{font-size:30px;font-weight:600;letter-spacing:-.022em;line-height:1.1;margin:0 0 8px}
  .sub{color:var(--muted);font-size:15px;margin-bottom:14px;letter-spacing:-.01em}
  .chips{margin-bottom:10px}
  .chip{display:inline-block;background:var(--gray-tint);color:var(--muted);
        font-size:12.5px;padding:4px 11px;border-radius:980px;margin:0 7px 7px 0;letter-spacing:-.01em}
  .overview{font-size:16px;line-height:1.55;color:var(--txt);opacity:.88;
            margin:10px 0 14px;flex:1 1 auto;min-height:0;overflow:auto}
  a.link{color:var(--blue);text-decoration:none;font-size:15px;font-weight:500;letter-spacing:-.01em}
  a.link:hover{text-decoration:underline}
  .rate-row{display:grid;grid-template-columns:1fr 1fr 1fr;gap:12px;margin-top:24px}
  .second-row{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:12px}
  .btn{appearance:none;border:none;border-radius:15px;padding:17px 14px;font-size:16.5px;
       font-weight:600;letter-spacing:-.012em;color:#fff;cursor:pointer;font-family:inherit;
       box-shadow:0 1px 2px rgba(0,0,0,.16), 0 9px 22px -12px rgba(0,0,0,.55);
       transition:transform .06s ease, box-shadow .18s ease, filter .18s ease}
  .btn:hover{filter:brightness(1.07)}
  .btn:active{transform:translateY(1px) scale(.995);box-shadow:0 1px 2px rgba(0,0,0,.2)}
  .like{background:var(--teal)}
  .meh{background:var(--amber);color:#241a06}
  .dislike{background:var(--coral)}
  .skip{background:var(--graphite)}
  .watch{background:var(--violet)}
  .hint{margin-top:14px;text-align:center;font-size:12px;color:var(--muted);letter-spacing:-.01em}
  .foot{max-width:860px;width:100%;padding:0 24px 36px;display:flex;
        justify-content:space-between;align-items:center}
  .foot .pool{font-size:12.5px;color:var(--muted);letter-spacing:-.01em}
  .undo{background:none;border:none;color:var(--muted);font:inherit;font-size:13px;
        cursor:pointer;padding:6px 0;letter-spacing:-.01em}
  .undo:hover{color:var(--txt)}
  .foot-msg{font-size:12.5px;color:var(--muted);letter-spacing:-.01em;text-align:center}
  .msg{padding:48px 14px;text-align:center;color:var(--muted);line-height:1.6;font-size:15px}
  .msg code{background:var(--gray-tint);padding:2px 7px;border-radius:6px;color:var(--txt);font-size:13px}

  /* Channels overlay */
  /* Panels and lists fade in and out. The blurred background is an element of
     its own (#dim) that only changes opacity, so it eases in instead of snapping
     on. Keep it OUTSIDE the overlays: inside a scrolling one, WebKit (the Mac
     app, Safari) paints it over the panel once the panel stops moving. */
  #dim{position:fixed;inset:0;z-index:9;pointer-events:none;background:rgba(0,0,0,.32);opacity:0;visibility:hidden;
       -webkit-backdrop-filter:blur(6px);backdrop-filter:blur(6px);transition:opacity .4s ease,visibility 0s linear .4s}
  #dim.on{opacity:1;visibility:visible;transition-delay:0s}
  .overlay{position:fixed;inset:0;display:flex;visibility:hidden;pointer-events:none;
           align-items:flex-start;justify-content:center;padding:40px 16px;z-index:10;
           overflow:auto;transition:visibility 0s linear .4s}
  .overlay.open{visibility:visible;pointer-events:auto;transition-delay:0s}
  .overlay>.panel{opacity:0;transform:translateY(10px) scale(.985);
           transition:opacity .22s ease,transform .4s cubic-bezier(.32,.72,0,1)}
  .overlay.open>.panel{opacity:1;transform:none}
  @media (prefers-reduced-motion:reduce){
    #dim,.overlay,.overlay>.panel,.wl-sheet{transition-duration:.01s!important;transition-delay:0s!important}
  }
  .panel{width:100%;max-width:560px;background:var(--card);border:1px solid var(--line);
         border-radius:20px;box-shadow:var(--shadow);padding:22px}
  .panel h2{font-size:19px;font-weight:600;letter-spacing:-.02em;margin:0}
  .panel .phead{display:flex;justify-content:space-between;align-items:center;margin-bottom:6px}
  .panel .desc{color:var(--muted);font-size:12.5px;margin:0 0 14px;letter-spacing:-.01em}
  .x{background:none;border:none;color:var(--muted);font-size:20px;cursor:pointer;line-height:1;padding:2px 6px}
  .x:hover{color:var(--txt)}
  .ch{display:flex;align-items:center;gap:10px;padding:10px 0;border-bottom:1px solid var(--line)}
  .ch input[type=checkbox]{width:18px;height:18px;accent-color:var(--blue);flex:0 0 auto}
  .ch .info{flex:1;min-width:0}
  .ch .cn{font-size:14px;font-weight:600;letter-spacing:-.01em}
  .ch .cs{font-size:11.5px;color:var(--muted);letter-spacing:-.01em;
          white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .ch .del{background:none;border:none;color:var(--red);font:inherit;font-size:12px;cursor:pointer}
  .ch .del:hover{text-decoration:underline}
  .addbox{margin-top:16px;padding:16px;background:var(--gray-tint);border-radius:14px}
  .addbox h3{margin:0 0 10px;font-size:13px;font-weight:600;letter-spacing:-.01em}
  .fld{margin-bottom:10px}
  .fld label{display:block;font-size:11.5px;color:var(--muted);margin-bottom:4px;letter-spacing:-.01em}
  .fld input{width:100%;padding:9px 11px;border-radius:10px;border:1px solid var(--line);
             background:var(--card);color:var(--txt);font:inherit;font-size:14px}
  .gpick{display:flex;flex-wrap:wrap;gap:6px}
  .gchip{font-size:12px;padding:5px 11px;border-radius:980px;border:1px solid var(--line);
         color:var(--muted);background:var(--card);cursor:pointer;letter-spacing:-.01em;user-select:none}
  .gchip.on{background:var(--blue);border-color:var(--blue);color:#fff}
  .seg{display:inline-flex;gap:2px;padding:2px;background:var(--card);border:1px solid var(--line);border-radius:10px}
  .seg button{appearance:none;background:none;border:none;font:inherit;font-size:12.5px;border-radius:7px;
              padding:5px 11px;color:var(--txt);cursor:pointer}
  .seg button.on{background:var(--blue);color:#fff}
  .prow{display:flex;gap:10px;justify-content:flex-end;margin-top:18px}
  .pbtn{appearance:none;border:none;border-radius:11px;padding:11px 18px;font:inherit;
        font-size:14px;font-weight:600;cursor:pointer;letter-spacing:-.01em}
  .pbtn.primary{background:var(--blue);color:#fff}
  .pbtn.cancel{background:var(--gray-tint);color:var(--txt)}
  .note{font-size:11.5px;color:var(--muted);margin-top:8px;letter-spacing:-.01em}
  #edit-results{max-height:52vh;overflow:auto;margin-top:6px}
  .er{display:flex;align-items:center;gap:10px;padding:10px 0;border-bottom:1px solid var(--line)}
  .er .ei{flex:1;min-width:0}
  .er .et{font-size:14px;font-weight:600;letter-spacing:-.01em;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .er .es{font-size:11.5px;color:var(--muted);font-weight:500}
  .er .estat{font-size:11.5px;color:var(--muted);letter-spacing:-.01em;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .er select{font:inherit;font-size:12.5px;padding:6px 8px;border-radius:9px;border:1px solid var(--line);background:var(--card);color:var(--txt);flex:0 0 auto}

  /* Channels: kind-aware list + collapsible add cards */
  .chlist-empty{font-size:12.5px;color:var(--muted);padding:6px 0;letter-spacing:-.01em}
  .ch .ic{width:32px;height:32px;border-radius:9px;background:var(--gray-tint);display:flex;align-items:center;justify-content:center;color:var(--muted);flex:0 0 auto}
  .ch .ic svg{width:17px;height:17px}
  .ch .nm-in{font:inherit;font-size:14px;font-weight:600;border:1px solid var(--blue);border-radius:7px;padding:3px 7px;background:var(--card);color:var(--txt);width:100%}
  .ch .sw{width:38px;height:22px;border-radius:999px;background:var(--gray-tint);position:relative;border:none;cursor:pointer;flex:0 0 auto;padding:0}
  .ch .sw::after{content:"";position:absolute;top:2px;left:2px;width:18px;height:18px;border-radius:50%;background:#fff;transition:.18s}
  .ch .sw.on{background:var(--teal)}
  .ch .sw.on::after{left:18px}
  .ch .iconbtn{background:none;border:none;color:var(--muted);cursor:pointer;padding:4px;border-radius:7px;display:inline-flex;align-items:center}
  .ch .iconbtn:hover{color:var(--txt);background:var(--gray-tint)}
  .ch .iconbtn svg{width:16px;height:16px}
  .addlabel{font-size:12.5px;color:var(--muted);margin:16px 0 8px;letter-spacing:-.01em}
  .shortlist-row{display:flex;gap:9px;align-items:flex-start;margin:16px 2px 2px;cursor:pointer;
                 font-size:12.5px;color:var(--muted);letter-spacing:-.01em;line-height:1.55}
  .shortlist-row input{margin-top:2px;accent-color:var(--blue);flex:0 0 auto}
  .shortlist-row b{color:var(--txt);font-weight:600}
  .acard{border:1px solid var(--line);border-radius:14px;margin-bottom:10px;overflow:hidden}
  .acard .ahead{display:flex;align-items:center;gap:9px;padding:12px 14px;cursor:pointer;font-size:14px;font-weight:600;letter-spacing:-.01em;user-select:none}
  .acard .ahead svg.tic{width:18px;height:18px;color:var(--muted);flex:0 0 auto}
  .acard .ahead .chev{margin-left:auto;color:var(--muted);transition:transform .2s}
  .acard.open .ahead .chev{transform:rotate(180deg)}
  .acard .abody{display:none;padding:2px 14px 14px}
  .acard.open .abody{display:block}
  .picker{margin-top:4px}
  .pk{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:8px 10px;border-radius:9px;cursor:pointer;font-size:13.5px;letter-spacing:-.01em}
  .pk:hover{background:var(--gray-tint)}
  .pk .meta{color:var(--muted);font-size:12px;flex:0 0 auto;white-space:nowrap}
  .chosen{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
  .ktag{display:inline-flex;align-items:center;gap:7px;background:rgba(18,143,134,.12);color:var(--teal);font-size:12.5px;padding:4px 10px;border-radius:980px;letter-spacing:-.01em}
  .ktag .kx{cursor:pointer;font-weight:700;opacity:.8}
  .ktag .kx:hover{opacity:1}

  /* ML panels (Train / Recommend) */
  .ml-msg{color:var(--muted);font-size:13px;letter-spacing:-.01em;padding:8px 0;line-height:1.5;white-space:pre-wrap}
  .stat{font-size:13.5px;color:var(--txt);margin:3px 0;letter-spacing:-.01em}
  .stat b{font-weight:600}
  .drv{display:flex;align-items:center;gap:9px;margin:5px 0;font-size:12px}
  .drv .nm{flex:0 0 160px;color:var(--txt);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .drv .bar{padding:0;height:9px;border-radius:6px;background:var(--teal);min-width:2px}
  .drv .bar.neg{background:var(--coral)}
  .rec{display:flex;gap:13px;padding:13px 0;border-bottom:1px solid var(--line);align-items:flex-start}
  .rec img,.rec .ph{width:56px;height:84px;flex:0 0 56px;border-radius:9px;object-fit:cover;background:var(--gray-tint)}
  .rec .ri{flex:1;min-width:0}
  .rec .rt{font-size:14.5px;font-weight:600;letter-spacing:-.01em}
  .rec .rs{font-size:11.5px;color:var(--muted);font-weight:500}
  .rec .rw{font-size:12px;color:var(--muted);margin-top:3px;letter-spacing:-.01em}
  .rec .ra{display:flex;gap:8px;margin-top:8px;flex-wrap:wrap}
  .rec .ra button,.rec .ra a{font:inherit;font-size:12px;font-weight:600;border:none;border-radius:9px;
        padding:6px 11px;cursor:pointer;text-decoration:none;letter-spacing:-.01em}
  .rec .add{background:var(--violet);color:#fff}
  .rec .dis{background:var(--gray-tint);color:var(--txt)}
  .rec .lnk{background:transparent;color:var(--blue);padding-left:2px}
  .rec .ralabel{font-size:11px;color:var(--muted);align-self:center;margin-right:2px}
  .rec .v{color:#fff}
  .rec .v.like{background:var(--teal)}
  .rec .v.meh{background:var(--amber);color:#241a06}
  .rec .v.dislike{background:var(--coral)}
  #rec-refresh{font-size:12.5px;padding:8px 14px}
  .tip{display:inline-flex;align-items:center;justify-content:center;width:16px;height:16px;border-radius:50%;
       background:var(--gray-tint);color:var(--muted);font-size:10px;font-weight:700;font-style:normal;
       cursor:help;position:relative;margin-left:6px;user-select:none;flex:0 0 auto;vertical-align:middle}
  .tip::after{content:attr(data-tip);position:absolute;left:50%;bottom:150%;transform:translateX(-50%);
       background:var(--txt);color:var(--bg);font-size:11.5px;font-weight:500;line-height:1.45;padding:8px 10px;
       border-radius:9px;width:230px;max-width:62vw;opacity:0;pointer-events:none;transition:opacity .12s ease;
       z-index:60;box-shadow:0 10px 28px rgba(0,0,0,.35);text-align:left;letter-spacing:-.01em}
  .tip:hover::after,.tip.show::after{opacity:1}
  .tip::after{white-space:pre-line}
  .tip.edge::after{left:0;transform:none;width:300px}
  .tip.below::after{bottom:auto;top:150%}

  /* Flip card: rater on the front, recommender on the back */
  .flip-wrap{position:relative;perspective:2200px;min-height:560px;transition:height .45s cubic-bezier(.4,0,.2,1)}
  .flip{position:relative;width:100%;height:100%;transition:transform .72s cubic-bezier(.45,.05,.2,1);transform-style:preserve-3d}
  .flip.flipped{transform:rotateY(180deg)}
  .face{position:absolute;top:0;left:0;width:100%;backface-visibility:hidden;-webkit-backface-visibility:hidden}
  .face.back{transform:rotateY(180deg)}
  .flipbtn{appearance:none;border:none;border-radius:980px;padding:8px 15px;font:inherit;font-size:12.5px;
           font-weight:600;color:#fff;background:var(--violet);cursor:pointer;display:inline-flex;align-items:center;
           gap:7px;letter-spacing:-.01em;white-space:nowrap;box-shadow:0 6px 16px -9px rgba(0,0,0,.7);
           transition:filter .15s ease, transform .06s ease}
  .flipbtn.teal{background:var(--teal)}
  .flipbtn:hover{filter:brightness(1.07)}
  .flipbtn:active{transform:translateY(1px)}

  /* profile dropdown in the recommender */
  .prof-select{font:inherit;font-size:12.5px;font-weight:560;padding:6px 26px 6px 12px;border-radius:980px;
       border:1px solid var(--line);color:var(--txt);cursor:pointer;-webkit-appearance:none;appearance:none;
       letter-spacing:-.01em;background:var(--card) url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='10' height='10' viewBox='0 0 24 24' fill='none' stroke='%23999' stroke-width='3' stroke-linecap='round'><path d='M6 9l6 6 6-6'/></svg>") no-repeat right 10px center}

  /* provider picker + friends list */
  .prov-grid{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px}
  .prov{display:flex;align-items:center;gap:7px;border:1px solid var(--line);border-radius:980px;
        padding:5px 13px 5px 6px;cursor:pointer;background:var(--card);user-select:none;font-size:12.5px;
        letter-spacing:-.01em;color:var(--txt)}
  .prov img{width:22px;height:22px;border-radius:6px;object-fit:cover;background:var(--gray-tint);flex:0 0 auto}
  .prov.on{background:var(--blue);border-color:var(--blue);color:#fff}
  .friend-row{display:flex;align-items:center;gap:10px;padding:10px 0;border-bottom:1px solid var(--line)}
  .friend-row .fn{flex:1;min-width:0;font-size:14px;font-weight:600;letter-spacing:-.01em;
        white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .share-sec{border-top:1px solid var(--line);margin-top:18px;padding-top:16px}
  .share-sec h3,.share-first h3{margin:0 0 5px;font-size:14px;font-weight:600;letter-spacing:-.01em}
  .filebtn{position:relative;overflow:hidden;display:inline-block}
  .filebtn input{position:absolute;inset:0;opacity:0;cursor:pointer;font-size:0}
  .friend-row .fc{font-size:11.5px;color:var(--muted);flex:0 0 auto}

  @media(max-width:680px){
    .page{flex-direction:column;gap:14px}
    .rail{flex-direction:row;position:static;width:100%;justify-content:center;gap:6px;flex:none}
    .rail .line{width:34px;height:2px}
    .step .lbl{display:none}
  }
  @media(max-width:790px){
    .topline{flex-wrap:wrap}
  }
  @media(max-width:620px){
    .row{flex-direction:column;height:auto}
    .poster{width:100%;height:auto;flex:none;max-width:260px;margin:0 auto}
    .overview{flex:none}
    .rate-row{grid-template-columns:1fr}
    .second-row{grid-template-columns:1fr}
  }

  /* First-run onboarding */
  #onb-overlay .panel{max-width:440px}
  .onb-top{display:flex;align-items:center;justify-content:space-between;margin-bottom:20px}
  .odots{display:flex;gap:6px}
  .odot{width:7px;height:7px;border-radius:50%;background:var(--gray-tint)}
  .odot.on{background:var(--teal)}
  .onb-count{font-size:12px;color:var(--muted)}
  .onb-step{display:none}
  .onb-step.on{display:block}
  .onb-ic{color:var(--teal);display:block;margin-bottom:4px}
  .onb-ic svg{width:28px;height:28px}
  .onb-h{font-size:20px;font-weight:600;letter-spacing:-.02em;margin:6px 0 8px}
  .onb-p{font-size:14px;color:var(--muted);line-height:1.6;margin:0 0 12px}
  .onb-field{width:100%;padding:11px 12px;border-radius:10px;border:1px solid var(--line);background:var(--card);color:var(--txt);font:inherit;font-size:14px}
  .onb-row{display:flex;justify-content:space-between;align-items:center;gap:10px;margin-top:20px}
  .onb-err{font-size:12px;color:var(--coral);margin-top:8px;min-height:15px;letter-spacing:-.01em}
  .onb-note{font-size:12px;color:var(--muted);margin-top:10px;line-height:1.5}
  .onb-picked{font-size:12.5px;color:var(--teal);margin-top:8px;min-height:15px;letter-spacing:-.01em}
  .onb-tip{font-size:13px;color:var(--txt);background:var(--gray-tint);padding:10px 12px;border-radius:10px;line-height:1.55;margin:4px 0 18px}
  .onb-verd{display:flex;align-items:center;gap:9px;padding:6px 0;font-size:13.5px;letter-spacing:-.01em}
  .onb-verd .vd{width:9px;height:9px;border-radius:50%;flex:0 0 auto}
  .onb-verd b{font-weight:600}
  .onb-skip{background:none;border:none;color:var(--muted);font:inherit;font-size:12.5px;cursor:pointer;text-decoration:underline;padding:0;letter-spacing:-.01em}
  .pbtn:disabled{opacity:.45;cursor:default}

  /* Watchlist bottom sheet */
  #wl-overlay{align-items:flex-end;justify-content:center;padding:0}
  .wl-sheet{width:100%;max-width:860px;background:var(--card);border:1px solid var(--line);border-bottom:none;
            border-radius:22px 22px 0 0;box-shadow:var(--shadow);height:86vh;display:flex;flex-direction:column;
            transform:translateY(102%);will-change:transform;transition:transform .38s cubic-bezier(.4,0,.6,1)}
  .overlay.open>.wl-sheet{transform:none;transition:transform .52s cubic-bezier(.32,.72,0,1)}
  .wl-grip{width:38px;height:5px;border-radius:999px;background:var(--line);margin:10px auto 4px;cursor:pointer;flex:0 0 auto}
  .wl-head{display:flex;align-items:center;justify-content:space-between;padding:4px 22px 12px;flex:0 0 auto}
  .wl-head h2{font-size:19px;font-weight:600;letter-spacing:-.02em;margin:0;display:flex;align-items:center;gap:10px}
  .wl-tools{display:flex;align-items:center;gap:8px}
  .wl-search{position:relative;display:block}
  .wl-search svg{position:absolute;left:10px;top:50%;width:13px;height:13px;margin-top:-6.5px;color:var(--muted);pointer-events:none}
  .wl-search input{width:150px;padding:6px 10px 6px 29px;border:none;border-radius:980px;background:var(--gray-tint);color:var(--txt);
            font:inherit;font-size:12.5px;letter-spacing:-.01em;-webkit-appearance:none;appearance:none;outline:none;transition:width .25s ease}
  .wl-search input:focus{width:210px}
  .wl-search input::-webkit-search-cancel-button{-webkit-appearance:none;appearance:none}
  .wl-tabs{margin:0 22px 11px;flex:0 0 auto;overflow-x:auto;scrollbar-width:none}
  .wl-tabs::-webkit-scrollbar{display:none}
  .wl-tabs .seg{display:flex;min-width:max-content}
  .wl-tabs .seg button{flex:1 1 auto;padding:6px 10px}
  .wl-list{overflow-y:auto;padding:2px 18px 22px;flex:1 1 auto;min-height:0;transition:opacity .16s ease}
  .wl-list.swap{opacity:0}
  img.wl-thumb{opacity:0;transition:opacity .3s ease}
  img.wl-thumb.in{opacity:1}
  .wl-item{display:flex;gap:13px;padding:13px 2px;border-bottom:1px solid var(--line)}
  .wl-thumb{width:48px;height:72px;border-radius:9px;background:var(--gray-tint);flex:0 0 auto;object-fit:cover;
            display:flex;align-items:center;justify-content:center;color:var(--muted)}
  .wl-thumb svg{width:18px;height:18px}
  .wl-info{flex:1;min-width:0}
  .wl-row1{display:flex;align-items:flex-start;justify-content:space-between;gap:8px}
  .wl-desc{font-size:12.5px;color:var(--muted);letter-spacing:-.01em;line-height:1.5;margin:0 22px 8px;flex:0 0 auto}
  .wl-t{font-size:15px;font-weight:600;letter-spacing:-.01em;min-width:0;color:inherit;text-decoration:none}
  .wl-t:hover{text-decoration:underline;text-decoration-thickness:1px;text-underline-offset:3px}
  .wl-t .yr{color:var(--muted);font-weight:400}
  .wl-ic{display:flex;gap:2px;flex:0 0 auto}
  .wl-ic button{background:none;border:none;color:var(--muted);cursor:pointer;padding:5px;border-radius:8px;display:inline-flex;text-decoration:none}
  .wl-ic button:hover{color:var(--txt);background:var(--gray-tint)}
  .wl-ic svg{width:16px;height:16px}
  .wl-g{font-size:12.5px;color:var(--muted);margin:2px 0 9px;letter-spacing:-.01em}
  .wl-watch,.wl-done{display:flex;align-items:center;gap:7px;flex-wrap:wrap;min-height:24px}
  .wl-done{display:none;font-size:12.5px;color:var(--muted);letter-spacing:-.01em}
  .wl-undo{appearance:none;border:none;background:var(--gray-tint);color:var(--blue);font:inherit;font-size:12px;
           font-weight:600;line-height:1;padding:6px 13px;border-radius:980px;cursor:pointer}
  .wl-undo:hover{filter:brightness(1.05)}
  .wl-msg{font-size:12px;color:var(--coral);letter-spacing:-.01em}
  /* a row you've acted on: greyed out, still there, one click from coming back */
  .wl-item.done .wl-thumb,.wl-item.done img.wl-thumb.in,.wl-item.done .wl-t,.wl-item.done .wl-g{opacity:.4;filter:grayscale(1)}
  .wl-item .wl-thumb,.wl-item .wl-t,.wl-item .wl-g{transition:opacity .2s ease}
  .wl-item.done .wl-watch{display:none}
  .wl-item.done .wl-ic{visibility:hidden}
  .wl-item.done .wl-done{display:flex}
  .wl-watch .lbl{font-size:11.5px;color:var(--muted)}
  .wl-vb{background:transparent;font-size:12px;padding:4px 11px;border-radius:980px;cursor:pointer;border:1px solid currentColor;line-height:1;font-family:inherit}
  .wl-vb.like{color:var(--teal)}
  .wl-vb.meh{color:var(--amber)}
  .wl-vb.dis{color:var(--coral)}
  .wl-vb.watch{color:var(--violet)}
  .wl-empty{padding:46px 16px;text-align:center;color:var(--muted);font-size:14px;line-height:1.65}

  /* Model panel: data -> weights -> train -> results */
  .mstage{font-size:12px;color:var(--muted);margin:14px 0 8px;letter-spacing:-.01em}
  .mstage-row{display:flex;justify-content:space-between;align-items:baseline}
  .mreset{background:none;border:none;color:var(--blue);font:inherit;font-size:12px;cursor:pointer;padding:0}
  .mflow{text-align:center;color:var(--muted);font-size:14px;margin:6px 0;opacity:.55}
  .mchips{display:flex;gap:8px;flex-wrap:wrap}
  .mchip{background:var(--gray-tint);border-radius:10px;padding:7px 11px;font-size:12.5px;display:flex;align-items:center;gap:7px;letter-spacing:-.01em}
  .mchip b{font-weight:600}
  .wdot{width:9px;height:9px;border-radius:50%;flex:0 0 auto}
  .mnote{font-size:11.5px;color:var(--muted);margin-top:8px;letter-spacing:-.01em;line-height:1.5}
  .mnote b{color:var(--txt);font-weight:600}
  /* About: updates */
  .upd{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:0 0 16px}
  .upd .upd-msg{flex:1 1 100%;font-size:12.5px;color:var(--muted);letter-spacing:-.01em;line-height:1.55}
  .upd .upd-msg:empty{display:none}
  .upd .upd-msg b{color:var(--txt);font-weight:600}
  .upd .upd-msg code{background:var(--gray-tint);padding:1px 6px;border-radius:5px;color:var(--txt)}
  .upd-bar{flex:1 1 100%;height:6px;border-radius:999px;background:var(--gray-tint);overflow:hidden}
  .upd-bar i{display:block;height:100%;width:0;border-radius:999px;background:var(--blue);transition:width .3s linear}
  .wgrp{font-size:12px;font-weight:600;margin:12px 0 4px;letter-spacing:-.01em}
  .wgrp.toward{color:var(--teal)}
  .wgrp.away{color:var(--coral)}
  .wrow{display:flex;align-items:center;gap:10px;margin:7px 0}
  .wrow .wnm{width:96px;flex:0 0 auto;font-size:13px;letter-spacing:-.01em}
  .wrow input[type=range]{flex:1;accent-color:var(--violet)}
  .wrow .wv{width:40px;text-align:right;font-size:13px;font-weight:600}
  .mwarn{font-size:12px;color:var(--coral);margin-top:8px;min-height:14px;letter-spacing:-.01em}
  .mseg{display:flex;width:100%}
  .mseg button{flex:1}
  .primarybtn:disabled{opacity:.45;cursor:default}

  /* Movie night: the lights go down and a projector takes the card's place */
  .topline{display:flex;justify-content:space-between;align-items:center;gap:12px;margin:0 0 10px;padding:0 8px}
  .tl-left{display:flex;align-items:center;gap:8px;min-width:0}
  .tl-icons{display:flex;align-items:center;gap:8px}
  .icbtn{appearance:none;border:none;background:var(--gray-tint);color:var(--txt);width:29px;height:29px;border-radius:50%;padding:0;
         display:inline-flex;align-items:center;justify-content:center;cursor:pointer;flex:0 0 auto}
  .icbtn:hover{filter:brightness(1.05)}
  .icbtn svg{width:15px;height:15px}
  .ghost.on{background:var(--blue);color:#fff}
  .nightctl{display:flex;align-items:center;gap:8px;flex:0 0 auto}
  .nlabel{font-size:12.5px;color:var(--muted);letter-spacing:-.01em}
  .lswitch{appearance:none;width:46px;height:26px;border-radius:980px;border:1px solid var(--line);
           background:var(--gray-tint);position:relative;cursor:pointer;padding:0;transition:background .3s ease}
  .lswitch .knob{position:absolute;top:2.5px;left:3px;width:19px;height:19px;border-radius:50%;
           background:#fff;box-shadow:0 1px 4px rgba(0,0,0,.35);transition:left .3s cubic-bezier(.4,0,.2,1)}
  .lswitch.on{background:var(--violet);border-color:var(--violet)}
  .lswitch.on .knob{left:23px}
  body.night{background:#0b0b0d}
  body.night::after{content:'';position:fixed;inset:0;z-index:1;pointer-events:none;
           background:radial-gradient(ellipse at 50% 28%, transparent 35%, rgba(0,0,0,.6) 100%)}
  body.night .bar{opacity:.3}
  .tl-left{transition:opacity .5s ease}
  body.night .tl-left{opacity:0;pointer-events:none}
  body.night .nlabel{color:#b9b5aa}
  body.night .nightctl .ghost:not(.on),body.night .nightctl .icbtn{background:#26262b;color:#d8d4c9}
  body.night .nightctl{position:relative;z-index:2}
  .night-wrap{position:relative;z-index:2}
  .screen-frame{background:#141416;border:1px solid #29292e;border-radius:26px;padding:30px;
           box-shadow:0 40px 90px -30px rgba(0,0,0,.9)}
  .screen{position:relative;border-radius:14px;min-height:470px;overflow:hidden;display:flex;
           align-items:center;justify-content:center;background:
           radial-gradient(ellipse at 50% -12%, rgba(255,255,248,.5), transparent 55%),
           linear-gradient(180deg,#f1eee4,#d9d5c7)}
  .screen .grain{position:absolute;inset:-75%;z-index:3;pointer-events:none;opacity:.09;
           background:url('data:image/svg+xml;utf8,<svg xmlns="http://www.w3.org/2000/svg" width="240" height="240"><filter id="n"><feTurbulence type="fractalNoise" baseFrequency="0.85" numOctaves="2" stitchTiles="stitch"/></filter><rect width="100%" height="100%" filter="url(%23n)"/></svg>');
           animation:grain .85s steps(5) infinite}
  @keyframes grain{0%{transform:translate(0,0)}20%{transform:translate(-2%,1.6%)}40%{transform:translate(1.4%,-2.2%)}
           60%{transform:translate(-1.8%,-1%)}80%{transform:translate(2.2%,1.2%)}100%{transform:translate(0,0)}}
  .proj{position:relative;z-index:2;text-align:center;color:#272219;padding:30px 26px;max-width:600px}
  .proj.roll{animation:flick 1.05s linear}
  @keyframes flick{0%{opacity:0;filter:brightness(2.6) contrast(.55)}7%{opacity:.85}11%{opacity:.15}
           17%{opacity:.95;filter:brightness(1.7) contrast(.8)}24%{opacity:.45}33%{opacity:1;filter:brightness(1.2)}
           52%{filter:brightness(.96)}70%{filter:brightness(1.04)}100%{opacity:1;filter:none}}
  .proj .pp{width:190px;border-radius:10px;box-shadow:0 18px 44px rgba(0,0,0,.38);margin:0 auto 16px;display:block}
  .proj .pp-ph{width:190px;height:285px;border-radius:10px;background:rgba(60,50,30,.14);margin:0 auto 16px;
           display:flex;align-items:center;justify-content:center;color:rgba(60,50,30,.4)}
  .proj .pp-ph svg{width:34px;height:34px}
  .proj h1{font-size:27px;font-weight:600;letter-spacing:-.02em;margin:0 0 6px;line-height:1.12}
  .proj h1 .yr{font-weight:400;opacity:.55}
  .proj .pmeta{font-size:13.5px;opacity:.65;margin-bottom:10px;letter-spacing:-.01em}
  .proj .ptier{font-size:13px;font-weight:600;margin-bottom:4px;letter-spacing:-.01em}
  .proj .pscores{font-size:12px;color:rgba(39,34,25,.65);letter-spacing:-.01em}
  .proj .pidle{font-size:15px;opacity:.55;line-height:1.7;max-width:380px;margin:0 auto}
  .proj a{color:inherit}
  .night-panel{margin-top:14px;background:#141416;border:1px solid #29292e;border-radius:18px;
           padding:15px 18px;color:#d8d4c9}
  .np-row{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:12px}
  .np-lbl{font-size:12px;color:#8d897f;letter-spacing:-.01em;margin-right:2px}
  .npf{appearance:none;font:inherit;font-size:12.5px;letter-spacing:-.01em;cursor:pointer;border-radius:980px;
           padding:5px 13px;border:1px solid #34343b;background:#1d1d21;color:#cfccc2}
  .npf.on{background:var(--blue);border-color:var(--blue);color:#fff}
  .npf.you{cursor:default;background:#2a2a30;color:#efece2}
  .night-panel .ghost{background:#26262b;color:#d8d4c9}
  .np-actions{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
  .night-panel .note{color:#8d897f}
  .night-panel .tip{background:#34343b;color:#cfccc2}
  .night-wrap .tip::after{background:#efece2;color:#1d1d1f}
  .npx{margin-left:7px;opacity:.45;font-size:13px;line-height:1;display:inline-block}
  .npf:hover .npx{opacity:.9}
  .npx.arm{opacity:1;color:var(--coral);font-size:11px;font-weight:600}
  .night-panel .seg{background:#1d1d21;border-color:#34343b}
  .night-panel .seg button{color:#cfccc2}
  .night-panel .seg button.on{color:#fff}
  .proj .pwhy{font-size:12px;opacity:.55;letter-spacing:-.01em;margin-top:3px}
  .proj .pscores + .pwhy{margin-top:9px}

  /* Phones (kept last, so it wins over the rules above) */
  @media(max-width:620px){
    body{overflow-x:clip}                      /* hidden tooltips must not widen the page */
    .topline{gap:8px;justify-content:flex-start;padding:0}
    .nightctl{display:contents}                /* its buttons flow on after the ones on the left */
    .nlabel{margin-left:auto}
    body.night .nightctl>*{position:relative;z-index:2}
    .wl-search input,.wl-search input:focus{width:130px}
    .wl-tabs .seg button{flex:0 0 auto}
  }
</style></head>
<body>
  <div class="page">
    <div class="topline">
      <div class="tl-left">
        <button class="ghost" id="open-lists" title="The films you liked, saved, and more">My lists</button>
        <div class="tl-icons">
          <button class="icbtn" id="open-edit" title="Find a movie and add it to a list" aria-label="Find a movie"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round"><circle cx="10.5" cy="10.5" r="6.5"/><path d="M15.5 15.5 21 21"/></svg></button>
          <button class="icbtn" id="open-export" title="Share your taste, or add a friend's" aria-label="Share with friends"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M12 15V3.5"/><path d="M8 7l4-4 4 4"/><path d="M8 11H6a1.5 1.5 0 0 0-1.5 1.5v7A1.5 1.5 0 0 0 6 21h12a1.5 1.5 0 0 0 1.5-1.5v-7A1.5 1.5 0 0 0 18 11h-2"/></svg></button>
        </div>
      </div>
      <div class="nightctl"><button class="ghost" id="open-providers" title="Show only films you can stream">Where you watch</button><button class="ghost" id="about-btn">About</button><button class="icbtn" id="pair-btn" title="Use Tastebuds on your phone or tablet" aria-label="Pair a phone" hidden><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><rect x="6.5" y="2.5" width="11" height="19" rx="2.6"/><path d="M11 18.3h2"/></svg></button><span class="nlabel">Movie night</span><button class="lswitch" id="night-switch" aria-label="Toggle movie night" title="Movie night: one film for you and your buddies"><span class="knob"></span></button></div>
    </div>
    <div class="flip-wrap" id="flipwrap">
     <div class="flip" id="flip">

      <div class="face front" id="face-front">
      <div class="win" id="win-rate">
        <div class="win-head">
          <div class="hd-left">
            <span class="wnum">1</span>
            <div class="win-title">Rate Movies</div>
            <button class="ghost" id="open-settings">Channels</button>
          </div>
          <button class="flipbtn" id="to-rec">Get recommendations<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M13 5l7 7-7 7"/><path d="M20 12H4"/></svg></button>
        </div>
        <div id="card"><div class="msg">Loading.</div></div>
        <div class="cardfoot"><span class="tip edge" id="verdict-tip-rate">i</span><span class="foot-msg" id="rate-msg" role="status"></span><button class="undo" id="undo"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-2px;margin-right:5px"><path d="M9 14 4 9l5-5"/><path d="M4 9h11a5 5 0 0 1 0 10h-2"/></svg>Undo last action</button></div>
      </div>
      </div>

      <div class="face back" id="face-back">
      <div class="win" id="win-rec">
        <div class="win-head">
          <div class="hd-left">
            <span class="wnum">2</span><div class="win-title">Recommendations</div>
            <span class="win-sub">from</span>
            <select class="prof-select" id="profile-select"><option value="you">Your taste</option></select>
            <span class="win-sub" id="using-label">using</span>
            <button class="ghost" id="open-model">Model</button>
          </div>
          <button class="flipbtn teal" id="to-rate"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M11 5l-7 7 7 7"/><path d="M4 12h16"/></svg>Rate movies</button>
        </div>
        <div class="explore-row">
          <div class="seg" id="explore-seg">
            <button data-x="0">Safe</button>
            <button data-x="0.45" class="on">Balanced</button>
            <button data-x="0.85">Exploratory</button>
          </div>
          <span class="tip below" data-tip="Safe: the films you're most likely to enjoy.&#10;&#10;Balanced: mostly safe choices, with some variety.&#10;&#10;Exploratory: takes more chances, so expect some surprises.">i</span>
          <span class="win-sub" id="rec-meta"></span>
        </div>
        <div id="rec-body"></div>
        <div class="cardfoot"><span class="tip edge" id="verdict-tip-rec">i</span><span class="foot-msg" id="rec-msg" role="status"></span><button class="undo" id="rec-undo"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-2px;margin-right:5px"><path d="M9 14 4 9l5-5"/><path d="M4 9h11a5 5 0 0 1 0 10h-2"/></svg>Undo last action</button></div>
        <div class="rec-foot"><button class="refresh-btn" id="do-recs"><svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><path d="M21 3v5h-5"/></svg>Next recommendation</button></div>
      </div>
      </div>

     </div>
    </div>

    <div class="night-wrap" id="night-wrap" hidden>
      <div class="screen-frame">
        <div class="screen">
          <div class="proj" id="proj"></div>
          <div class="grain"></div>
        </div>
      </div>
      <div class="night-panel">
        <div class="np-row" id="night-party"></div>
        <div class="np-row">
          <span class="np-lbl">How to decide:</span>
          <div class="seg" id="night-combine">
            <button data-c="least_misery" class="on">Nobody suffers</button>
            <button data-c="average">Crowd pleaser</button>
            <button data-c="avg_no_misery">Best of both</button>
          </div>
          <span class="tip" data-tip="What matters most when you don't all like the same films?&#10;&#10;Nobody suffers: avoids films that anyone here would dislike.&#10;&#10;Crowd pleaser: picks the film with the most excitement overall, even if one person isn't keen.&#10;&#10;Best of both: picks the crowd favorite, but keeps films that someone would really dislike for last.&#10;&#10;A film that's on someone's watchlist gets a head start.">i</span>
        </div>
        <div class="np-actions">
          <button class="primarybtn" id="night-pick">Start the projector</button>
          <span class="note" id="night-note"></span>
        </div>
      </div>
    </div>
  </div>

  <div id="dim"></div>

  <div class="overlay" id="overlay">
    <div class="panel" id="panel">
      <div class="phead"><h2>Channels</h2><button class="x" id="close-settings">&times;</button></div>
      <p class="desc">Channels decide which films Tastebuds shows you. Add as many as you like, and switch them on or off at any time.</p>
      <div id="ch-list"></div>
      <div class="addlabel">Add a channel</div>
      <div id="add-cards">

        <div class="acard" id="card-genre">
          <div class="ahead"><svg class="tic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="7" height="7" rx="1.4"/><rect x="14" y="3" width="7" height="7" rx="1.4"/><rect x="14" y="14" width="7" height="7" rx="1.4"/><rect x="3" y="14" width="7" height="7" rx="1.4"/></svg>Genre<svg class="chev" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M6 9l6 6 6-6"/></svg></div>
          <div class="abody">
            <div class="fld"><label>Name (optional)</label><input id="g-name" placeholder="e.g. Quirky comedies"></div>
            <div class="fld"><label>Genres</label><div class="gpick" id="g-genres"></div></div>
            <div class="fld"><label>Style</label><div class="seg" id="g-style"><button data-s="popular" class="on">Popular</button><button data-s="acclaimed">Acclaimed</button><button data-s="gems">Hidden gems</button></div></div>
            <button class="pbtn primary" id="g-add" style="width:100%">Add channel</button>
            <div class="note" id="g-note"></div>
          </div>
        </div>

        <div class="acard" id="card-movie">
          <div class="ahead"><svg class="tic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="4" width="18" height="16" rx="2.4"/><path d="M3 9.5h18M8.5 4v16"/></svg>More like a movie<svg class="chev" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M6 9l6 6 6-6"/></svg></div>
          <div class="abody">
            <div class="fld"><label>Search a film you love</label><input id="m-q" placeholder="e.g. Aftersun" autocomplete="off"></div>
            <div class="picker" id="m-res"></div>
          </div>
        </div>

        <div class="acard" id="card-person">
          <div class="ahead"><svg class="tic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="8.5" r="3.7"/><path d="M5 20c0-3.6 3.2-5.5 7-5.5s7 1.9 7 5.5"/></svg>Films by a person<svg class="chev" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M6 9l6 6 6-6"/></svg></div>
          <div class="abody">
            <div class="fld"><label>Search a director or actor <span style="color:var(--muted)">— cast or crew</span></label><input id="p-q" placeholder="e.g. Greta Gerwig" autocomplete="off"></div>
            <div class="picker" id="p-res"></div>
          </div>
        </div>

        <div class="acard" id="card-festival">
          <div class="ahead"><svg class="tic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="9" r="5.5"/><path d="M8.6 13.5 7 21l5-2.6L17 21l-1.6-7.5"/></svg>Festival or award<svg class="chev" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M6 9l6 6 6-6"/></svg></div>
          <div class="abody">
            <div class="fld"><label>Choose one, or search for another</label><div class="gpick" id="f-quick"></div></div>
            <div class="fld"><input id="f-q" placeholder="e.g. Sundance, Viennale, Golden Globe Awards" autocomplete="off" aria-label="Search festivals and awards"></div>
            <div class="picker" id="f-res"></div>
            <div class="note" id="f-note" role="status" style="margin:0 0 10px"></div>
            <div id="f-picked" hidden>
              <div class="fld"><label>Films that were</label><div class="seg" id="f-level"><button data-v="shown" class="on">Shown</button><button data-v="nominated">Nominated</button><button data-v="won">Awarded</button></div></div>
              <button class="pbtn primary" id="f-add" style="width:100%">Add channel</button>
            </div>
            <div class="note">Festival information comes from <a class="link" style="font-size:inherit" href="https://www.wikidata.org" target="_blank" rel="noopener">Wikidata</a>, which is written by volunteers. Some films may be missing.</div>
          </div>
        </div>

        <div class="acard" id="card-keyword">
          <div class="ahead"><svg class="tic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M20.6 13.4 12.8 21.2a1.8 1.8 0 0 1-2.6 0L3 14V4h10l7.6 7.4a1.8 1.8 0 0 1 0 2z"/><circle cx="7.5" cy="7.5" r="1.4"/></svg>Keyword<svg class="chev" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M6 9l6 6 6-6"/></svg></div>
          <div class="abody">
            <div class="fld"><label>Name (optional)</label><input id="k-name" placeholder="e.g. Coming-of-age"></div>
            <div class="fld"><label>Find a tag <span style="color:var(--muted)">— with its film count</span></label><input id="k-q" placeholder="e.g. coming of age" autocomplete="off"></div>
            <div class="picker" id="k-res"></div>
            <div class="chosen" id="k-chosen"></div>
            <div class="fld" style="margin-top:10px"><label>Match</label><div class="seg" id="k-match"><button data-m="any" class="on">Any of these</button><button data-m="all">All of these</button></div></div>
            <div class="fld"><label>Style</label><div class="seg" id="k-style"><button data-s="popular" class="on">Popular</button><button data-s="acclaimed">Acclaimed</button><button data-s="gems">Hidden gems</button></div></div>
            <button class="pbtn primary" id="k-add" style="width:100%">Add channel</button>
            <div class="note" id="k-note"></div>
          </div>
        </div>

      <label class="shortlist-row"><input type="checkbox" id="show-shortlist">
        <span>Show films I marked <b>Not seen</b> again, in case I've watched them since.</span></label>

      </div>
      <div class="prow">
        <button class="pbtn cancel" id="ch-cancel">Cancel</button>
        <button class="pbtn primary" id="ch-save">Save &amp; close</button>
      </div>
    </div>
  </div>

  <div class="overlay" id="edit-overlay">
    <div class="panel" id="edit-panel">
      <div class="phead"><h2>Find a movie</h2><button class="x" id="close-edit">&times;</button></div>
      <p class="desc">Search for any film to add it to one of your lists, or to change a rating you gave before.</p>
      <div class="fld"><input id="edit-q" placeholder="Search by title…" autocomplete="off"></div>
      <div id="edit-results"></div>
    </div>
  </div>

  <div class="overlay" id="model-overlay">
    <div class="panel" id="model-panel">
      <div class="phead"><h2>Model</h2><button class="x" id="close-model">&times;</button></div>
      <p class="desc">Your model is what Tastebuds has learned about your taste. It keeps itself up to date as you rate films. Here you can adjust it and see how well it works.</p>

      <div class="mstage">1 &middot; What it learns from</div>
      <div class="mchips" id="model-data"></div>
      <div class="mnote">Not seen and Watchlist don't count, because you haven't watched those films yet.</div>

      <div class="mflow">&#8595;</div>

      <div class="mstage-row"><div class="mstage" style="margin-bottom:0">2 &middot; How much each rating counts</div><button class="mreset" id="w-reset">Reset</button></div>
      <div class="wgrp toward">Suggest more films like these</div>
      <div class="wrow"><span class="wdot" style="background:var(--teal)"></span><span class="wnm">Liked</span><input type="range" id="w-like" min="0" max="2" step="0.1"><span class="wv" id="wv-like"></span></div>
      <div class="wgrp away">Suggest fewer films like these</div>
      <div class="wrow"><span class="wdot" style="background:var(--amber)"></span><span class="wnm">Indifferent</span><input type="range" id="w-meh" min="0" max="2" step="0.1"><span class="wv" id="wv-meh"></span></div>
      <div class="wrow"><span class="wdot" style="background:var(--coral)"></span><span class="wnm">Disliked</span><input type="range" id="w-dis" min="0" max="2" step="0.1"><span class="wv" id="wv-dis"></span></div>
      <div class="wrow"><span class="wdot" style="background:var(--graphite)"></span><span class="wnm">Not interested</span><input type="range" id="w-ni" min="0" max="2" step="0.1"><span class="wv" id="wv-ni"></span></div>
      <div class="mnote">&times;1.0 is full strength, &times;2.0 counts double, and &times;0 ignores those films. Changes apply when you press Train.</div>
      <div class="mwarn" id="w-warn"></div>

      <div class="mflow">&#8595;</div>

      <div class="mstage">3 &middot; How it picks films</div>
      <div class="seg mseg" id="model-pref">
        <button data-p="auto" class="on">Auto</button>
        <button data-p="similarity">Similarity</button>
        <button data-p="linear">Linear</button>
        <button data-p="fm">FM</button>
      </div>
      <div class="mnote"><b>Auto</b> tests Linear and FM on your own ratings and uses the better one. Best for most people.<br>
        <b>Similarity</b> suggests films like the ones you liked.<br>
        <b>Linear</b> learns which genres, people, and themes you enjoy, one by one.<br>
        <b>FM</b> also learns combinations, such as English-language and Animation together.</div>

      <div class="mflow">&#8595;</div>

      <div class="mstage">4 &middot; Train</div>
      <button class="primarybtn" id="do-train" style="width:100%">Train model</button>

      <div class="mflow">&#8595;</div>

      <div class="mstage">5 &middot; How well it works</div>
      <div id="train-out"><div class="ml-msg">Press <b>Train model</b> to see how well Tastebuds knows your taste.</div></div>
    </div>
  </div>

  <div class="overlay" id="export-overlay">
    <div class="panel" id="export-panel" style="max-width:480px">
      <div class="phead"><h2>Share with friends</h2><button class="x" id="close-export">&times;</button></div>
      <p class="desc">Swap taste files with a friend. Then you can get ideas from each other's favorites, and plan a <b>Movie night</b> together.</p>
      <div class="share-first">
        <h3>Share your taste</h3>
        <p class="desc">Save a small file and send it to your friend. It contains your lists and what Tastebuds has learned about your taste.</p>
        <div class="fld"><label>Your name (optional, shown to your friend)</label><input id="share-name" placeholder="e.g. Vlad" autocomplete="off"></div>
        <button class="pbtn primary" id="do-export">Save my taste file</button>
        <div class="note" id="export-note" role="status"></div>
      </div>
      <div class="share-sec">
        <h3>Add a friend</h3>
        <p class="desc">Choose the file your friend sent you. It ends in .json.</p>
        <label class="pbtn cancel filebtn">Choose a file<input type="file" id="friend-file" accept=".json,application/json" aria-label="Choose your friend's file"></label>
        <div class="note" id="friend-import-note" role="status"></div>
        <div id="friends-list" style="margin-top:6px"></div>
      </div>
    </div>
  </div>

  <div class="overlay" id="providers-overlay">
    <div class="panel" id="providers-panel">
      <div class="phead"><h2>Where you watch</h2><button class="x" id="close-providers">&times;</button></div>
      <p class="desc">Choose your country and the streaming services you have. Tastebuds then shows only films you can stream there, in Rate Movies, Recommendations, and Movie night. Your own lists always show everything.</p>
      <div class="fld" style="max-width:240px"><label>Country (2-letter code)</label><input id="prov-region" placeholder="e.g. AT, US, GB" autocomplete="off" maxlength="2" style="text-transform:uppercase"></div>
      <div class="note" id="prov-note">Enter a country code to load its services.</div>
      <div class="prov-grid" id="prov-grid"></div>
      <div class="prow">
        <button class="pbtn cancel" id="prov-clear">Turn off filter</button>
        <button class="pbtn primary" id="prov-save">Save &amp; close</button>
      </div>
    </div>
  </div>

  <div class="overlay" id="onb-overlay">
    <div class="panel" id="onb-panel">
      <div class="onb-top">
        <div class="odots" id="onb-dots"></div>
        <span class="onb-count" id="onb-count"></span>
      </div>

      <div class="onb-step" id="onb-welcome">
        <span class="onb-ic"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="4" width="18" height="16" rx="2.4"/><path d="M3 9.5h18M8.5 4v16"/></svg></span>
        <div class="onb-h">Welcome to Tastebuds</div>
        <p class="onb-p">Rate the films you've seen — Tastebuds learns your taste and starts recommending films you'll actually love.</p>
        <p class="onb-note">Everything stays on your computer. Your ratings are plain files you own — no account, no cloud.</p>
        <div class="onb-row" style="justify-content:flex-end"><button class="pbtn primary" id="onb-start">Get started</button></div>
      </div>

      <div class="onb-step" id="onb-key">
        <span class="onb-ic"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="15" r="4"/><path d="M10.85 12.15 20 3M16 7l3 3M14.5 8.5l2.5 2.5"/></svg></span>
        <div class="onb-h">Connect The Movie Database</div>
        <p class="onb-p">Tastebuds uses TMDb for posters, cast, and details. Paste your free API key to begin &mdash; or the key a friend shared with you.</p>
        <input class="onb-field" id="onb-key-input" placeholder="TMDb API key (v3 auth)" autocomplete="off">
        <div class="onb-err" id="onb-key-err"></div>
        <p class="onb-note"><a class="link" href="https://www.themoviedb.org/settings/api" target="_blank" rel="noopener">No key yet? Get your own — about 2 minutes</a> · saved only on your machine, in tmdb_key.txt</p>
        <div class="onb-row"><button class="pbtn cancel" id="onb-key-back">Back</button><button class="pbtn primary" id="onb-key-continue">Continue</button></div>
      </div>

      <div class="onb-step" id="onb-channel">
        <span class="onb-ic"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="7" height="7" rx="1.4"/><rect x="14" y="3" width="7" height="7" rx="1.4"/><rect x="14" y="14" width="7" height="7" rx="1.4"/><rect x="3" y="14" width="7" height="7" rx="1.4"/></svg></span>
        <div class="onb-h">Make your first channel</div>
        <p class="onb-p">Channels are where your movies come from. The easiest start: name a film you love, and Tastebuds builds a channel of films like it.</p>
        <input class="onb-field" id="onb-q" placeholder="Search a film you love — e.g. Aftersun" autocomplete="off">
        <div class="picker" id="onb-res"></div>
        <div class="onb-picked" id="onb-picked"></div>
        <p class="onb-note">We'll also count it as a film you liked, to give your recommendations a head start.</p>
        <div class="onb-row"><button class="onb-skip" id="onb-self">Set up channels myself</button><button class="pbtn primary" id="onb-create" disabled>Create channel</button></div>
      </div>

      <div class="onb-step" id="onb-rate">
        <span class="onb-ic"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"><path d="M12 3l2.6 5.6 6 .8-4.4 4.2 1.1 6L12 16.8 6.7 19.6l1.1-6L3.4 9.4l6-.8z"/></svg></span>
        <div class="onb-h">How rating works</div>
        <p class="onb-p">You'll see one film at a time. For each, tell Tastebuds:</p>
        <div class="onb-verd"><span class="vd" style="background:var(--teal)"></span><b>Liked</b> · seen and loved it</div>
        <div class="onb-verd"><span class="vd" style="background:var(--amber)"></span><b>Indifferent</b> · seen, didn't stick</div>
        <div class="onb-verd"><span class="vd" style="background:var(--coral)"></span><b>Disliked</b> · seen and disliked</div>
        <div class="onb-verd" style="margin-bottom:10px"><span class="vd" style="background:var(--graphite)"></span><b>Not seen</b> · haven't watched it</div>
        <div class="onb-tip">Tip: rate films you didn't love, too — the dislikes are what sharpen your recommendations.</div>
        <div class="onb-row"><button class="pbtn cancel" id="onb-rate-back">Back</button><button class="pbtn primary" id="onb-finish">Start rating</button></div>
      </div>

    </div>
  </div>

  <div class="overlay" id="pair-overlay">
    <div class="panel" id="pair-panel" style="max-width:430px">
      <div class="phead"><h2>Tastebuds on your phone</h2><button class="x" id="close-pair">&times;</button></div>
      <p class="desc">Same Wi-Fi, one scan. Your data stays on this computer — the phone is just
        another window onto it.</p>
      <div id="pair-off" hidden>
        <p class="desc">Pairing is off. Turning it on lets phones and tablets on this Wi-Fi open
          Tastebuds &mdash; only those that scan the code &mdash; until you quit or turn it off.
          Your computer may ask whether Tastebuds can accept incoming connections: choose
          <b>Allow</b>.</p>
        <div class="onb-row" style="justify-content:center;margin-top:6px"><button class="pbtn primary" id="pair-on">Turn on pairing</button></div>
      </div>
      <div class="onb-err" id="pair-err" style="text-align:center"></div>
      <div id="pair-qr" style="display:flex;justify-content:center;margin:14px 0"></div>
      <div class="note" id="pair-url" style="text-align:center;word-break:break-all"></div>
      <div style="text-align:center;margin-top:8px"><button class="ghost" id="pair-stop" hidden>Turn off pairing</button></div>
      <div id="pair-auto-row" hidden><label class="note" style="display:flex;align-items:center;justify-content:center;gap:7px;margin-top:14px;cursor:pointer"><input type="checkbox" id="pair-auto">Keep pairing on when Tastebuds starts</label></div>
      <ol class="desc" style="margin-top:14px;padding-left:20px;line-height:1.8">
        <li>Scan the code with the phone's camera and open the link.</li>
        <li>In Safari: <b>Share</b> &rarr; <b>Add to Home Screen</b>.</li>
        <li>Tastebuds now opens from the phone like any app — as long as this computer is on.</li>
      </ol>
    </div>
  </div>

  <div class="overlay" id="about-overlay">
    <div class="panel" style="max-width:430px">
      <div class="phead"><h2>About Tastebuds</h2><button class="x" id="close-about">&times;</button></div>
      <p class="desc">Version <span id="about-ver"></span>. A movie rater and recommender that keeps
        everything on your own computer.</p>
      <div class="upd" id="about-update" hidden>
        <div class="upd-msg" id="upd-msg" role="status"></div>
        <div class="upd-bar" id="upd-bar" hidden><i></i></div>
        <button class="pbtn cancel" id="upd-btn">Check for updates</button>
        <a class="link" id="upd-link" style="font-size:12.5px" href="#" target="_blank" rel="noopener" hidden>What's new</a>
      </div>
      <div id="about-data" hidden>
        <p class="desc">Your ratings, watchlist, and settings are plain files in<br>
          <span id="about-dir" style="word-break:break-all;color:var(--txt)"></span></p>
        <button class="pbtn cancel" id="about-open">Open data folder</button>
      </div>
      <div style="margin-top:22px;border-top:1px solid var(--line);padding-top:14px">
        <img id="about-tmdb-logo" src="" alt="TMDB" style="height:14px;display:block;margin-bottom:8px" hidden>
        <p class="note" style="margin-top:0">Movie data and images come from
          <a class="link" style="font-size:inherit" href="https://www.themoviedb.org" target="_blank" rel="noopener">The Movie Database (TMDB)</a>.
          This product uses the TMDB API but is not endorsed or certified by TMDB.</p>
      </div>
    </div>
  </div>

  <div class="overlay" id="wl-overlay">
    <div class="wl-sheet" id="wl-sheet">
      <div class="wl-grip" id="wl-grip"></div>
      <div class="wl-head">
        <h2>My lists</h2>
        <div class="wl-tools">
          <label class="wl-search"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round"><circle cx="10.5" cy="10.5" r="6.5"/><path d="M15.5 15.5 21 21"/></svg><input id="wl-q" type="search" placeholder="Search" autocomplete="off" aria-label="Search in this list"></label>
          <button class="x" id="wl-close" aria-label="Close">&times;</button>
        </div>
      </div>
      <div class="wl-tabs"><div class="seg" id="wl-seg">
        <button data-k="watch">Watchlist</button><button data-k="3">Liked</button><button data-k="2">Indifferent</button><button data-k="1">Disliked</button><button data-k="0">Not seen</button><button data-k="ni">Not interested</button>
      </div></div>
      <p class="wl-desc" id="wl-desc" role="status"></p>
      <div class="wl-list" id="wl-list"></div>
    </div>
  </div>

<script>
const TOKEN='__CW_TOKEN__';
const _origFetch = window.fetch.bind(window);
window.fetch = (u, o)=>{ o = o || {}; if(typeof u === 'string' && u.indexOf('/api') === 0){ o.headers = Object.assign({}, o.headers || {}, {'X-Token': TOKEN}); } return _origFetch(u, o); };
(function(){                       // the background dims while any panel or list is open
  const dim=document.getElementById('dim'), all=[...document.querySelectorAll('.overlay')];
  const mo=new MutationObserver(()=>dim.classList.toggle('on', all.some(o=>o.classList.contains('open'))));
  all.forEach(o=>mo.observe(o,{attributes:true, attributeFilter:['class']}));
})();
let current = null, busy = false, settingsOpen = false, editOpen = false, editTimer = null, modelOpen = false, exportOpen = false, providersOpen = false;
const STYLES = {
  popular:   {sort:"popularity.desc",   vote_count_gte:60,  vote_avg_gte:6.0},
  acclaimed: {sort:"vote_average.desc",  vote_count_gte:100, vote_avg_gte:7.0},
  gems:      {sort:"vote_average.desc",  vote_count_gte:30,  vote_avg_gte:6.5}
};
let chDraft = [];      // working copy of channels
let genreList = [];    // [{id,name}]
let addSel = new Set();
let addStyle = "popular";

function esc(s){ const d=document.createElement('div'); d.textContent=s||''; return d.innerHTML; }
function escAttr(s){ return String(s==null?'':s).replace(/"/g,'%22'); }
function tip(t){ return '<span class="tip" data-tip="'+esc(t).replace(/"/g,'&quot;')+'">i</span>'; }
const MODE_TIP='How Tastebuds is choosing films for you right now. To change it, use step 3 above. Your choice also applies to Movie night.';
const AUC_TIP='Tastebuds hides some of your ratings and tries to guess them. Given one film you liked and one you didn\'t, this is how often it puts the right one first. Flipping a coin would get 50%.';
const AP_TIP='ROC-AUC and average precision are standard ways to score predictions. Closer to 1 is better.';
const DRV_TIP='What matters most in your recommendations, learned from your ratings. Green moves a film up, coral moves it down. A pair such as "English-language × Animation" counts when a film is both.';
const SCORE_TIP='How likely you are to enjoy this film, based on your ratings. Until you\'ve rated enough films, it shows how this film compares with the others in this batch.';
const NIGHT_TIP='How high this film ranks for each person among tonight\'s options. 100% means it\'s their favorite of the bunch.';

/* A short message in a window's footer that clears itself. */
const sayTimers={};
function say(id, text){
  const el=document.getElementById(id); if(!el) return;
  el.textContent=text; clearTimeout(sayTimers[id]);
  sayTimers[id]=setTimeout(()=>{ el.textContent=''; }, 3500);
}
function tmdbUrl(m){ return /^https?:\/\//.test(m.link||'') ? m.link : 'https://www.themoviedb.org/movie/'+m.id; }

function setTally(s){ if(s) window._lastStats = s; }   // the counts live inside each list and the Model panel

function render(d){
  if(d && d.stats) setTally(d.stats);
  const card = document.getElementById('card');
  if(d && d.error === 'auth'){
    card.innerHTML='<div class="msg">Tastebuds needs a key from The Movie Database (TMDb).<br>'+
      'There isn\'t one yet, or the one you have no longer works.<br><br>'+
      '<button class="pbtn primary" onclick="openKeyEntry()">Enter a key</button></div>';
    current=null; return;
  }
  if(d && d.error === 'unreachable'){
    card.innerHTML='<div class="msg">Can\'t reach Tastebuds.<br>On a phone or tablet, check that your computer is on and on the same Wi-Fi.<br><br>'+
      '<button class="pbtn cancel" onclick="loadNext()">Try again</button></div>';
    current=null; return;
  }
  if(d && d.error === 'network'){
    card.innerHTML='<div class="msg">Can\'t reach The Movie Database right now.<br>Check the internet connection, then try again.'+
      (d.detail?'<br><br><span style="font-size:12px;opacity:.6">'+esc(d.detail)+'</span>':'')+'</div>';
    current=null; return;
  }
  if(d && d.error === 'festival'){
    card.innerHTML='<div class="msg"><div class="dots" style="justify-content:center"><span></span><span></span><span></span></div>'+
      'Looking up the films of '+esc(d.detail||'your festival')+'.<br>This can take a minute the first time.</div>';
    current=null; clearTimeout(window._festTimer);
    window._festTimer=setTimeout(()=>{ if(!current && !busy) loadNext(); }, 4000); return;
  }
  if(d && d.error === 'nochannels'){
    card.innerHTML='<div class="msg">All your channels are off, or you don\'t have any yet.<br>Open <b>Channels</b> to add one or switch one on.</div>';
    current=null; return;
  }
  if(!d || !d.movie){
    card.innerHTML='<div class="msg">No more films right now.<br>Try again in a moment, or add another channel.</div>';
    current=null; return;
  }
  const m = d.movie; current = m;
  const chips = m.genres.split(',').map(g=>g.trim()).filter(Boolean)
                 .map(g=>'<span class="chip">'+esc(g)+'</span>').join('');
  const dir = m.director ? (' &middot; Directed by '+esc(m.director)) : '';
  card.innerHTML =
   '<div class="row">'+
     '<img class="poster" src="'+escAttr(m.poster)+'" alt="poster" onerror="this.style.visibility=\'hidden\'">'+
     '<div class="meta">'+
       (m.channel?'<span class="srcchip">from '+esc(m.channel)+'</span>':'')+
       '<h1>'+esc(m.title)+'</h1>'+
       '<div class="sub">'+(m.year||'')+dir+' &middot; rated '+m.rating+' on TMDb</div>'+
       '<div class="chips">'+chips+'</div>'+
       '<div class="overview">'+(esc(m.overview)||'<i>No synopsis available.</i>')+'</div>'+
       '<a class="link" href="'+escAttr(m.link)+'" target="_blank" rel="noopener">View details on TMDb</a>'+
     '</div>'+
   '</div>'+
   '<div class="rate-row">'+
     '<button class="btn like"    onclick="rate(3)">Liked</button>'+
     '<button class="btn meh"     onclick="rate(2)">Indifferent</button>'+
     '<button class="btn dislike" onclick="rate(1)">Disliked</button>'+
   '</div>'+
   '<div class="second-row">'+
     '<button class="btn skip"  onclick="rate(0)">Not seen</button>'+
     '<button class="btn watch" onclick="watch()">Add to Watchlist</button>'+
   '</div>';
}

/* Verdict tooltips — the single source of truth for what each button does,
   shown via the single "i" in each window's footer. Plain English only.
   IF A VERDICT'S BEHAVIOR EVER CHANGES, update in the same commit:
   (1) these texts, (2) the README (Features list + Files table + movie-night
   section), (3) the movies.md legend template near the top of this file. */
const TIP={
 like:'Liked: you\'ve seen it and enjoyed it. Tastebuds suggests more films like it.',
 meh:'Indifferent: you\'ve seen it, but it didn\'t stay with you. Tastebuds suggests slightly fewer films like it.',
 dis:'Disliked: you\'ve seen it and didn\'t enjoy it. Tastebuds suggests fewer films like it.',
 skip:'Not seen: you haven\'t watched it. This doesn\'t affect your recommendations. The film won\'t come up here again unless you turn that on in Channels.',
 watch:'Add to Watchlist: saves it for later. This doesn\'t affect your recommendations, but Movie night looks at watchlists first.',
 ni:'Not interested: hides this film for good. Tastebuds suggests slightly fewer films like it.'
};
const TIP_END='To see your films, click My lists at the top. Everything is saved in plain files on your computer. About shows you where.';
document.getElementById('verdict-tip-rate').setAttribute('data-tip',
  [TIP.like,TIP.meh,TIP.dis,TIP.skip,TIP.watch,TIP_END].join('\n\n'));
document.getElementById('verdict-tip-rec').setAttribute('data-tip',
  [TIP.like,TIP.meh,TIP.dis,TIP.ni,TIP.watch,TIP_END].join('\n\n'));

function showShortlist(){ try{ return localStorage.getItem('showShortlist')==='1'; }catch(e){ return false; } }
async function loadNext(){
  busy=true;
  try{
    const r = await fetch('/api/next'+(showShortlist()?'?shortlist=1':'')); render(await r.json());
  }catch(e){ render({error:'unreachable'}); }
  busy=false;
}
async function saveCard(url, body){
  if(busy||!current||settingsOpen) return; busy=true;
  try{
    const r = await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    if(!r.ok) throw new Error();
  }catch(e){ busy=false; say('rate-msg','That didn’t save. Please try again.'); return; }   // keep the card
  await loadNext();
}
function rate(v){ return saveCard('/api/rate',{rating:v, movie:current}); }
function watch(){ return saveCard('/api/watchlist',{movie:current}); }
async function undo(){
  if(busy||settingsOpen) return; busy=true;
  try{
    const r = await fetch('/api/undo',{method:'POST'}); if(!r.ok) throw new Error();
    const d = await r.json();
    if(d.nothing) say('rate-msg','Nothing to undo.'); else render(d);
  }catch(e){ say('rate-msg','That didn’t work. Please try again.'); }
  busy=false;
}

/* ---- Channels panel (kinds: genre / movie / person / keyword) ---- */
let kChosen = [];          // chosen keyword tags [{id,name}] for the Keyword card
let kMatch = 'any', kStyle = 'popular';
let editIndex = null;      // index in chDraft being edited (null = adding new)
let searchTimer = null;

const ICN = {
  genre:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="7" height="7" rx="1.4"/><rect x="14" y="3" width="7" height="7" rx="1.4"/><rect x="14" y="14" width="7" height="7" rx="1.4"/><rect x="3" y="14" width="7" height="7" rx="1.4"/></svg>',
  movie:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="4" width="18" height="16" rx="2.4"/><path d="M3 9.5h18M8.5 4v16"/></svg>',
  person:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="8.5" r="3.7"/><path d="M5 20c0-3.6 3.2-5.5 7-5.5s7 1.9 7 5.5"/></svg>',
  festival:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="9" r="5.5"/><path d="M8.6 13.5 7 21l5-2.6L17 21l-1.6-7.5"/></svg>',
  keyword:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M20.6 13.4 12.8 21.2a1.8 1.8 0 0 1-2.6 0L3 14V4h10l7.6 7.4a1.8 1.8 0 0 1 0 2z"/><circle cx="7.5" cy="7.5" r="1.4"/></svg>'
};
const EDIT_SVG='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9"/><path d="M16.5 3.5a2 2 0 0 1 3 3L7.3 18.7 3 20l1.3-4.3z"/></svg>';
const TRASH_SVG='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h16M9 7V4h6v3M18 7l-1 13H7L6 7"/></svg>';

function genreName(id){ const g=genreList.find(x=>x.id===id); return g?g.name:('#'+id); }
function dispKind(c){ if(c.kind==='movie')return 'movie'; if(c.kind==='person')return 'person'; if(c.kind==='festival')return 'festival'; if((c.keywords||[]).length) return 'keyword'; return 'genre'; }
function chSummary(c){
  if(c.kind==='movie') return 'Films like it';
  if(c.kind==='festival') return 'Festival or award · '+({nominated:'nominated films',won:'awarded films'}[c.level]||'films shown');
  if(c.kind==='person') return 'Person · cast or crew';
  const parts=[];
  const gs=(c.genres||[]).map(genreName).join(', '); if(gs) parts.push(gs);
  const kw=(c.keywords||[]); if(kw.length){ parts.push('“'+kw.join('”, “')+'”'); if(kw.length>1) parts.push(c.match==='any'?'any':'all'); }
  parts.push(c.style||'custom');
  return parts.join(' · ');
}
function renderChannels(){
  const list=document.getElementById('ch-list');
  if(!chDraft.length){ list.innerHTML='<div class="chlist-empty">No channels yet — add one below.</div>'; return; }
  list.innerHTML = chDraft.map((c,i)=>
    '<div class="ch" data-i="'+i+'">'+
      '<span class="ic">'+ICN[dispKind(c)]+'</span>'+
      '<div class="info"><div class="cn">'+esc(c.name)+'</div><div class="cs">'+esc(chSummary(c))+'</div></div>'+
      '<button class="sw'+(c.enabled?' on':'')+'" data-tgl="'+i+'" aria-label="Toggle channel"></button>'+
      '<button class="iconbtn" data-edit="'+i+'" aria-label="Edit name">'+EDIT_SVG+'</button>'+
      '<button class="iconbtn" data-del="'+i+'" aria-label="Remove">'+TRASH_SVG+'</button>'+
    '</div>').join('');
  list.querySelectorAll('[data-tgl]').forEach(b=>b.onclick=()=>{ const i=+b.dataset.tgl; chDraft[i].enabled=!chDraft[i].enabled; b.classList.toggle('on',chDraft[i].enabled); });
  list.querySelectorAll('[data-del]').forEach(b=>b.onclick=()=>{ chDraft.splice(+b.dataset.del,1); renderChannels(); });
  list.querySelectorAll('[data-edit]').forEach(b=>b.onclick=()=>startEdit(+b.dataset.edit));
}

/* genre card */
function renderGenrePicker(){
  const wrap=document.getElementById('g-genres');
  if(!genreList.length){ wrap.innerHTML='<div class="note">Genre list needs a TMDb key.</div>'; return; }
  wrap.innerHTML = genreList.map(g=>'<span class="gchip'+(addSel.has(g.id)?' on':'')+'" data-g="'+g.id+'">'+esc(g.name)+'</span>').join('');
  wrap.querySelectorAll('[data-g]').forEach(el=>el.onclick=()=>{ const id=+el.dataset.g;
    if(addSel.has(id)){addSel.delete(id);el.classList.remove('on');}else{addSel.add(id);el.classList.add('on');} });
}
function gAdd(){
  const genres=[...addSel];
  if(!genres.length){ document.getElementById('g-note').textContent='Pick at least one genre.'; return; }
  const name=document.getElementById('g-name').value.trim();
  const preset=STYLES[addStyle];
  const auto=genres.map(genreName).join(' / ')||'Genre';
  commitChannel({kind:'discover', name:name||auto, enabled:true, genres:genres, keywords:[], match:'all',
                 style:addStyle, sort:preset.sort, vote_count_gte:preset.vote_count_gte, vote_avg_gte:preset.vote_avg_gte});
  document.getElementById('g-name').value=''; document.getElementById('g-note').textContent='';
  addSel=new Set(); renderGenrePicker();
}

/* generic picker (movie / person / keyword search results) */
function renderPicker(boxId, items, onPick){
  const box=document.getElementById(boxId);
  if(!items.length){ box.innerHTML=''; return; }
  box.innerHTML=items.map((it,idx)=>'<div class="pk" data-idx="'+idx+'"><span>'+esc(it.label)+'</span>'+(it.meta?'<span class="meta">'+esc(it.meta)+'</span>':'')+'</div>').join('');
  box.querySelectorAll('.pk').forEach(el=>el.onclick=()=>onPick(items[+el.dataset.idx]));
}
function debounceSearch(el, fn){ if(!el) return; el.oninput=()=>{ clearTimeout(searchTimer); searchTimer=setTimeout(fn,260); }; }

/* movie seed card */
async function doMovieSearch(){
  const q=document.getElementById('m-q').value.trim();
  if(!q){ document.getElementById('m-res').innerHTML=''; return; }
  let d; try{ d=await (await fetch('/api/search-movie?q='+encodeURIComponent(q))).json(); }catch(e){ return; }
  renderPicker('m-res',(d.results||[]).map(m=>({raw:m,label:m.title,meta:(m.year||'')+(m.rating?(' · '+m.rating+' ★'):'')})),pickMovie);
}
function pickMovie(it){ const m=it.raw;
  commitChannel({kind:'movie', name:'More like '+m.title, enabled:true, movie_id:m.id, movie_title:m.title,
                 style:'custom', sort:'popularity.desc', vote_count_gte:0, vote_avg_gte:0});
  document.getElementById('m-q').value=''; document.getElementById('m-res').innerHTML='';
}

/* person card */
async function doPersonSearch(){
  const q=document.getElementById('p-q').value.trim();
  if(!q){ document.getElementById('p-res').innerHTML=''; return; }
  let d; try{ d=await (await fetch('/api/search-person?q='+encodeURIComponent(q))).json(); }catch(e){ return; }
  renderPicker('p-res',(d.results||[]).map(p=>({raw:p,label:p.name,meta:p.dept||''})),pickPerson);
}
function pickPerson(it){ const p=it.raw; const preset=STYLES['popular'];
  commitChannel({kind:'person', name:'Films by '+p.name, enabled:true, person_id:p.id, person_name:p.name,
                 style:'popular', sort:preset.sort, vote_count_gte:preset.vote_count_gte, vote_avg_gte:preset.vote_avg_gte});
  document.getElementById('p-q').value=''; document.getElementById('p-res').innerHTML='';
}

/* festival card: pick a festival, see how many films Wikidata knows, add */
/* With their Wikidata ids, so these can be added even while Wikidata is down. */
const F_QUICK=[['Sundance','Sundance Film Festival','Q189887'],['Cannes','Cannes Film Festival','Q42369'],
  ['Berlin','Berlin International Film Festival','Q130871'],['Venice','Venice Film Festival','Q49024'],
  ['Toronto','Toronto International Film Festival','Q390018'],['Locarno','Locarno Film Festival','Q502053'],
  ['Oscars','Academy Awards','Q19020'],['BAFTA','British Academy Film Awards','Q732997'],
  ['European Film Awards','European Film Awards','Q223740']];
const F_WORD={shown:'shown', nominated:'nominated', won:'awarded'};
let fPick=null, fLevel='shown', fTurn=0;    // fTurn: only the newest lookup may answer
function fReset(){
  fPick=null; fTurn++;
  document.getElementById('f-picked').hidden=true;
  document.getElementById('f-note').textContent='';
  document.querySelectorAll('#f-quick .gchip').forEach(x=>x.classList.remove('on'));
}
document.getElementById('f-quick').innerHTML=F_QUICK.map((f,i)=>'<span class="gchip" data-f="'+i+'">'+f[0]+'</span>').join('');
document.querySelectorAll('#f-quick .gchip').forEach(el=>el.onclick=()=>{
  const f=F_QUICK[+el.dataset.f];
  fReset(); el.classList.add('on');
  document.getElementById('f-q').value=''; document.getElementById('f-res').innerHTML='';
  fChoose({id:f[2], name:f[1], short:f[0]});
});
async function fSearch(q){
  const note=document.getElementById('f-note'); note.textContent='Looking it up…';
  let d=null; try{ d=await (await fetch('/api/search-festival?q='+encodeURIComponent(q))).json(); }catch(e){}
  if(!d || d.error){ note.textContent='Can’t reach Wikidata right now. Please try again later.'; return null; }
  note.textContent=''; return d;
}
async function doFestivalSearch(){
  const q=document.getElementById('f-q').value.trim(); fReset();
  if(!q){ document.getElementById('f-res').innerHTML=''; return; }
  const turn=fTurn, d=await fSearch(q); if(turn!==fTurn || !d) return;
  if(!(d.results||[]).length) document.getElementById('f-note').textContent='No festival or award found with that name.';
  renderPicker('f-res',(d.results||[]).map(r=>({raw:r,label:r.name,meta:r.about.length>46?r.about.slice(0,45)+'…':r.about})),it=>{
    document.getElementById('f-res').innerHTML=''; document.getElementById('f-q').value=it.raw.name; fChoose(it.raw); });
}
async function fChoose(f){
  const turn=++fTurn, note=document.getElementById('f-note');
  // The button is there right away: the lookup runs by itself in the
  // background, so you can add the channel without waiting for the count.
  fPick=Object.assign({counts:null}, f);
  document.querySelectorAll('#f-level button').forEach(b=>{ b.disabled=false; });
  document.getElementById('f-picked').hidden=false; fSetLevel(fLevel);
  let first=true, misses=0;
  while(turn===fTurn){
    let d=null; try{ d=await (await fetch('/api/festival?id='+encodeURIComponent(f.id)+'&name='+encodeURIComponent(f.name)+(first?'&retry=1':''))).json(); }catch(e){}
    if(turn!==fTurn) return;
    first=false;
    if(d && d.state==='ready'){
      if(!d.counts.shown){ document.getElementById('f-picked').hidden=true; note.textContent='Wikidata doesn’t list any films for '+f.name+' yet.'; return; }
      fPick.counts=d.counts;
      document.querySelectorAll('#f-level button').forEach(b=>{ b.disabled=!d.counts[b.dataset.v]; });
      fSetLevel(d.counts[fLevel] ? fLevel : 'shown'); return;
    }
    if((d && d.state==='error') || (!d && ++misses>3)){
      note.innerHTML='Wikidata isn’t answering right now. You can add the channel anyway. Its films appear once Wikidata answers. <button class="mreset" id="f-again">Try again</button>';
      document.getElementById('f-again').onclick=()=>fChoose(f); return;
    }
    if(d) note.textContent='Looking up the films of '+f.name+'… '+(d.found?d.found.toLocaleString()+' found so far.':'This can take a minute the first time. You can add the channel now.');
    await new Promise(r=>setTimeout(r,1000));
  }
}
function fSetLevel(v){
  fLevel=v; setSeg('f-level',v,'v');
  if(fPick && fPick.counts) document.getElementById('f-note').textContent=fPick.name+': '+fPick.counts[v].toLocaleString()+' films '+F_WORD[v]+'.';
}
document.querySelectorAll('#f-level button').forEach(b=>b.onclick=()=>fSetLevel(b.dataset.v));
document.getElementById('f-add').onclick=()=>{
  if(!fPick) return;
  const short=(fPick.short||fPick.name);
  commitChannel({kind:'festival', name:short+(fLevel==='shown'?'':fLevel==='won'?' winners':' nominees'), enabled:true,
    festival_id:fPick.id, festival_name:fPick.name, level:fLevel, style:'custom', sort:'popularity.desc', vote_count_gte:0, vote_avg_gte:0});
  document.getElementById('f-q').value=''; fReset();
  document.getElementById('f-note').textContent='Added. Click Save & close to start using it.';
};

/* keyword card */
function renderChosen(){
  const box=document.getElementById('k-chosen');
  box.innerHTML=kChosen.map((k,i)=>'<span class="ktag">'+esc(k.name)+'<span class="kx" data-kx="'+i+'">×</span></span>').join('');
  box.querySelectorAll('[data-kx]').forEach(el=>el.onclick=()=>{ kChosen.splice(+el.dataset.kx,1); renderChosen(); });
}
async function doKeywordSearch(){
  const q=document.getElementById('k-q').value.trim();
  if(!q){ document.getElementById('k-res').innerHTML=''; return; }
  let d; try{ d=await (await fetch('/api/search-keyword?q='+encodeURIComponent(q))).json(); }catch(e){ return; }
  renderPicker('k-res',(d.results||[]).map(k=>({raw:k,label:k.name,meta:(k.count!=null?(k.count.toLocaleString()+' films'):'')})),pickKeyword);
}
function pickKeyword(it){ const k=it.raw; if(!kChosen.some(x=>x.name===k.name)) kChosen.push({id:k.id,name:k.name});
  document.getElementById('k-q').value=''; document.getElementById('k-res').innerHTML=''; renderChosen(); }
function kAdd(){
  if(!kChosen.length){ document.getElementById('k-note').textContent='Pick at least one keyword.'; return; }
  const name=document.getElementById('k-name').value.trim();
  const preset=STYLES[kStyle];
  const kws=kChosen.map(k=>k.name);
  commitChannel({kind:'discover', name:name||kws.slice(0,3).join(' / '), enabled:true, genres:[], keywords:kws,
                 match:kMatch, style:kStyle, sort:preset.sort, vote_count_gte:preset.vote_count_gte, vote_avg_gte:preset.vote_avg_gte});
  document.getElementById('k-name').value=''; document.getElementById('k-note').textContent='';
  kChosen=[]; renderChosen();
}

/* commit (add new, or replace when editing) */
function commitChannel(obj){
  if(editIndex!=null){ obj.enabled=chDraft[editIndex].enabled; chDraft[editIndex]=obj; editIndex=null;
    document.getElementById('g-add').textContent='Add channel'; document.getElementById('k-add').textContent='Add channel'; }
  else { chDraft.push(obj); }
  renderChannels();
}

/* edit: genre/keyword reopen their card prefilled; movie/person rename inline */
function setSeg(segId, val, attr){ document.querySelectorAll('#'+segId+' button').forEach(b=>b.classList.toggle('on', b.dataset[attr]===val)); }
function openCard(kind){ const el=document.getElementById('card-'+kind); if(el) el.classList.add('open'); }
function closeCards(){ document.querySelectorAll('#add-cards .acard').forEach(c=>c.classList.remove('open')); }
function startEdit(i){
  const c=chDraft[i], k=dispKind(c);
  if(k==='movie'||k==='person'||k==='festival'){ inlineRename(i); return; }
  editIndex=i; closeCards();
  if(k==='genre'){
    openCard('genre');
    document.getElementById('g-name').value=c.name||'';
    addSel=new Set(c.genres||[]); addStyle=(c.style&&STYLES[c.style])?c.style:'popular';
    setSeg('g-style',addStyle,'s'); renderGenrePicker();
    document.getElementById('g-add').textContent='Update channel';
    document.getElementById('card-genre').scrollIntoView({block:'nearest'});
  } else {
    openCard('keyword');
    document.getElementById('k-name').value=c.name||'';
    kChosen=(c.keywords||[]).map(n=>({id:null,name:n})); renderChosen();
    kMatch=(c.match==='all')?'all':'any'; kStyle=(c.style&&STYLES[c.style])?c.style:'popular';
    setSeg('k-match',kMatch,'m'); setSeg('k-style',kStyle,'s');
    document.getElementById('k-add').textContent='Update channel';
    document.getElementById('card-keyword').scrollIntoView({block:'nearest'});
  }
}
function inlineRename(i){
  const row=document.querySelector('.ch[data-i="'+i+'"]'); if(!row) return;
  const cn=row.querySelector('.cn'), cur=chDraft[i].name;
  cn.innerHTML='<input class="nm-in" value="'+escAttr(cur)+'">';
  const inp=cn.querySelector('input'); inp.focus(); inp.select();
  let done=false;
  const finish=(save)=>{ if(done) return; done=true; if(save){ const v=inp.value.trim(); if(v) chDraft[i].name=v; } renderChannels(); };
  inp.onblur=()=>finish(true);
  inp.onkeydown=(e)=>{ if(e.key==='Enter') finish(true); else if(e.key==='Escape') finish(false); };
}

async function openSettings(){
  const sl=document.getElementById('show-shortlist');
  sl.checked = showShortlist();
  sl.onchange = ()=>{ try{ localStorage.setItem('showShortlist', sl.checked?'1':'0'); }catch(e){} loadNext(); };
  const r=await fetch('/api/channels'); const d=await r.json();
  chDraft=JSON.parse(JSON.stringify(d.channels||[]));
  genreList=d.genres||[];
  editIndex=null;
  document.getElementById('g-add').textContent='Add channel'; document.getElementById('k-add').textContent='Add channel';
  addSel=new Set(); addStyle='popular'; kChosen=[]; kMatch='any'; kStyle='popular';
  fReset();
  ['g-name','k-name','m-q','p-q','k-q','f-q'].forEach(id=>{const el=document.getElementById(id); if(el) el.value='';});
  ['m-res','p-res','k-res','f-res','g-note','k-note','k-chosen'].forEach(id=>{const el=document.getElementById(id); if(el) el.innerHTML='';});
  setSeg('g-style','popular','s'); setSeg('k-style','popular','s'); setSeg('k-match','any','m');
  closeCards(); renderGenrePicker(); renderChannels();
  document.getElementById('overlay').classList.add('open'); settingsOpen=true;
}
function closeSettings(){ document.getElementById('overlay').classList.remove('open'); settingsOpen=false; }
async function saveChannels(){
  await fetch('/api/channels',{method:'POST',headers:{'Content-Type':'application/json'},
              body:JSON.stringify({channels:chDraft})});
  closeSettings(); await loadNext();
}

document.getElementById('open-settings').onclick = openSettings;
document.getElementById('close-settings').onclick = closeSettings;
document.getElementById('ch-cancel').onclick = closeSettings;
document.getElementById('ch-save').onclick = saveChannels;
document.getElementById('overlay').onclick = e=>{ if(e.target.id==='overlay') closeSettings(); };
document.querySelectorAll('#add-cards .ahead').forEach(h=>h.onclick=()=>h.parentElement.classList.toggle('open'));
document.getElementById('g-add').onclick = gAdd;
document.getElementById('k-add').onclick = kAdd;
debounceSearch(document.getElementById('m-q'), doMovieSearch);
debounceSearch(document.getElementById('p-q'), doPersonSearch);
debounceSearch(document.getElementById('f-q'), doFestivalSearch);
debounceSearch(document.getElementById('k-q'), doKeywordSearch);
document.querySelectorAll('#g-style button').forEach(b=>b.onclick=()=>{ addStyle=b.dataset.s; setSeg('g-style',addStyle,'s'); });
document.querySelectorAll('#k-style button').forEach(b=>b.onclick=()=>{ kStyle=b.dataset.s; setSeg('k-style',kStyle,'s'); });
document.querySelectorAll('#k-match button').forEach(b=>b.onclick=()=>{ kMatch=b.dataset.m; setSeg('k-match',kMatch,'m'); });
document.getElementById('undo').onclick = undo;

document.addEventListener('keydown', e=>{
  if(e.key==='Escape'){ if(settingsOpen) closeSettings(); if(editOpen) closeEdit(); if(modelOpen) closeModel(); if(exportOpen) closeExport(); if(providersOpen) closeProviders(); if(watchlistOpen) wlEscape();
    ['about-overlay','pair-overlay'].forEach(id=>document.getElementById(id).classList.remove('open')); }
});

/* ---- Model panel (data -> weights -> train -> results) ---- */
const W_DEFAULTS = {like:1.0, indifferent:0.5, disliked:1.0, not_interested:0.3};
const W_IDS = {like:'w-like', indifferent:'w-meh', disliked:'w-dis', not_interested:'w-ni'};
let modelWeights = Object.assign({}, W_DEFAULTS);
let lastAuc = null;   // remembered this session for the before/after delta

function renderWeightSliders(){
  for(const k in W_IDS){
    const s=document.getElementById(W_IDS[k]); s.value = modelWeights[k];
    document.getElementById('wv-'+W_IDS[k].slice(2)).textContent = '×'+Number(modelWeights[k]).toFixed(1);
  }
  checkLikeGuard();
}
function checkLikeGuard(){
  const warn=document.getElementById('w-warn'), t=document.getElementById('do-train');
  if(parseFloat(document.getElementById('w-like').value) <= 0){
    warn.textContent='Liked can’t be ×0. Tastebuds needs to know what you enjoy.'; t.disabled=true;
  } else { warn.textContent=''; t.disabled=false; }
}
function renderModelData(s){
  const box=document.getElementById('model-data'); if(!box) return;
  if(!s){ box.innerHTML='<span class="mnote">Rate a few films to start.</span>'; return; }
  box.innerHTML =
    '<div class="mchip"><span class="wdot" style="background:var(--teal)"></span>Liked <b>'+(s['3']||0)+'</b></div>'+
    '<div class="mchip"><span class="wdot" style="background:var(--amber)"></span>Indifferent <b>'+(s['2']||0)+'</b></div>'+
    '<div class="mchip"><span class="wdot" style="background:var(--coral)"></span>Disliked <b>'+(s['1']||0)+'</b></div>'+
    '<div class="mchip"><span class="wdot" style="background:var(--graphite)"></span>Not interested <b>'+(s['notint']||0)+'</b></div>';
}
async function openModel(){
  document.getElementById('model-overlay').classList.add('open'); modelOpen = true;
  renderModelData(window._lastStats);
  try{ const d=await (await fetch('/api/weights')).json(); if(d.weights) modelWeights=Object.assign({}, W_DEFAULTS, d.weights); }catch(e){}
  renderWeightSliders();
}
function closeModel(){ document.getElementById('model-overlay').classList.remove('open'); modelOpen = false; }
document.getElementById('open-model').onclick = openModel;
document.getElementById('close-model').onclick = closeModel;
document.getElementById('model-overlay').onclick = e=>{ if(e.target.id==='model-overlay') closeModel(); };
for(const k in W_IDS){
  const s=document.getElementById(W_IDS[k]);
  s.oninput = ()=>{ modelWeights[k]=parseFloat(s.value);
    document.getElementById('wv-'+W_IDS[k].slice(2)).textContent='×'+Number(s.value).toFixed(1);
    if(k==='like') checkLikeGuard(); };
}
document.getElementById('w-reset').onclick = ()=>{ modelWeights=Object.assign({}, W_DEFAULTS); renderWeightSliders(); };
document.getElementById('do-train').onclick = ()=> runTrain('/api/train');
let modelPref='auto';
try{ const c=localStorage.getItem('modelPref');
  if(['auto','similarity','linear','fm'].indexOf(c)>=0) modelPref=c; }catch(e){}
(function(){
  const seg=document.getElementById('model-pref');
  seg.querySelectorAll('button').forEach(b=>{
    b.classList.toggle('on', b.dataset.p===modelPref);
    b.onclick=()=>{
      modelPref=b.dataset.p;
      seg.querySelectorAll('button').forEach(x=>x.classList.toggle('on', x===b));
      try{ localStorage.setItem('modelPref', modelPref); }catch(e){}
      recDirty=true;                     // next batch ranks with the chosen model
    };
  });
})();
async function runTrain(url){
  const out = document.getElementById('train-out');
  out.innerHTML = '<div class="ml-msg">Learning from your ratings… This usually takes a few seconds. It takes longer when Tastebuds needs to look up new films first.</div>';
  try{ await fetch('/api/weights',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({weights:modelWeights})}); }catch(e){}
  let d; try { d = await (await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({model:modelPref})})).json(); }
  catch(e){ out.innerHTML = '<div class="ml-msg">That didn’t work. Please try again.</div>'; return; }
  if(!d.ok){ out.innerHTML = '<div class="ml-msg">'+esc(d.error||'Failed.')+'</div>'; return; }
  const r = d.data; let h='';
  const NAMES={fm:'FM', linear:'Linear'}, method = r.mode==='model' ? (NAMES[r.model_kind]||'Linear') : 'Similarity';
  const mine = r.model_pref && r.model_pref!=='auto';
  h += '<div class="stat">Using <b>'+method+'</b>, '+(mine ? 'your choice' : 'chosen automatically')+tip(MODE_TIP)+'</div>'+
       '<div class="stat">Learned from <b>'+r.n_pos+'</b> films you liked and <b>'+r.n_neg+'</b> you didn’t.</div>';
  if(r.cv){
    const auc=r.cv.auc; let delta='';
    if(lastAuc!=null){ const dl=(auc-lastAuc)*100; const up=dl>=0;
      delta=' <span style="font-size:12px;color:'+(up?'var(--teal)':'var(--coral)')+'">'+(up?'▲ ':'▼ ')+Math.abs(dl).toFixed(1)+' points since last time</span>'; }
    h += '<div class="stat">Tells a film you liked from one you didn’t <b>'+Math.round(auc*100)+'%</b> of the time'+tip(AUC_TIP)+delta+'</div>';
    h += '<div class="stat" style="font-size:12px;color:var(--muted)">The technical numbers'+tip(AP_TIP)+' &nbsp;ROC-AUC '+auc.toFixed(3)+', average precision '+r.cv.ap.toFixed(3)+
         ', '+r.cv.k+'-fold cross-validation.'+
         ((r.cv_linear && r.cv_fm) ? '<br>Linear '+r.cv_linear.auc.toFixed(3)+', FM '+r.cv_fm.auc.toFixed(3)+'. Auto uses FM only if it leads by 0.015 or more.' : '')+'</div>';
    lastAuc=auc;
  }
  if(r.message){ h += '<div class="ml-msg">'+esc(r.message)+'</div>'; }
  if(r.drivers && r.drivers.length){
    const mx = Math.max.apply(null, r.drivers.map(x=>Math.abs(x[1]))) || 1;
    h += '<div class="stat" style="margin-top:12px">What shapes your recommendations'+tip(DRV_TIP)+'</div>';
    r.drivers.forEach(x=>{ const w = Math.round(Math.abs(x[1])/mx*150);
      h += '<div class="drv"><div class="nm">'+esc(x[0])+'</div><div class="bar'+(x[1]<0?' neg':'')+'" style="width:'+w+'px"></div></div>'; });
  }
  h += '<div style="display:flex;align-items:center;gap:4px;margin-top:16px">'+
       '<button class="pbtn cancel" id="rebuild-cache">Refresh film details</button>'+
       tip('Downloads the details of your films, such as cast and genres, from TMDb again. You only need this if something looks wrong. It can take a few minutes with a large library.')+'</div>';
  out.innerHTML = h;
  document.getElementById('rebuild-cache').onclick = ()=> runTrain('/api/rebuild-cache');
}

/* ---- Recommendations (inline window, one movie at a time) ---- */
let recBatch = [], recIdx = -1, recCurrent = null, recDirty = true, recBusy = false, recMeta = {}, recProfile = "you";
function exploreVal(){ const b=document.querySelector('#explore-seg button.on'); return b ? parseFloat(b.dataset.x) : 0.45; }
async function fetchRecBatch(){
  const d = await (await fetch('/api/recommend',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({n:18, explore:exploreVal(), profile:recProfile, model:modelPref})})).json();
  if(!d.ok) throw new Error(d.error||'Failed.');
  recMeta = {mode:d.data.mode, source:d.data.candidate_source, message:d.data.message};
  return d.data.recommendations || [];
}
function renderRecMovie(m){
  const b = document.getElementById('rec-body');
  const chips = (m.genres||'').split(',').map(g=>g.trim()).filter(Boolean).map(g=>'<span class="chip">'+esc(g)+'</span>').join('');
  const dir = m.director ? (' &middot; Directed by '+esc(m.director)) : '';
  const score = (m.match!=null ? (' &middot; '+m.match+'% match') : '');
  b.innerHTML =
   '<div class="row">'+
     (m.poster ? '<img class="poster" src="'+escAttr(m.poster)+'" alt="poster" onerror="this.style.visibility=\'hidden\'">' : '<div class="poster"></div>')+
     '<div class="meta">'+
       '<h1>'+esc(m.title)+'</h1>'+
       '<div class="sub">'+(m.year||'')+dir+score+tip(SCORE_TIP)+'</div>'+
       '<div class="chips">'+chips+'</div>'+
       (m.why ? '<div class="rw" style="margin:0 0 8px">Why this pick: '+esc(m.why)+'</div>' : '')+
       '<div class="overview">'+(esc(m.overview)||'<i>No synopsis available.</i>')+'</div>'+
       '<a class="link" href="'+escAttr(m.link)+'" target="_blank" rel="noopener">View details on TMDb</a>'+
     '</div>'+
   '</div>'+
   '<div class="rate-row">'+
     '<button class="btn like"    onclick="recRate(3)">Liked</button>'+
     '<button class="btn meh"     onclick="recRate(2)">Indifferent</button>'+
     '<button class="btn dislike" onclick="recRate(1)">Disliked</button>'+
   '</div>'+
   '<div class="second-row">'+
     '<button class="btn skip"  onclick="recNotInterested()">Not interested</button>'+
     '<button class="btn watch" onclick="recWatch()">Add to Watchlist</button>'+
   '</div>';
  if((!m.poster || !m.overview) && m.id){
    // shortlist-sourced candidates arrive bare — fill poster + synopsis lazily
    fetch('/api/details?id='+m.id).then(r=>r.json()).then(d=>{
      if(recCurrent!==m) return;
      if(d.poster && !m.poster){ m.poster=d.poster;
        const ph=b.querySelector('.poster');
        if(ph && ph.tagName!=='IMG'){ const img=document.createElement('img'); img.className='poster';
          img.alt='poster'; img.src=d.poster; ph.replaceWith(img); } }
      if(d.overview && !m.overview){ m.overview=d.overview;
        const ov=b.querySelector('.overview'); if(ov) ov.textContent=d.overview; }
    }).catch(()=>{});
  }
}
async function advanceRec(){
  const b = document.getElementById('rec-body');
  try {
    if(recDirty || recIdx + 1 >= recBatch.length){
      b.innerHTML = '<div class="loading"><div class="dots"><span></span><span></span><span></span></div>'+
        '<div>Finding films matched to your taste…</div>'+
        '<div style="font-size:11.5px;margin-top:5px;opacity:.7">the first run is a little slower</div></div>';
      recBatch = await fetchRecBatch(); recDirty = false; recIdx = -1;
      const meta = document.getElementById('rec-meta');
      meta.textContent = recProfile!=='you' ? 'Films '+recProfile+' liked that you haven’t rated yet' : recMeta.message ||
        ((recMeta.mode==='model' ? 'Based on your ratings' : 'Similar to films you liked') + ' · ' +
         ({discover:'new films from your channels', shortlist:'from your Not seen list'}[recMeta.source] || ('from '+recMeta.source)));
      meta.title = meta.textContent;      // the line is cut off when the window is narrow
    }
  } catch(e){ b.innerHTML = '<div class="loading">'+esc(e.message||'Could not load.')+'</div>'; return; }
  recIdx++;
  if(!recBatch.length || recIdx >= recBatch.length){
    b.innerHTML = '<div class="loading">No recommendations right now. Try adding a channel, or rate a few more films.</div>';
    recCurrent = null; return;
  }
  recCurrent = recBatch[recIdx];
  renderRecMovie(recCurrent);
}
async function nextRec(){
  if(recBusy) return; recBusy = true;
  if(recCurrent) recPushUndo({type:'next', movie:recCurrent, idx:recIdx});   // skipping is undoable too
  await advanceRec(); recBusy = false;
}
async function recAct(url, body, type){
  if(recBusy || !recCurrent) return; recBusy = true;
  const m = recCurrent, idx = recIdx;   // capture before we advance
  try {
    const r = await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    if(!r.ok) throw new Error();
    const res = await r.json();
    if(res.stats) setTally(res.stats);
    if(type){ recPushUndo({type:type, movie:m, idx:idx, undo:res.undo}); }
  } catch(e){ recBusy = false; say('rec-msg','That didn’t save. Please try again.'); return; }   // keep the film
  await advanceRec(); recBusy = false;
}
function recRate(v){ recAct('/api/rate', {rating:v, movie:recCurrent, stack:false}, 'rate'); }
function recWatch(){ recAct('/api/watchlist', {movie:recCurrent, stack:false}, 'watch'); }
function recNotInterested(){ recAct('/api/not-interested', {movie:recCurrent}, 'not-interested'); }

/* ---- recommender undo (this window's own history; the rater's Undo is
   separate — neither can reverse the other's actions) ---- */
let recUndoStack = [];   // [{type:'next'|'rate'|'watch'|'not-interested', movie, idx}]
function recPushUndo(u){ recUndoStack.push(u); if(recUndoStack.length > 30) recUndoStack.shift(); }
async function recUndoAction(){
  if(recBusy) return;
  if(!recUndoStack.length){ say('rec-msg','Nothing to undo.'); return; }
  recBusy = true;
  const u = recUndoStack[recUndoStack.length-1];
  if(u.type !== 'next'){                       // data actions get reversed on disk...
    try {
      const r = await fetch('/api/rec-undo',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({type:u.type, movie:u.movie, undo:u.undo})});
      if(!r.ok) throw new Error();
      const res = await r.json();
      if(res.stats) setTally(res.stats);
    } catch(e){ recBusy = false; say('rec-msg','That didn’t work. Please try again.'); return; }
  }
  recUndoStack.pop();
  if(recBatch[u.idx] && recBatch[u.idx].id === u.movie.id) recIdx = u.idx;   // ...then we step back to the film
  recCurrent = u.movie; renderRecMovie(u.movie);
  recBusy = false;
}

document.getElementById('do-recs').onclick = nextRec;
document.getElementById('rec-undo').onclick = recUndoAction;
document.querySelectorAll('#explore-seg button').forEach(b=>{
  b.onclick = ()=>{ document.querySelectorAll('#explore-seg button').forEach(x=>x.classList.toggle('on', x===b)); recDirty = true; };
});

/* ---- tooltips (tap to toggle, for touch) ---- */
document.addEventListener('click', e=>{
  const t = e.target.closest('.tip');
  document.querySelectorAll('.tip.show').forEach(el=>{ if(el!==t) el.classList.remove('show'); });
  if(t){ t.classList.toggle('show'); e.stopPropagation(); }
});

/* ---- Edit library ---- */
const STAT = [['3','Liked'],['2','Indifferent'],['1','Disliked'],['0','Not seen'],['watchlist','Watchlist'],['not-interested','Not interested']];
const STAT_LABEL = {}; STAT.forEach(s=>{ STAT_LABEL[s[0]] = s[1]; });
function openEdit(){
  document.getElementById('edit-overlay').classList.add('open'); editOpen = true;
  const q = document.getElementById('edit-q'); q.value = '';
  document.getElementById('edit-results').innerHTML = '';
  setTimeout(()=>q.focus(), 50);
}
function closeEdit(){ document.getElementById('edit-overlay').classList.remove('open'); editOpen = false; }
function findLine(m){
  const g = m.genres ? (esc(m.genres) + ' &middot; ') : '';
  return g + (m.in_library ? 'In your lists' : 'Not in your lists yet');
}
async function doEditSearch(){
  const q = document.getElementById('edit-q').value.trim();
  const box = document.getElementById('edit-results');
  if(!q){ box.innerHTML = ''; return; }
  box.innerHTML = '<div class="note">Searching…</div>';
  let d; try { d = await (await fetch('/api/find?q='+encodeURIComponent(q))).json(); }
  catch(e){ box.innerHTML = '<div class="note">Search failed.</div>'; return; }
  const list = d.results || [];
  if(!list.length){ box.innerHTML = '<div class="note">No matches found.</div>'; return; }
  box.innerHTML = list.map(m=>{
    const isNew = !m.in_library;
    const opts = (isNew ? '<option value="" disabled selected>Add to…</option>' : '') +
      STAT.map(s=>'<option value="'+s[0]+'"'+((!isNew && s[0]===m.status)?' selected':'')+'>'+s[1]+'</option>').join('');
    return '<div class="er" data-id="'+m.id+'"><div class="ei">'+
             '<div class="et"><a class="wl-t" style="font-size:14px" href="'+escAttr(tmdbUrl(m))+'" target="_blank" rel="noopener" title="Open on TMDb">'+esc(m.title)+(m.year?' <span class="es">('+esc(String(m.year))+')</span>':'')+'</a></div>'+
             '<div class="estat">'+findLine(m)+'</div>'+
           '</div>'+
           '<select>'+opts+'</select></div>';
  }).join('');
  list.forEach(m=>{
    const row = box.querySelector('.er[data-id="'+m.id+'"]'); if(!row) return;
    const sel = row.querySelector('select');
    sel.onchange = async ()=>{
      if(!sel.value) return;
      const res = await (await fetch('/api/setstatus',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({movie:{id:m.id,title:m.title,year:m.year,genres:m.genres,link:m.link}, status:sel.value})})).json();
      if(res.stats) setTally(res.stats);
      m.status = sel.value; m.in_library = true;
      row.querySelector('.estat').innerHTML = findLine(m);
    };
  });
}
document.getElementById('open-edit').onclick = openEdit;
document.getElementById('close-edit').onclick = closeEdit;
document.getElementById('edit-overlay').onclick = e=>{ if(e.target.id==='edit-overlay') closeEdit(); };
document.getElementById('edit-q').oninput = ()=>{ clearTimeout(editTimer); editTimer = setTimeout(doEditSearch, 250); };

/* ---- Share with friends: save your file, add theirs ---- */
let onComputer=false;                          // false on a paired phone, which downloads in its browser
function openExport(){ document.getElementById('export-note').textContent=''; document.getElementById('friend-import-note').textContent='';
  document.getElementById('export-overlay').classList.add('open'); exportOpen = true; refreshFriends(); }
function closeExport(){ document.getElementById('export-overlay').classList.remove('open'); exportOpen = false; }
async function doExport(){
  const note = document.getElementById('export-note');
  if(onComputer){                              // save it beside the data and show it in Finder / Explorer
    let d=null; try{ d=await (await fetch('/api/share/save',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({name:document.getElementById('share-name').value})})).json(); }catch(e){}
    note.textContent = (d&&d.ok) ? 'Saved as '+d.file+' in your Tastebuds folder. Send it to your friend by email or chat.' : 'That didn’t work. Please try again.';
    return;
  }
  let payload; try { payload = (await (await fetch('/api/share')).json()).share; } catch(e){ note.textContent = 'That didn’t work. Please try again.'; return; }
  if(!payload){ note.textContent = 'That didn’t work. Please try again.'; return; }
  const name = document.getElementById('share-name').value.trim();
  payload.name = name; payload.exported = new Date().toISOString().slice(0,10);
  const blob = new Blob([JSON.stringify(payload)], {type:'application/json'});
  const url = URL.createObjectURL(blob); const a = document.createElement('a');
  a.href = url; a.download = (name ? name.replace(/[^a-z0-9]+/gi,'-').toLowerCase()+'-' : '') + 'tastebuds.json';
  document.body.appendChild(a); a.click(); a.remove(); URL.revokeObjectURL(url);
  note.textContent = 'Saved '+a.download+' to your downloads. Send it to your friend.';
}
document.getElementById('open-export').onclick = openExport;
document.getElementById('close-export').onclick = closeExport;
document.getElementById('export-overlay').onclick = e=>{ if(e.target.id==='export-overlay') closeExport(); };
document.getElementById('do-export').onclick = doExport;

/* ---- Friends (import / manage; one database per friend) ---- */
let friends = [];   // [{name, count}]
function renderFriendsList(){
  const box = document.getElementById('friends-list'); if(!box) return;
  if(!friends.length){ box.innerHTML = ''; return; }
  box.innerHTML = friends.map((f,i)=>
    '<div class="friend-row" data-i="'+i+'"><div class="fn">'+esc(f.name)+'</div>'+
      '<div class="fc">'+f.count+' liked'+(f.watch?' · '+f.watch+' watchlist':'')+(f.model?' · model':'')+'</div>'+
      '<button class="ghost frm">Remove</button></div>').join('');
  box.querySelectorAll('.friend-row').forEach(row=>{
    const i = parseInt(row.dataset.i,10);
    row.querySelector('.frm').onclick = ()=> removeFriend(friends[i].name);
  });
}
function updateModelVisibility(){
  // "Model" trains on YOUR ratings, so it only applies to your taste — hide it for a friend.
  const friend = recProfile !== 'you';
  const ul = document.getElementById('using-label'); const mb = document.getElementById('open-model');
  if(ul) ul.style.display = friend ? 'none' : '';
  if(mb) mb.style.display = friend ? 'none' : '';
}
function populateProfileSelect(){
  const sel = document.getElementById('profile-select'); if(!sel) return;
  sel.innerHTML = '';
  const you = document.createElement('option'); you.value='you'; you.textContent='Your taste'; sel.appendChild(you);
  friends.forEach(f=>{ const o=document.createElement('option'); o.value=f.name; o.textContent=f.name; sel.appendChild(o); });
  const add = document.createElement('option'); add.value='\u0000add'; add.textContent='Add a friend…'; sel.appendChild(add);
  if(recProfile!=='you' && !friends.some(f=>f.name===recProfile)){
    recProfile='you'; recDirty=true; try{ localStorage.setItem('recProfile','you'); }catch(e){}
  }
  sel.value = recProfile;
  updateModelVisibility();
}
async function refreshFriends(){
  try { friends = (await (await fetch('/api/friends')).json()).friends || []; } catch(e){ friends = []; }
  renderFriendsList(); populateProfileSelect(); renderNightParty();
}
function doImport(ev){
  const file = ev.target.files && ev.target.files[0]; if(!file) return;
  const note = document.getElementById(nightOn&&!exportOpen ? 'night-note' : 'friend-import-note'); note.textContent = 'Adding…';
  const reader = new FileReader();
  reader.onload = async ()=>{
    let data; try { data = JSON.parse(reader.result); } catch(e){ note.textContent = 'That isn’t a Tastebuds taste file.'; return; }
    try {
      const res = await (await fetch('/api/import-friend',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify(data)})).json();
      if(!res.ok) throw new Error();
      friends = res.friends || []; renderFriendsList(); populateProfileSelect(); renderNightParty();
      note.textContent = 'Added '+(res.name||'a friend')+', with '+(res.count||0)+' liked films.'+(nightOn&&!exportOpen?'':' To get ideas from them, choose their name in Recommendations.');
    } catch(e){ note.textContent = 'That isn’t a Tastebuds taste file.'; }
  };
  reader.readAsText(file); ev.target.value = '';
}
async function removeFriend(name){
  try {
    const res = await (await fetch('/api/remove-friend',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({name:name})})).json();
    friends = res.friends || [];
  } catch(e){}
  renderFriendsList(); populateProfileSelect(); renderNightParty();
}
document.getElementById('friend-file').onchange = doImport;
document.getElementById('profile-select').onchange = (e)=>{
  if(e.target.value==='\u0000add'){ e.target.value=recProfile; openExport(); return; }   // not a taste: opens the panel
  recProfile = e.target.value || 'you'; recDirty = true;
  try { localStorage.setItem('recProfile', recProfile); } catch(e){}
  updateModelVisibility();
  nextRec();
};

/* ---- Where you watch (streaming providers) ---- */
let provSel = new Set(), provRegion = '';
function setProvNote(){
  const note = document.getElementById('prov-note');
  note.textContent = provSel.size ? (provSel.size+' selected.') : 'Choose the services you have.';
}
function openProviders(){ document.getElementById('providers-overlay').classList.add('open'); providersOpen = true; loadProviders(); }
function closeProviders(){ document.getElementById('providers-overlay').classList.remove('open'); providersOpen = false; }
async function loadProviders(region){
  const note = document.getElementById('prov-note'), grid = document.getElementById('prov-grid');
  let url = '/api/providers'; if(region!=null) url += '?region='+encodeURIComponent(region);
  let d; try { d = await (await fetch(url)).json(); } catch(e){ note.textContent='Could not load services.'; return; }
  if(region==null){
    provRegion = (d.prefs && d.prefs.region) || '';
    provSel = new Set((d.prefs && d.prefs.providers) || []);
    document.getElementById('prov-region').value = provRegion;
  } else {
    provRegion = (region||'').toUpperCase();
  }
  const avail = d.available || [];
  if(!provRegion){ note.textContent='Enter a country code to load its services.'; grid.innerHTML=''; return; }
  if(!avail.length){ note.textContent='No services found for “'+esc(provRegion)+'” — check the code (a TMDb key is needed).'; grid.innerHTML=''; return; }
  setProvNote();
  grid.innerHTML = avail.map(p=>
    '<div class="prov'+(provSel.has(p.id)?' on':'')+'" data-id="'+p.id+'">'+
      (p.logo?'<img src="'+escAttr(p.logo)+'" alt="">':'<span style="width:22px;height:22px;border-radius:6px;background:var(--gray-tint)"></span>')+
      esc(p.name)+'</div>').join('');
  grid.querySelectorAll('.prov').forEach(el=>{
    el.onclick = ()=>{ const id=parseInt(el.dataset.id,10);
      if(provSel.has(id)){ provSel.delete(id); el.classList.remove('on'); } else { provSel.add(id); el.classList.add('on'); }
      setProvNote();
    };
  });
}
async function saveProviders(region, providers){
  await fetch('/api/providers',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({region:region, providers:providers})});
  recDirty = true; showWhere({region:region, providers:providers});
  if(nightOn) projIdle();                    // tonight's options change with it
}
function showWhere(p){                       // blue = the filter is on
  const b=document.getElementById('open-providers'), n=((p&&p.region&&p.providers)||[]).length;
  b.classList.toggle('on', !!n);
  b.title = n ? 'On: only films on your '+(n===1?'streaming service':n+' streaming services')+' ('+p.region+')' : 'Show only films you can stream';
}
document.getElementById('open-providers').onclick = openProviders;
document.getElementById('close-providers').onclick = closeProviders;
document.getElementById('providers-overlay').onclick = e=>{ if(e.target.id==='providers-overlay') closeProviders(); };
document.getElementById('prov-region').oninput = (e)=>{
  const v = e.target.value.trim().toUpperCase();
  if(v.length===2) loadProviders(v);
};
document.getElementById('prov-save').onclick = async ()=>{
  await saveProviders(provRegion, [...provSel]);
  closeProviders(); await loadNext();
};
document.getElementById('prov-clear').onclick = async ()=>{
  provSel = new Set();
  await saveProviders('', []);
  closeProviders(); await loadNext();
};

/* ---- Flip card (front = rater, back = recommender) ---- */
const flipwrap = document.getElementById('flipwrap'), flipEl = document.getElementById('flip');
const faceFront = document.getElementById('face-front'), faceBack = document.getElementById('face-back');
function activeFace(){ return flipEl.classList.contains('flipped') ? faceBack : faceFront; }
function sizeFlip(){ if(flipwrap) flipwrap.style.height = activeFace().offsetHeight + 'px'; }
function flipTo(toBack){ flipEl.classList.toggle('flipped', toBack); sizeFlip(); }
document.getElementById('to-rec').onclick = ()=> flipTo(true);
document.getElementById('to-rate').onclick = ()=> flipTo(false);
if(window.ResizeObserver){
  const ro = new ResizeObserver(()=> sizeFlip());
  ro.observe(faceFront); ro.observe(faceBack);
}
window.addEventListener('resize', sizeFlip);
setTimeout(sizeFlip, 60);

/* ---- Watchlist bottom sheet ---- */
let watchlistOpen=false, wlPosterObserver=null;
document.getElementById('open-lists').onclick=()=>openListSheet();
const WL_FILM='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="4" width="18" height="16" rx="2.4"/><path d="M3 9.5h18M8.5 4v16"/></svg>';

/* One window, six lists. `moves` = where a film can go from here. */
let wlKind='watch';   // 'watch' | '3' (liked) | '2' (indifferent) | '1' (disliked) | '0' (not seen) | 'ni' (not interested)
const WL_META={
  watch:{url:'/api/watchlist', ask:'Watched it?', moves:['3','2','1'], remove:['watchlist','Remove from Watchlist','Removed from Watchlist'],
         desc:'you saved for later',
         empty:'Nothing saved yet.<br>Click <b>Add to Watchlist</b> on a film to keep it here.'},
  '3':{url:'/api/rated?status=3', ask:'Change to', moves:['2','1'],
       desc:'you’ve seen and enjoyed',
       empty:'No liked films yet.<br>Films you mark as <b>Liked</b> appear here.'},
  '2':{url:'/api/rated?status=2', ask:'Change to', moves:['3','1'],
       desc:'you’ve seen that didn’t stay with you',
       empty:'Nothing here yet.<br>Films you mark as <b>Indifferent</b> appear here.'},
  '1':{url:'/api/rated?status=1', ask:'Change to', moves:['3','2'],
       desc:'you’ve seen and didn’t enjoy',
       empty:'No disliked films yet.<br>Rate these too. They help Tastebuds learn what to avoid.'},
  '0':{url:'/api/rated?status=0', ask:'Watched it?', moves:['3','2','1','watchlist'],
       desc:'you haven’t watched',
       empty:'Nothing here yet.<br>Films you mark as <b>Not seen</b> appear here.'},
  ni:{url:'/api/not-interested', ask:'Changed your mind?', moves:['3','2','1','watchlist'],
       remove:['not-interested','Remove, so it can be suggested again','Removed. It can be suggested again.'],
       desc:'you asked not to see again',
       empty:'Nothing here yet.<br>Films you mark as <b>Not interested</b> in Recommendations appear here.'}};
const WL_MOVE={'3':['like','Liked'], '2':['meh','Indifferent'], '1':['dis','Disliked'], watchlist:['watch','Add to Watchlist']};
const WL_CHUNK=40;                 // rows added at a time, so long lists open instantly
let wlItems=[], wlMatches=[], wlDrawn=0;
const wlList=document.getElementById('wl-list'), wlQ=document.getElementById('wl-q');
function wlPlain(t){ return String(t||'').toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g,''); }   // "Amelie" finds "Amélie"
/* Films you've acted on stay greyed out in their list for as long as the window
   is open, also when you look at another list in between. Only the latest move
   of a film can be undone here, so it is kept in one list at most. */
let wlGrey={};                     // list -> {films: id -> film, order: the ids as they were shown}
function wlKeep(kind, m, shown){
  Object.values(wlGrey).forEach(g=>g.films.delete(m.id));
  const g=wlGrey[kind]=wlGrey[kind]||{films:new Map()};
  g.films.set(m.id, m); g.order=shown.map(x=>x.id);
}
function wlPutBack(kind, items){   // each greyed-out film goes back below the film it was under
  const g=wlGrey[kind]; if(!g) return items;
  g.films.forEach((m,id)=>{
    if(items.some(x=>x.id===id)){ g.films.delete(id); return; }      // it's in this list again
    let i=g.order.indexOf(id)-1, at=-1;
    while(i>=0 && (at=items.findIndex(x=>x.id===g.order[i]))<0) i--;
    items.splice(at+1, 0, m);
  });
  return items;
}
async function wlLoad(kind){       // -> true once this list's rows are in place
  const K=WL_META[kind];
  let items=null; try{ items=(await (await fetch(K.url)).json()).items||[]; }catch(e){}
  if(wlKind!==kind) return false;  // another list was opened meanwhile
  if(!items){ wlItems=wlMatches=[]; wlList.innerHTML='<div class="wl-empty">Couldn’t load this list. Close it and try again.</div>'; return true; }
  wlItems=wlPutBack(kind, items);
  wlItems.forEach(m=>{ m._find=wlPlain([m.title,m.year,m.genres,m.director].join(' ')); });
  wlDraw(); return true;
}
function wlHead(kind){
  document.querySelectorAll('#wl-seg button').forEach(b=>{ const on=b.dataset.k===kind; b.classList.toggle('on',on); b.setAttribute('aria-pressed',on);
    if(on){ const t=b.closest('.wl-tabs'); t.scrollLeft=b.offsetLeft-(t.clientWidth-b.offsetWidth)/2; } });   // keep it in view on a phone
  try{ localStorage.setItem('lastList', kind); }catch(e){}
}
async function openListSheet(kind){
  if(!kind) try{ kind=localStorage.getItem('lastList'); }catch(e){}      // the one you looked at last
  wlKind = WL_META[kind] ? kind : 'watch'; wlQ.value=''; document.getElementById('wl-desc').textContent='';
  wlGrey={}; wlHead(wlKind); wlList.innerHTML='';
  // Fill the sheet first, then slide it up: nothing jumps on the way. If the
  // rows take longer than a moment, open anyway and let them arrive.
  const slow=new Promise(r=>setTimeout(()=>r(false),160));
  if(!await Promise.race([wlLoad(wlKind), slow]) && !wlList.innerHTML) wlList.innerHTML='<div class="wl-empty">Loading…</div>';
  watchlistOpen=true;
  requestAnimationFrame(()=>document.getElementById('wl-overlay').classList.add('open'));
}
document.querySelectorAll('#wl-seg button').forEach(b=>b.onclick=async ()=>{
  if(b.dataset.k===wlKind) return;
  wlKind=b.dataset.k; wlHead(wlKind);        // the search stays, so you can look for a film list by list
  wlList.classList.add('swap');
  await Promise.all([new Promise(r=>setTimeout(r,160)), wlLoad(wlKind)]);
  wlList.classList.remove('swap');
});
function closeWatchlist(){
  watchlistOpen=false; wlQ.blur();
  document.getElementById('wl-overlay').classList.remove('open');
}
function wlEscape(){ if(wlQ.value){ wlQ.value=''; wlDraw(); } else closeWatchlist(); }   // Esc clears the search first
function wlRecount(){
  const left=wlItems.filter(m=>!m._done).length, found=wlMatches.filter(m=>!m._done).length;
  document.getElementById('wl-desc').textContent = !wlItems.length ? '' :
    (wlQ.value.trim() ? found.toLocaleString()+' of ' : '')+left.toLocaleString()+(left===1?' film ':' films ')+WL_META[wlKind].desc+'. Click a title to open it on TMDb.';
}
function wlDraw(){                 // draw the list from the top, for whatever is in the search field
  const words=wlPlain(wlQ.value).split(/\s+/).filter(Boolean);
  wlMatches = words.length ? wlItems.filter(m=>words.every(w=>m._find.includes(w))) : wlItems;
  if(wlPosterObserver) wlPosterObserver.disconnect();
  wlList.innerHTML=''; wlList.scrollTop=0; wlDrawn=0; wlRecount();
  if(!wlItems.length){ wlList.innerHTML='<div class="wl-empty">'+WL_META[wlKind].empty+'</div>'; return; }
  if(!wlMatches.length){ wlList.innerHTML='<div class="wl-empty">No film here matches “'+esc(wlQ.value.trim())+'”.</div>'; return; }
  wlMore();
}
function wlMore(){
  if(wlDrawn>=wlMatches.length) return;
  wlList.insertAdjacentHTML('beforeend', wlMatches.slice(wlDrawn,wlDrawn+WL_CHUNK).map(wlRow).join(''));
  wlDrawn=Math.min(wlDrawn+WL_CHUNK, wlMatches.length);
  wlList.querySelectorAll('img.wl-thumb:not(.in)').forEach(wlFadeIn);
  lazyPosters();
}
function wlFadeIn(img){ if(img.complete && img.naturalWidth) img.classList.add('in'); else img.onload=()=>img.classList.add('in'); }
function wlRow(m){
  const K=WL_META[wlKind];
  const genres=(m.genres||'').split(',').map(g=>g.trim()).filter(g=>g&&g!=='-').map(esc).join(' · ');
  const meta=[genres, m.director?esc(m.director):''].filter(Boolean).join(' · ');
  const thumb=m.poster ? '<img class="wl-thumb" loading="lazy" src="'+escAttr(thumbUrl(m.poster))+'" alt="">'
                       : '<div class="wl-thumb" data-pid="'+m.id+'">'+WL_FILM+'</div>';
  return '<div class="wl-item'+(m._done?' done':'')+'" data-id="'+m.id+'">'+thumb+
    '<div class="wl-info">'+
      '<div class="wl-row1"><a class="wl-t" href="'+escAttr(tmdbUrl(m))+'" target="_blank" rel="noopener" title="Open on TMDb">'+
          esc(m.title)+(m.year?' <span class="yr">('+esc(String(m.year))+')</span>':'')+'</a>'+
        (K.remove?'<div class="wl-ic"><button class="wl-rm" aria-label="'+K.remove[1]+'" title="'+K.remove[1]+'">'+TRASH_SVG+'</button></div>':'')+'</div>'+
      '<div class="wl-g">'+meta+'</div>'+
      '<div class="wl-watch"><span class="lbl">'+K.ask+'</span>'+K.moves.map(t=>
        '<button class="wl-vb '+WL_MOVE[t][0]+'" data-to="'+t+'">'+WL_MOVE[t][1]+'</button>').join('')+'<span class="wl-msg" role="status"></span></div>'+
      '<div class="wl-done"><span class="wl-what" role="status">'+esc(m._done||'')+'</span><button class="wl-undo">Undo</button></div>'+
    '</div></div>';
}
wlList.addEventListener('scroll', ()=>{ if(wlList.scrollTop+wlList.clientHeight > wlList.scrollHeight-900) wlMore(); }, {passive:true});
wlQ.addEventListener('input', wlDraw);
wlList.addEventListener('click', e=>{
  const b=e.target.closest('button'), it=e.target.closest('.wl-item'); if(!b||!it) return;
  const m=wlItems.find(x=>x.id===+it.dataset.id); if(!m) return;
  const rm=WL_META[wlKind].remove;
  if(b.classList.contains('wl-vb')) wlAct(it, m, '/api/setstatus',
    {movie:{id:m.id,title:m.title,year:m.year,genres:m.genres,link:m.link}, status:b.dataset.to}, 'Moved to '+STAT_LABEL[b.dataset.to]);
  else if(b.classList.contains('wl-rm')) wlAct(it, m, '/api/wl-remove', {id:m.id, list:rm[0]}, rm[2]);
  else if(b.classList.contains('wl-undo')) wlUndo(it, m);
});
function thumbUrl(u){ return String(u).replace('/t/p/w500/','/t/p/w154/'); }   // small picture for a small row
async function wlPost(it, url, body){       // -> the answer, or null if it wasn't saved
  if(it.dataset.busy) return null;
  it.dataset.busy='1'; it.querySelector('.wl-msg').textContent='';
  let d=null;
  try{ const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
       d=await r.json(); if(!r.ok || !d.ok) d=null; }catch(e){ d=null; }
  delete it.dataset.busy;
  if(d && d.stats) setTally(d.stats);
  return d;
}
/* The film moves right away, but its row stays, greyed out, with an Undo
   button. The row is gone the next time the window is opened. */
async function wlAct(it, m, url, body, what){
  const kind=wlKind, shown=wlItems, d=await wlPost(it, url, body);
  if(!d){ it.querySelector('.wl-msg').textContent='That didn’t save. Please try again.'; return; }
  m._done=what; m._undo=d.undo||'';          // kept with the film, so searching doesn't lose it
  wlKeep(kind, m, shown);
  it.querySelector('.wl-what').textContent=what;
  it.classList.add('done'); wlRecount();
  it.querySelector('.wl-undo').focus({preventScroll:true});
}
async function wlUndo(it, m){
  const g=wlGrey[wlKind], d=await wlPost(it,'/api/list-undo',{undo:m._undo});
  if(!d){ it.querySelector('.wl-what').textContent='Couldn’t undo. Please try again.'; return; }
  m._done=m._undo=null; if(g) g.films.delete(m.id);
  it.classList.remove('done'); wlRecount();
}
function lazyPosters(){
  const ph=document.querySelectorAll('#wl-list .wl-thumb[data-pid]'); if(!ph.length) return;
  if(wlPosterObserver) wlPosterObserver.disconnect();
  wlPosterObserver=new IntersectionObserver((ents,obs)=>{
    ents.forEach(async e=>{
      if(!e.isIntersecting) return;
      const el=e.target, pid=el.dataset.pid; obs.unobserve(el); el.removeAttribute('data-pid');
      try{ const d=await (await fetch('/api/poster?id='+pid)).json();
        if(d.poster){ const m=wlItems.find(x=>x.id===+pid); if(m) m.poster=d.poster;
          const img=new Image(); img.className='wl-thumb'; img.alt=''; img.src=thumbUrl(d.poster); el.replaceWith(img); wlFadeIn(img); } }catch(e){}
    });
  }, {root:document.getElementById('wl-list'), rootMargin:'250px'});
  ph.forEach(el=>wlPosterObserver.observe(el));
}
document.getElementById('wl-close').onclick = closeWatchlist;
document.getElementById('wl-grip').onclick = closeWatchlist;
document.getElementById('wl-overlay').onclick = e=>{ if(e.target.id==='wl-overlay') closeWatchlist(); };

/* ---- Movie night: lights off, projector on ---- */
let nightOn=false, nightPicks=[], nightIdx=-1, nightParty=new Set();
try{ nightParty=new Set(JSON.parse(localStorage.getItem('nightParty')||'[]')); }catch(e){}
function nightToggle(){
  nightOn=!nightOn;
  document.body.classList.toggle('night', nightOn);
  document.getElementById('night-switch').classList.toggle('on', nightOn);
  document.getElementById('flipwrap').style.display = nightOn?'none':'';
  document.getElementById('night-wrap').hidden = !nightOn;
  if(nightOn){ projIdle(); refreshFriends(); }
}
function projIdle(){
  nightPicks=[]; nightIdx=-1;
  const btn=document.getElementById('night-pick'); btn.textContent='Start the projector'; btn.disabled=false;
  document.getElementById('night-note').textContent='';
  const el=document.getElementById('proj'); el.classList.remove('roll');
  el.innerHTML='<div class="pidle">The lights are off. Choose who’s watching tonight, then start the projector. Tastebuds picks one film for all of you.</div>';
}
function renderNightParty(){
  const row=document.getElementById('night-party'); if(!row) return;
  nightParty=new Set([...nightParty].filter(n=>friends.some(f=>f.name===n)));
  try{ localStorage.setItem('nightParty', JSON.stringify([...nightParty])); }catch(e){}
  row.innerHTML='<span class="np-lbl">Tonight:</span><button class="npf you" tabindex="-1">You</button>'+
    friends.map(f=>'<button class="npf'+(nightParty.has(f.name)?' on':'')+'" data-n="'+escAttr(f.name)+'" title="'+
      (f.model?'Tastebuds knows their taste well':'Tastebuds compares films with the ones they liked')+'">'+esc(f.name)+
      '<span class="npx" title="Remove '+escAttr(f.name)+' and their imported file">&times;</span></button>').join('')+
    '<button class="ghost" id="night-add">Add a buddy</button>';
  row.querySelectorAll('.npf[data-n]').forEach(b=>b.onclick=(e)=>{
    const n=b.dataset.n, x=b.querySelector('.npx');
    if(e.target===x){                                    // the little x: two taps to remove
      if(x.classList.contains('arm')){
        removeFriend(n).then(()=>{ if(nightPicks.length) projIdle(); });
      } else {
        x.classList.add('arm'); x.textContent='Remove?';
        setTimeout(()=>{ if(x.isConnected){ x.classList.remove('arm'); x.innerHTML='&times;'; } }, 2600);
      }
      return;
    }
    if(nightParty.has(n)) nightParty.delete(n); else nightParty.add(n);
    const had=nightPicks.length; renderNightParty(); if(had) projIdle();   // party changed -> picks are stale
  });
  const add=document.getElementById('night-add');
  if(add) add.onclick=()=>document.getElementById('friend-file').click();
}
function tierLine(p){
  const k=p.scores?Object.keys(p.scores).length:1;
  if(p.tier===0) return k>1?"On everyone's watchlist":"On your watchlist";
  if(p.tier>=k) return "A new find that isn't on anyone's watchlist yet";
  return 'On '+(k-p.tier)+' of '+k+' watchlists'+(p.on&&p.on.length?' — '+p.on.map(esc).join(', '):'');
}
function project(p){
  const el=document.getElementById('proj');
  el.classList.remove('roll'); void el.offsetWidth;
  const scores=p.scores?Object.entries(p.scores).map(([n,v])=>esc(n)+' '+Math.round(v*100)+'%').join(' · '):'';
  const whys=p.why?Object.entries(p.why).map(([n,w])=>'<div class="pwhy"><b>'+esc(n)+'</b> — '+esc(w)+'</div>').join(''):'';
  const poster=p.poster?'<img class="pp" src="'+escAttr(p.poster)+'" alt="">'
                       :'<div class="pp-ph" id="proj-poster-ph">'+WL_FILM+'</div>';
  const genres=Array.isArray(p.genres)?p.genres.join(' · '):String(p.genres||'');
  el.innerHTML=poster+
    '<h1>'+esc(p.title)+' <span class="yr">('+esc(String(p.year||''))+')</span></h1>'+
    (genres?'<div class="pmeta">'+esc(genres)+'</div>':'')+
    '<div class="ptier">'+tierLine(p)+'</div>'+
    (scores?'<div class="pscores">'+scores+tip(NIGHT_TIP)+
      (p.weakest&&Object.keys(p.scores).length>1?'<br>Least excited: '+esc(p.weakest)+(p.floored?', who may not enjoy this one':''):'')+'</div>':'')+
    whys+
    (p.link?'<div class="pmeta" style="margin-top:10px"><a href="'+escAttr(p.link)+'" target="_blank" rel="noopener">Open on TMDb</a></div>':'');
  el.classList.add('roll');
  if(!p.poster && p.id){
    fetch('/api/poster?id='+p.id).then(r=>r.json()).then(d=>{
      if(d.poster){ p.poster=d.poster;
        const ph=document.getElementById('proj-poster-ph');
        if(ph && nightPicks[nightIdx]===p){ const img=new Image(); img.className='pp'; img.alt=''; img.src=d.poster; ph.replaceWith(img); } }
    }).catch(()=>{});
  }
}
async function nightPick(){
  const btn=document.getElementById('night-pick'), note=document.getElementById('night-note');
  if(nightPicks.length){
    nightIdx=(nightIdx+1)%nightPicks.length; project(nightPicks[nightIdx]);
    note.textContent = nightIdx===nightPicks.length-1 ? 'That’s the last one. Next pick starts again from the first.' : '';
    return;
  }
  btn.disabled=true; note.textContent='The projector is warming up…';
  let d=null;
  try{ d=await (await fetch('/api/movie-night',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({party:[...nightParty], n:12, combine:nightCombine, model:modelPref})})).json(); }catch(e){}
  btn.disabled=false;
  if(!d||!d.ok){ note.textContent=(d&&d.error)?String(d.error):'The projector jammed. Please try again.'; return; }
  nightPicks=(d.data&&d.data.picks)||[]; nightIdx=-1;
  if(!nightPicks.length){
    document.getElementById('proj').innerHTML='<div class="pidle">'+esc((d.data&&d.data.message)||'Nothing to pick from yet. Add a few films to your watchlists first.')+'</div>';
    note.textContent=''; return;
  }
  note.textContent=(d.data.filtered_by_providers?'Limited to your streaming services. ':'')+
    ((d.data.missing&&d.data.missing.length)?('Not included, because their file is missing: '+d.data.missing.map(esc).join(', ')+'.'):'');
  btn.textContent='Next pick';
  nightIdx=0; project(nightPicks[0]);
}
/* ---- Pair a phone (off until switched on here) ---- */
function renderPair(d){
  const qr=document.getElementById('pair-qr'), u=document.getElementById('pair-url');
  const on=!!(d && d.url);
  document.getElementById('pair-off').hidden = on;
  document.getElementById('pair-stop').hidden = !(on && d.can_toggle);
  document.getElementById('pair-auto-row').hidden = !(d && (d.can_toggle || !on));   // not for --lan
  document.getElementById('pair-auto').checked = !!(d && d.autostart);
  if(on){
    qr.innerHTML=d.svg;
    u.innerHTML=esc(d.url)+(d.alt?('<br><span style="opacity:.65">not opening? try '+esc(d.alt)+'</span>'):'');
  } else { qr.innerHTML=''; u.textContent=''; }
}
async function openPair(){
  document.getElementById('pair-overlay').classList.add('open');
  document.getElementById('pair-err').textContent='';
  document.getElementById('pair-off').hidden=true;
  document.getElementById('pair-stop').hidden=true;
  document.getElementById('pair-auto-row').hidden=true;
  const qr=document.getElementById('pair-qr'), u=document.getElementById('pair-url');
  qr.innerHTML='<div class="note">…</div>'; u.textContent='';
  try{ renderPair(await (await fetch('/api/pair')).json()); }
  catch(e){ qr.innerHTML=''; u.textContent='Could not load the pairing code.'; }
}
async function pairSwitch(on){
  const err=document.getElementById('pair-err'), b=document.getElementById(on?'pair-on':'pair-stop');
  err.textContent=''; b.disabled=true;
  try{
    const d=await (await fetch(on?'/api/pair/enable':'/api/pair/disable',{method:'POST'})).json();
    if(!d.ok) err.textContent=d.message||'Something went wrong.';
    renderPair(d);
  }catch(e){ err.textContent='Could not reach Tastebuds.'; }
  b.disabled=false;
}
document.getElementById('pair-btn').onclick = openPair;
document.getElementById('pair-on').onclick = ()=>pairSwitch(true);
document.getElementById('pair-stop').onclick = ()=>pairSwitch(false);
document.getElementById('pair-auto').onchange = async e=>{
  const cb=e.target, err=document.getElementById('pair-err'); err.textContent='';
  try{
    const d=await (await fetch('/api/pair/autostart',{method:'POST',body:JSON.stringify({on:cb.checked})})).json();
    if(!d.ok) throw new Error(d.error||'');
    cb.checked=!!d.autostart;
  }catch(x){ cb.checked=!cb.checked; err.textContent='Could not save that setting.'; }
};
/* ---- About ---- */
async function openAbout(){
  document.getElementById('about-overlay').classList.add('open');
  try{
    const d=await (await fetch('/api/about')).json();
    document.getElementById('about-ver').textContent=d.version||'';
    document.getElementById('about-data').hidden=!d.can_open;
    document.getElementById('about-update').hidden=!d.update;      // the computer updates itself; phones don't
    if(d.update && d.update.state!=='idle') updFollow(d.update);   // pick up a download already under way
    document.getElementById('about-dir').textContent=d.data_dir||'';
    const logo=document.getElementById('about-tmdb-logo');
    if(d.tmdb_logo){ logo.src='/tmdb-logo.svg'; logo.hidden=false; }
  }catch(e){}
}
/* Updates: Check for updates -> Download -> Install. Nothing is contacted
   until the button is pressed. */
let updNext=updCheck, updTimer=null;     // what the button does next
function updShow(msg, label, next, o){
  o=o||{};
  document.getElementById('upd-msg').innerHTML=msg;
  const b=document.getElementById('upd-btn'), bar=document.getElementById('upd-bar'), l=document.getElementById('upd-link');
  b.hidden=!label; b.textContent=label||''; b.disabled=!next; updNext=next||null;
  b.className='pbtn '+(o.primary?'primary':'cancel');
  bar.hidden=o.progress==null; if(o.progress!=null) bar.firstElementChild.style.width=o.progress+'%';
  if(o.page) l.href=o.page;
  l.hidden=!o.link; if(o.link) l.textContent=o.link;
}
async function updPost(path){ return (await fetch('/api/update/'+path,{method:'POST'})).json(); }
async function updCheck(){
  updShow('','Checking…');
  let d; try{ d=await updPost('check'); }catch(e){ d={ok:false,error:'Couldn’t check for updates. Please try again.'}; }
  if(!d.ok){ updShow(esc(d.error),'Try again',updCheck,{page:d.page,link:d.page?'Open the download page':''}); return; }
  if(!d.newer){ updShow('Tastebuds is up to date.','Check again',updCheck); return; }
  const head='<b>Tastebuds '+esc(d.latest)+'</b> is available. You have '+esc(d.current)+'.';
  if(d.can_install) updShow(head,'Download update'+(d.size?' ('+Math.max(1,Math.round(d.size/1e6))+' MB)':''),updDownload,{primary:true,page:d.page,link:'What’s new'});
  else updShow(head+' This copy runs from its code folder. To update it, run <code>git pull</code> there, or download the app.','Check again',updCheck,{page:d.page,link:'Open the download page'});
}
async function updDownload(){
  updShow('Starting the download…','',null,{progress:0});
  let d; try{ d=await updPost('download'); }catch(e){ d={ok:false,error:'Couldn’t start the download. Please try again.'}; }
  if(!d.ok){ updShow(esc(d.error),'Try again',updCheck); return; }
  updPoll();
}
function updPoll(){
  clearTimeout(updTimer);
  updTimer=setTimeout(async ()=>{
    try{ updFollow(await (await fetch('/api/update/status')).json()); }catch(e){ updPoll(); }
  }, 500);
}
const UPD_MAC=/Mac/.test(navigator.platform);
function updFollow(u){
  if(u.state==='downloading'){
    const pc=u.total?Math.min(100,Math.round(100*u.done/u.total)):0;
    updShow('Downloading Tastebuds '+esc(u.version)+'… '+pc+'%','',null,{progress:pc}); updPoll();
  } else if(u.state==='ready'){
    updShow('<b>Tastebuds '+esc(u.version)+'</b> is ready to install. Tastebuds will close, and '+
      (UPD_MAC ? 'a window will open. Drag Tastebuds onto the Applications folder, choose <b>Replace</b>, then open Tastebuds again.'
               : 'the installer will open. Follow its steps, and Tastebuds opens again at the end.')+
      ' Your ratings stay where they are.','Install update',updInstall,{primary:true});
  } else if(u.state==='error'){
    updShow(esc(u.error||'The download didn’t finish.'),'Try again',updCheck);
  } else if(u.state==='installing'){
    updShow('Opening the installer. Tastebuds is closing…','');
  }
}
async function updInstall(){
  updShow('Opening the installer. Tastebuds is closing…','');
  let d=null; try{ d=await updPost('install'); }catch(e){}
  if(d && !d.ok) updShow(esc(d.error),'Try again',updCheck);
}
document.getElementById('upd-btn').onclick = ()=>{ if(updNext) updNext(); };
document.getElementById('about-btn').onclick = openAbout;
document.getElementById('about-open').onclick = ()=>fetch('/api/open-data-folder',{method:'POST'});
document.getElementById('close-about').onclick = ()=>document.getElementById('about-overlay').classList.remove('open');
document.getElementById('about-overlay').onclick = e=>{ if(e.target.id==='about-overlay') document.getElementById('about-overlay').classList.remove('open'); };
document.getElementById('close-pair').onclick = ()=>document.getElementById('pair-overlay').classList.remove('open');
document.getElementById('pair-overlay').onclick = e=>{ if(e.target.id==='pair-overlay') document.getElementById('pair-overlay').classList.remove('open'); };

document.getElementById('night-switch').onclick = nightToggle;
document.getElementById('night-pick').onclick = nightPick;
let nightCombine='least_misery';
try{ const c=localStorage.getItem('nightCombine');
  if(['least_misery','average','avg_no_misery'].indexOf(c)>=0) nightCombine=c; }catch(e){}
(function(){
  const seg=document.getElementById('night-combine');
  seg.querySelectorAll('button').forEach(b=>{
    b.classList.toggle('on', b.dataset.c===nightCombine);
    b.onclick=()=>{
      nightCombine=b.dataset.c;
      seg.querySelectorAll('button').forEach(x=>x.classList.toggle('on', x===b));
      try{ localStorage.setItem('nightCombine', nightCombine); }catch(e){}
      if(nightPicks.length) projIdle();    // strategy changed -> re-roll under the new rule
    };
  });
})();

/* ---- First-run onboarding ---- */
let onbSeed=null, onbSteps=[], onbIdx=0, onboardingActive=false, onbSearchTimer=null;
function onbShow(){
  document.querySelectorAll('#onb-overlay .onb-step').forEach(s=>s.classList.remove('on'));
  const el=document.getElementById('onb-'+onbSteps[onbIdx]); if(el) el.classList.add('on');
  document.getElementById('onb-dots').innerHTML = onbSteps.map((s,i)=>'<span class="odot'+(i<=onbIdx?' on':'')+'"></span>').join('');
  document.getElementById('onb-dots').style.visibility = onbSteps.length>1 ? '' : 'hidden';
  document.getElementById('onb-count').textContent = onbSteps.length>1 ? 'Step '+(onbIdx+1)+' of '+onbSteps.length : '';
}
function onbNext(){ if(onbIdx<onbSteps.length-1){ onbIdx++; onbShow(); } }
function onbBack(){ if(onbIdx>0){ onbIdx--; onbShow(); } else onbCloseOverlay(); }
function openKeyEntry(){ onbOpen(true); onbSteps=['key']; onbIdx=0; onbShow(); }   // the key step on its own
function onbOpen(showKey){
  onbSteps = showKey ? ['welcome','key','channel','rate'] : ['welcome','channel','rate'];
  onbIdx=0; onbSeed=null;
  document.getElementById('onb-create').disabled=true;
  document.getElementById('onb-picked').textContent='';
  document.getElementById('onb-res').innerHTML='';
  document.getElementById('onb-key-input').value='';
  document.getElementById('onb-q').value='';
  document.getElementById('onb-overlay').classList.add('open');
  onbShow();
}
function onbCloseOverlay(){ document.getElementById('onb-overlay').classList.remove('open'); onboardingActive=false; }

async function onbSaveKey(){
  const err=document.getElementById('onb-key-err');
  const key=document.getElementById('onb-key-input').value.trim();
  if(!key){ err.textContent='Paste your key to continue.'; return; }
  err.textContent='Checking…';
  let d; try{ d=await (await fetch('/api/set-key',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({key:key})})).json(); }
  catch(e){ err.textContent='Could not reach the app. Is it still running?'; return; }
  if(!d.ok){ err.textContent=d.error||'That key didn’t work.'; return; }
  err.textContent='';
  if(onbSteps.length===1){ onbCloseOverlay(); loadNext(); } else onbNext();
}
async function onbSearch(){
  const q=document.getElementById('onb-q').value.trim(), box=document.getElementById('onb-res');
  if(!q){ box.innerHTML=''; return; }
  let d; try{ d=await (await fetch('/api/search-movie?q='+encodeURIComponent(q))).json(); }catch(e){ return; }
  const list=d.results||[];
  box.innerHTML=list.map((m,i)=>'<div class="pk" data-i="'+i+'"><span>'+esc(m.title)+'</span><span class="meta">'+(m.year||'')+(m.rating?(' · '+m.rating+' ★'):'')+'</span></div>').join('');
  box.querySelectorAll('.pk').forEach(el=>el.onclick=()=>{
    onbSeed=list[+el.dataset.i];
    document.getElementById('onb-q').value=onbSeed.title; box.innerHTML='';
    document.getElementById('onb-picked').textContent='Selected: '+onbSeed.title+(onbSeed.year?(' ('+onbSeed.year+')'):'');
    document.getElementById('onb-create').disabled=false;
  });
}
async function onbCreate(){
  if(!onbSeed) return;
  const btn=document.getElementById('onb-create'); btn.disabled=true; btn.textContent='Creating…';
  const ch={kind:'movie', name:'More like '+onbSeed.title, enabled:true, movie_id:onbSeed.id, movie_title:onbSeed.title, style:'custom', sort:'popularity.desc', vote_count_gte:0, vote_avg_gte:0};
  try{ await fetch('/api/channels',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({channels:[ch]})}); }catch(e){}
  const mv={id:onbSeed.id, title:onbSeed.title, year:onbSeed.year||'', genres:'', link:'https://www.themoviedb.org/movie/'+onbSeed.id};
  try{ const r=await fetch('/api/rate',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({rating:3, movie:mv, stack:false})}); const d=await r.json(); if(d.stats) setTally(d.stats); }catch(e){}
  btn.textContent='Create channel';
  onbNext();
}
function onbFinish(){ onbCloseOverlay(); loadNext(); nextRec(); }
function onbSetupSelf(){ onbCloseOverlay(); loadNext(); openSettings(); }

document.getElementById('onb-start').onclick = onbNext;
document.getElementById('onb-key-continue').onclick = onbSaveKey;
document.getElementById('onb-key-back').onclick = onbBack;
document.getElementById('onb-key-input').addEventListener('keydown', e=>{ if(e.key==='Enter') onbSaveKey(); });
document.getElementById('onb-q').oninput = ()=>{ clearTimeout(onbSearchTimer); onbSearchTimer=setTimeout(onbSearch,260); };
document.getElementById('onb-create').onclick = onbCreate;
document.getElementById('onb-self').onclick = onbSetupSelf;
document.getElementById('onb-rate-back').onclick = onbBack;
document.getElementById('onb-finish').onclick = onbFinish;
document.getElementById('onb-overlay').onclick = e=>{ if(e.target.id==='onb-overlay'){ onbCloseOverlay(); loadNext(); } };

(async function boot(){
  let st={}; try{ st=await (await fetch('/api/state')).json(); }catch(e){}
  showWhere(st.where); onComputer=!!st.local;
  document.getElementById('pair-btn').hidden = !st.local;   // the computer itself pairs; phones don't
  onboardingActive = !!st.needs_onboarding;   // only on a genuinely fresh install
  if(onboardingActive){ onbOpen(!st.has_key); } else { loadNext(); }
  try { recProfile = localStorage.getItem('recProfile') || 'you'; } catch(e){}
  await refreshFriends();
  const sel = document.getElementById('profile-select'); if(sel) sel.value = recProfile;
  if(!onboardingActive) nextRec();
})();
</script>
</body></html>
"""


# --------------------------------------------------------------------------
# HTTP server
# --------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _host_ok(self):
        # Accept only loopback Host headers — or, in LAN mode, our advertised
        # numeric LAN IP. This closes DNS-rebinding: a remote page can re-point
        # its own hostname at this machine, but its requests still carry Host:
        # that-hostname, so they're rejected here before anything runs.
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
        if host in ("", "127.0.0.1", "localhost", "::1"):
            return True
        return LAN_MODE and host in {h for h in (LAN_IP, LAN_HOST) if h}

    def _is_local_peer(self):
        return self.client_address[0] in ("127.0.0.1", "::1")

    def _token_ok(self):
        # The local window carries TOKEN; paired devices carry PAIR_TOKEN
        # (identical when the server was started with --lan).
        t = self.headers.get("X-Token") or ""
        if t == TOKEN:
            return True
        return bool(LAN_MODE and PAIR_TOKEN and t == PAIR_TOKEN)

    def do_GET(self):
        if not self._host_ok():
            self._send(403, json.dumps({"error": "forbidden"}))
            return
        from urllib.parse import urlparse, parse_qs
        p = urlparse(self.path)
        if p.path in ("/", "/index", "/index.html"):
            if not self._is_local_peer():   # LAN visitors must present the pairing token
                if not (LAN_MODE and PAIR_TOKEN and parse_qs(p.query).get("t", [""])[0] == PAIR_TOKEN):
                    self._send(403, "<html><body style='font-family:sans-serif;padding:40px'>"
                                    "<h3>Tastebuds</h3><p>This device isn't paired. On the computer "
                                    "running Tastebuds, click the phone button at the top and scan the code."
                                    "</p></body></html>", "text/html; charset=utf-8")
                    return
            local = self._is_local_peer()
            page = PAGE.replace("__CW_TOKEN__", TOKEN if local else PAIR_TOKEN)
            if not local:                   # phone's manifest link must carry the token
                page = page.replace('href="/manifest.json"', 'href="/manifest.json?t=%s"' % PAIR_TOKEN)
            self._send(200, page, "text/html; charset=utf-8")
            return
        if p.path == "/manifest.json":
            start = "/?t=" + PAIR_TOKEN if (LAN_MODE and PAIR_TOKEN and not self._is_local_peer()
                                            and parse_qs(p.query).get("t", [""])[0] == PAIR_TOKEN) else "/"
            self._send(200, json.dumps({
                "name": "Tastebuds", "short_name": "Tastebuds", "start_url": start,
                "scope": "/", "display": "standalone",
                "background_color": "#f5f5f7", "theme_color": "#f5f5f7",
                "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"},
                          {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"}]}),
                "application/manifest+json")
            return
        if p.path in ("/apple-touch-icon.png", "/icon-192.png", "/icon-512.png", "/favicon.png"):
            name = {"": None, "/apple-touch-icon.png": "icon-180.png", "/favicon.png": "icon-64.png",
                    "/icon-192.png": "icon-192.png", "/icon-512.png": "icon-512.png"}[p.path]
            fp = os.path.join(SCRIPT_DIR, "assets", name)
            if os.path.exists(fp):
                with open(fp, "rb") as f:
                    self._send(200, f.read(), "image/png")
            else:
                self._send(404, json.dumps({"error": "no icon"}))
            return
        if p.path == "/tmdb-logo.svg":
            fp = os.path.join(SCRIPT_DIR, "assets", "tmdb-logo.svg")
            if os.path.exists(fp):
                with open(fp, "rb") as f:
                    self._send(200, f.read(), "image/svg+xml")
            else:
                self._send(404, json.dumps({"error": "no logo"}))
            return
        if not self._token_ok():
            self._send(403, json.dumps({"error": "forbidden"}))
            return
        if p.path == "/api/pair":
            u, ui = pair_url(), pair_url_ip()
            self._send(200, json.dumps({"lan": LAN_MODE, "url": u,
                                        "alt": ui if (u and ui != u) else None,
                                        "svg": qr_svg(u) if u else None,
                                        "can_toggle": self._is_local_peer() and _LAN_SERVER is not None,
                                        "autostart": pair_on_start()}))
            return
        if p.path == "/api/about":
            local = self._is_local_peer()
            self._send(200, json.dumps({
                "version": VERSION,
                "update": update_status() if local else None,
                "data_dir": DATA_DIR if local else None,
                "can_open": local,
                "tmdb_logo": os.path.exists(os.path.join(SCRIPT_DIR, "assets", "tmdb-logo.svg"))}))
            return
        if p.path == "/api/update/status":
            self._send(200, json.dumps(update_status()))
            return
        if self.path.startswith("/api/next"):
            from urllib.parse import urlparse, parse_qs
            sl = parse_qs(urlparse(self.path).query).get("shortlist", ["0"])[0] == "1"
            m = next_candidate(include_shortlist=sl)
            if isinstance(m, dict) and m.get("error"):
                payload = {"error": m["error"], "detail": m.get("detail"), "stats": stats()}
            else:
                if m:
                    m["director"] = fetch_director(m["id"])
                payload = {"movie": m, "stats": stats()}
            self._send(200, json.dumps(payload))
        elif self.path.startswith("/api/channels"):
            gm = genre_map()
            genres = sorted(({"id": k, "name": v} for k, v in gm.items()), key=lambda x: x["name"])
            self._send(200, json.dumps({"channels": load_channels(), "genres": genres}))
        elif self.path.startswith("/api/find"):
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query).get("q", [""])[0]
            self._send(200, json.dumps({"results": find_movies(q)}))
        elif self.path.startswith("/api/search-movie"):
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query).get("q", [""])[0]
            self._send(200, json.dumps({"results": search_movies(q)}))
        elif self.path.startswith("/api/search-person"):
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query).get("q", [""])[0]
            self._send(200, json.dumps({"results": search_people(q)}))
        elif self.path.startswith("/api/search-keyword"):
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query).get("q", [""])[0]
            self._send(200, json.dumps({"results": search_keywords(q)}))
        elif self.path.startswith("/api/state"):
            self._send(200, json.dumps({"needs_onboarding": needs_onboarding(), "has_key": bool(API_KEY),
                                        "where": load_providers(),
                                        "lan": LAN_MODE, "local": self._is_local_peer()}))
        elif self.path.startswith("/api/weights"):
            self._send(200, json.dumps({"weights": load_weights()}))
        elif self.path.startswith("/api/watchlist"):
            self._send(200, json.dumps({"items": get_watchlist()}))
        elif self.path.startswith("/api/not-interested"):
            self._send(200, json.dumps({"items": get_not_interested()}))
        elif self.path.startswith("/api/search-festival"):
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query).get("q", [""])[0]
            try:
                self._send(200, json.dumps({"results": search_festivals(q)}))
            except Exception:
                self._send(200, json.dumps({"results": [], "error": "unreachable"}))
        elif self.path.startswith("/api/festival"):
            from urllib.parse import urlparse, parse_qs
            qs = parse_qs(urlparse(self.path).query)
            self._send(200, json.dumps(festival_status(qs.get("id", [""])[0], qs.get("name", [""])[0][:120],
                                                       retry=qs.get("retry", [""])[0] == "1")))
        elif self.path.startswith("/api/rated"):
            from urllib.parse import urlparse, parse_qs
            st = parse_qs(urlparse(self.path).query).get("status", ["3"])[0]
            st = st if st in ("3", "2", "1", "0") else "3"
            self._send(200, json.dumps({"items": get_rated(st)}))
        elif self.path.startswith("/api/poster"):
            from urllib.parse import urlparse, parse_qs
            pid = parse_qs(urlparse(self.path).query).get("id", [""])[0]
            self._send(200, json.dumps({"poster": fetch_poster(int(pid)) if pid.isdigit() else None}))
        elif self.path.startswith("/api/details"):
            from urllib.parse import urlparse, parse_qs
            pid = parse_qs(urlparse(self.path).query).get("id", [""])[0]
            self._send(200, json.dumps(fetch_details(int(pid)) if pid.isdigit()
                                       else {"poster": None, "overview": ""}))
        elif self.path.startswith("/api/likes"):
            self._send(200, json.dumps({"likes": liked_export()}))
        elif self.path.startswith("/api/share"):
            self._send(200, json.dumps({"share": share_export()}))
        elif self.path.startswith("/api/friends"):
            self._send(200, json.dumps({"friends": friends_info()}))
        elif self.path.startswith("/api/providers"):
            from urllib.parse import urlparse, parse_qs
            prefs = load_providers()
            region = parse_qs(urlparse(self.path).query).get("region", [prefs["region"]])[0]
            self._send(200, json.dumps({"prefs": prefs, "region": (region or "").upper()[:2],
                                        "available": list_providers(region)}))
        else:
            self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        global _last_shown
        if not self._host_ok():
            self._send(403, json.dumps({"error": "forbidden"}))
            return
        length = int(self.headers.get("Content-Length", 0) or 0)
        raw = self.rfile.read(length) if length else b""
        if not self._token_ok():
            self._send(403, json.dumps({"error": "forbidden"}))
            return

        if self.path in ("/api/pair/enable", "/api/pair/disable", "/api/pair/autostart",
                         "/api/open-data-folder", "/api/share/save",
                         "/api/update/check", "/api/update/download", "/api/update/install"):
            if not self._is_local_peer():   # only the computer itself may flip these
                self._send(403, json.dumps({"error": "forbidden"}))
                return
            if self.path == "/api/open-data-folder":
                self._send(200, json.dumps({"ok": open_data_folder()}))
                return
            if self.path == "/api/share/save":
                try:
                    fname = save_share_file(json.loads(raw.decode("utf-8") or "{}").get("name"))
                    self._send(200, json.dumps({"ok": True, "file": fname}))
                except Exception as e:
                    self._send(500, json.dumps({"ok": False, "error": str(e)}))
                return
            if self.path == "/api/update/check":
                self._send(200, json.dumps(check_for_update()))
                return
            if self.path in ("/api/update/download", "/api/update/install"):
                ok, msg = (start_update_download() if self.path.endswith("/download")
                           else install_update())
                self._send(200, json.dumps({"ok": ok, "error": msg, "platform": sys.platform}))
                return
            if self.path == "/api/pair/autostart":
                try:
                    set_pair_on_start(bool(json.loads(raw.decode("utf-8") or "{}").get("on")))
                except Exception as e:
                    self._send(400, json.dumps({"ok": False, "error": str(e)}))
                    return
                self._send(200, json.dumps({"ok": True, "autostart": pair_on_start()}))
                return
            ok, msg = want_pairing(self.path.endswith("/enable"))
            u, ui = pair_url(), pair_url_ip()
            self._send(200, json.dumps({"ok": ok, "message": msg, "lan": LAN_MODE, "url": u,
                                        "alt": ui if (u and ui != u) else None,
                                        "svg": qr_svg(u) if u else None,
                                        "can_toggle": _LAN_SERVER is not None,
                                        "autostart": pair_on_start()}))
            return

        if self.path.startswith("/api/rate"):
            try:
                body = json.loads(raw.decode("utf-8"))
                mid = int(body["movie"]["id"])
                with _io_lock:
                    snap = film_snapshot(mid)
                    record_rating(body["movie"], body["rating"])
                    if body.get("stack", True):   # recommender manages its own undo
                        _action_stack.append({"movie": body["movie"], "snap": snap})
                    ticket = undo_ticket(mid, snap)
            except Exception as e:
                self._send(400, json.dumps({"error": str(e)}))
                return
            self._send(200, json.dumps({"ok": True, "undo": ticket, "stats": stats()}))

        elif self.path.startswith("/api/watchlist"):
            try:
                body = json.loads(raw.decode("utf-8"))
                mid = int(body["movie"]["id"])
                with _io_lock:
                    snap = film_snapshot(mid)
                    # a re-shown shortlist film moves to the watchlist, never duplicates
                    remove_row_by_id(MD_PATH, MD_ID_COL, mid)
                    append_watchlist(body["movie"])
                    if body.get("stack", True):   # recommender manages its own undo
                        _action_stack.append({"movie": body["movie"], "snap": snap})
                    ticket = undo_ticket(mid, snap)
            except Exception as e:
                self._send(400, json.dumps({"error": str(e)}))
                return
            self._send(200, json.dumps({"ok": True, "undo": ticket, "stats": stats()}))

        elif self.path.startswith("/api/not-interested"):
            try:
                body = json.loads(raw.decode("utf-8"))
                ticket = set_status(body["movie"], "not-interested")   # leaves the Not seen list too
            except Exception as e:
                self._send(400, json.dumps({"error": str(e)}))
                return
            self._send(200, json.dumps({"ok": True, "undo": ticket, "stats": stats()}))

        elif self.path.startswith("/api/rec-undo"):
            # reverse the last action taken in the recommender (rate / watch / not-interested)
            try:
                body = json.loads(raw.decode("utf-8"))
                mv = body.get("movie") or {}
                mid = int(mv["id"]); t = body.get("type")
                with _io_lock:
                    if body.get("undo") and redeem_undo(body["undo"]) is not None:
                        pass                      # exact undo: every list as it was
                    elif t == "rate":             # no ticket (app restarted): plain removal
                        remove_row_by_id(MD_PATH, MD_ID_COL, mid)
                    elif t == "watch":
                        remove_row_by_id(WATCHLIST_PATH, WATCH_ID_COL, mid)
                    elif t == "not-interested":
                        remove_row_by_id(NOT_INTERESTED_PATH, NOT_INTERESTED_ID_COL, mid)
                for s in _rec_seen.values():   # let it surface again
                    s.discard(mid)
            except Exception as e:
                self._send(400, json.dumps({"error": str(e)}))
                return
            self._send(200, json.dumps({"ok": True, "stats": stats()}))

        elif self.path.startswith("/api/setstatus"):
            try:
                body = json.loads(raw.decode("utf-8"))
                ticket = set_status(body["movie"], str(body["status"]))
            except Exception as e:
                self._send(400, json.dumps({"error": str(e)}))
                return
            self._send(200, json.dumps({"ok": True, "undo": ticket, "stats": stats()}))

        elif self.path.startswith("/api/list-undo"):
            # the Undo button on a greyed-out row in one of the lists
            try:
                ticket = json.loads(raw.decode("utf-8")).get("undo")
                with _io_lock:
                    done = redeem_undo(ticket) is not None
            except Exception as e:
                self._send(400, json.dumps({"ok": False, "error": str(e)}))
                return
            self._send(200, json.dumps({"ok": done, "stats": stats()}))

        elif self.path.startswith("/api/set-key"):
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
                ok, msg = save_api_key(body.get("key", ""))
            except Exception as e:
                self._send(400, json.dumps({"ok": False, "error": str(e)}))
                return
            self._send(200, json.dumps({"ok": True} if ok else {"ok": False, "error": msg}))

        elif self.path.startswith("/api/wl-remove"):
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
                ticket = remove_from_list(int(body["id"]), str(body.get("list") or "watchlist"))
            except Exception as e:
                self._send(400, json.dumps({"error": str(e)}))
                return
            self._send(200, json.dumps({"ok": True, "undo": ticket, "stats": stats()}))

        elif self.path.startswith("/api/weights"):
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
                w = save_weights(body.get("weights", {}))
            except Exception as e:
                self._send(400, json.dumps({"error": str(e)}))
                return
            self._send(200, json.dumps({"ok": True, "weights": w}))

        elif self.path.startswith("/api/rebuild-cache"):
            ok, data = run_recommender(["--train-only", "--rebuild-cache"])
            self._send(200, json.dumps({"ok": ok, "data": data} if ok else {"ok": False, "error": data}))

        elif self.path.startswith("/api/train"):
            mp = "auto"
            try:
                if raw:
                    c = str(json.loads(raw).get("model") or "")
                    if c in ("auto", "similarity", "linear", "fm"):
                        mp = c
            except Exception:
                pass
            ok, data = run_recommender(["--train-only", "--model", mp])
            self._send(200, json.dumps({"ok": ok, "data": data} if ok else {"ok": False, "error": data}))

        elif self.path.startswith("/api/recommend"):
            n, explore, profile, fresh, mp = 18, 0.3, "you", True, "auto"
            try:
                if raw:
                    body = json.loads(raw)
                    n = int(body.get("n", 18))
                    explore = float(body.get("explore", 0.3))
                    profile = str(body.get("profile") or "you")[:60]
                    fresh = bool(body.get("fresh", True))
                    c = str(body.get("model") or "")
                    if c in ("auto", "similarity", "linear", "fm"):
                        mp = c
            except Exception:
                pass
            seen = _rec_seen.setdefault(profile, set())
            args = ["--source", "discover", "--n", str(n), "--explore", str(explore),
                    "--profile", profile, "--model", mp]
            if fresh and seen:
                args += ["--exclude", ",".join(str(i) for i in list(seen)[:2000])]
            ok, data = run_recommender(args)
            if ok and isinstance(data, dict):
                for r in data.get("recommendations", []):
                    if isinstance(r.get("id"), int):
                        seen.add(r["id"])
            self._send(200, json.dumps({"ok": ok, "data": data} if ok else {"ok": False, "error": data}))

        elif self.path.startswith("/api/movie-night"):
            party, n, combine, mp = [], 8, "least_misery", "auto"
            try:
                if raw:
                    body = json.loads(raw)
                    party = [str(x)[:60] for x in (body.get("party") or [])][:12]
                    n = max(1, min(int(body.get("n", 8)), 20))
                    c = str(body.get("combine") or "")
                    if c in ("least_misery", "average", "avg_no_misery"):
                        combine = c
                    cm = str(body.get("model") or "")
                    if cm in ("auto", "similarity", "linear", "fm"):
                        mp = cm
            except Exception:
                pass
            ok, data = run_recommender(["--movie-night", "--party", json.dumps(party),
                                        "--n", str(n), "--combine", combine, "--model", mp])
            if ok and isinstance(data, dict):
                for p in data.get("picks", []):
                    if isinstance(p.get("id"), int) and not p.get("poster"):
                        p["poster"] = _poster_cached(p["id"]) or ""
            self._send(200, json.dumps({"ok": ok, "data": data} if ok else {"ok": False, "error": data}))

        elif self.path.startswith("/api/import-friend"):
            try:
                info = save_friend(json.loads(raw.decode("utf-8")))
            except Exception as e:
                self._send(400, json.dumps({"error": str(e)}))
                return
            self._send(200, json.dumps({"ok": True, "name": info["name"],
                                        "count": info["count"], "friends": info["friends"]}))

        elif self.path.startswith("/api/remove-friend"):
            name = None
            try:
                if raw:
                    name = json.loads(raw.decode("utf-8")).get("name")
            except Exception:
                name = None
            friends = remove_friend(name)
            self._send(200, json.dumps({"ok": True, "friends": friends}))

        elif self.path.startswith("/api/providers"):
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
                prefs = save_providers(body.get("region", ""), body.get("providers", []))
                with _buf_lock:
                    _buffer.clear()        # apply the new filter to the next card
                _rec_seen.clear()          # and to recommendations
            except Exception as e:
                self._send(400, json.dumps({"error": str(e)}))
                return
            self._send(200, json.dumps({"ok": True, "prefs": prefs}))

        elif self.path.startswith("/api/channels"):
            try:
                body = json.loads(raw.decode("utf-8"))
                clean = [sanitize_channel(c) for c in body.get("channels", []) if isinstance(c, dict)]
                with _io_lock:
                    save_channels(clean)
                with _buf_lock:
                    _buffer.clear()
            except Exception as e:
                self._send(400, json.dumps({"error": str(e)}))
                return
            self._send(200, json.dumps({"ok": True, "channels": clean}))

        elif self.path.startswith("/api/undo"):
            movie = None
            with _io_lock:
                if _action_stack:
                    act = _action_stack.pop()
                    mv = act["movie"]
                    restore_film(int(mv["id"]), act["snap"])   # a Not seen film gets its old entry back
                    _shown_session.discard(mv["id"])
                    _last_shown = mv
                    movie = mv
            self._send(200, json.dumps({"movie": movie, "nothing": movie is None, "stats": stats()}))
        else:
            self._send(404, json.dumps({"error": "not found"}))


def create_server(lan=False, port=None):
    """Prepare data files and return (server, local_url). With lan=True the
    server binds the whole LAN on a stable port with a persistent pairing
    token, so phones' home-screen icons keep working across restarts."""
    global TOKEN, PAIR_TOKEN, LAN_MODE, LAN_IP, LAN_HOST, LAN_PORT
    os.makedirs(DATA_DIR, exist_ok=True)
    load_channels()  # (fresh installs have none yet; onboarding/UI creates the first)
    # one-time migration: dismissed.md -> not-interested.md (keeps your existing data)
    if not os.path.exists(NOT_INTERESTED_PATH) and os.path.exists(NOT_INTERESTED_LEGACY_PATH):
        try:
            os.replace(NOT_INTERESTED_LEGACY_PATH, NOT_INTERESTED_PATH)
        except Exception:
            pass
    ensure_file(MD_PATH, MOVIES_TEMPLATE)
    ensure_file(WATCHLIST_PATH, WATCHLIST_TEMPLATE)
    ensure_file(NOT_INTERESTED_PATH, NOT_INTERESTED_TEMPLATE)
    if lan:
        LAN_MODE = True
        LAN_IP = lan_ip()
        LAN_HOST = lan_hostname()
        LAN_PORT = int(port or LAN_PORT_DEFAULT)
        TOKEN = PAIR_TOKEN = persistent_token()
        server = ThreadingHTTPServer(("0.0.0.0", LAN_PORT), Handler)
    else:
        server = ThreadingHTTPServer(("127.0.0.1", int(port or 0)), Handler)
    local_url = f"http://127.0.0.1:{server.server_address[1]}/"
    return server, local_url


def check_festival(name):
    """python3 tastebuds.py --festival "Sundance Film Festival": what Wikidata
    knows about a festival, without touching your data."""
    hits = search_festivals(name)
    if not hits:
        print("  Nothing found for %r." % name)
        return
    for h in hits:
        print("  %-12s %s (%s)" % (h["id"], h["name"], h["about"]))
    best = next((h for h in hits if h["name"].lower() == name.lower()), hits[0])
    print("\n  Asking Wikidata about %s. This can take a minute..." % best["name"])
    films = festival_films(best["id"], best["name"], patience=300)
    print("  %s: %d films shown, %d nominated, %d awarded" % (
        best["name"], len(films["shown"]), len(films["nominated"]), len(films["won"])))


def main():
    if "--version" in sys.argv:
        print("Tastebuds " + VERSION)
        return
    if "--festival" in sys.argv:
        check_festival(" ".join(sys.argv[sys.argv.index("--festival") + 1:]) or "Sundance Film Festival")
        return
    lan = ("--lan" in sys.argv) or os.environ.get("TASTEBUDS_LAN") == "1"
    port = None
    if "--port" in sys.argv:
        try:
            port = int(sys.argv[sys.argv.index("--port") + 1])
        except Exception:
            pass
    if not API_KEY:
        print("\n  Note: no TMDb API key found.")
        print("        Paste it in the app, put it in %s, or run:" % KEY_PATH)
        print("          export TMDB_API_KEY=your_key_here")
        print("        Free key: https://www.themoviedb.org/settings/api")
        print("        Starting anyway so you can see the UI.\n")
    server, url = create_server(lan=lan, port=port)
    if start_saved_pairing():
        print("  Pairing is on (Pair a phone > 'Keep pairing on when Tastebuds starts').")
    print(f"  Rating UI running at {url}")
    if lan:
        print(f"  LAN pairing on:      {pair_url()}")
        print("  (open 'Pair a phone' in the UI for a QR code)")
    print("  (a browser tab should open; press Ctrl+C here to stop)\n")
    threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n  Stopped. Ratings are in movies.md, saved titles in watchlist.md.\n")
        server.shutdown()


if __name__ == "__main__":
    main()
