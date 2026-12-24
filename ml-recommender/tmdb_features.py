#!/usr/bin/env python3
"""
tmdb_features.py — fetch + cache TMDb metadata used as ML features.

Only the standard library is used here. Metadata for each movie id is fetched
once from TMDb (movie details + keywords + credits) and cached to
`features_cache.json`, so repeat runs are offline and fast.

The fetcher is injectable (`fetch=`) so the pipeline can be tested without
network access.
"""

import os
import json
import time
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

TMDB_API = "https://api.themoviedb.org/3"
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)  # the movies/ folder


FETCH_WORKERS = 6    # films looked up at the same time (TMDb allows about 40 requests a second)


def resolve_api_key(data_root=None):
    """The TMDb key: the environment variable, else tmdb_key.txt in the data
    folder (where the app saves it), else one sitting next to the code."""
    key = os.environ.get("TMDB_API_KEY", "").strip()
    if key:
        return key
    folders = ([data_root] if data_root else []) + [ROOT, HERE]
    for p in (os.path.join(d, "tmdb_key.txt") for d in folders):
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8") as f:
                return f.read().strip()
    return ""


def _http_fetch(movie_id, api_key):
    """Default network fetcher: one call with appended sub-resources."""
    params = {"api_key": api_key, "append_to_response": "keywords,credits", "language": "en-US"}
    url = f"{TMDB_API}/movie/{movie_id}?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "ml-recommender/1.0"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == 3:    # 429 = "slow down": wait, then retry
                raise
            time.sleep(1.0 + attempt)


def _write_cache(path, cache):
    """Write atomically, so a crash or a second reader never sees half a file."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".tmp_", suffix=".swap")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False, indent=0)
        for i in range(8):            # Windows can lock the target for a moment
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if i == 7:
                    raise
                time.sleep(0.05 * (i + 1))
    except Exception:
        try:
            os.remove(tmp)
        except Exception:
            pass
        raise


def normalize(raw):
    """Reduce a raw TMDb movie payload to the fields we featurize on."""
    kws = [k["name"].lower() for k in raw.get("keywords", {}).get("keywords", [])]
    credits = raw.get("credits", {})
    director = next((c["name"] for c in credits.get("crew", []) if c.get("job") == "Director"), None)
    cast = [c["name"] for c in credits.get("cast", [])[:5]]
    return {
        "keywords": kws,
        "director": director,
        "cast": cast,
        "lang": raw.get("original_language"),
        "runtime": raw.get("runtime") or 0,
        "vote_average": raw.get("vote_average") or 0.0,
        "popularity": raw.get("popularity") or 0.0,
        "poster_path": raw.get("poster_path"),
        "overview": raw.get("overview") or "",
    }


def get_features(ids, cache_path, api_key=None, allow_network=True, fetch=None):
    """Return {id: metadata}. Fetches only ids missing from the cache."""
    fetch = fetch or _http_fetch
    cache = {}
    if os.path.exists(cache_path):
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                cache = json.load(f)
        except Exception:
            cache = {}

    def needs(i):
        e = cache.get(str(i))
        return e is None or (isinstance(e, dict) and e.get("_error"))

    todo = [i for i in ids if needs(i)]
    if todo and allow_network and api_key:
        def look_up(i):
            try:
                return normalize(fetch(i, api_key))
            except Exception:
                return {"_error": True}          # mark failed; retried on a later run

        with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as pool:
            for i, entry in zip(todo, pool.map(look_up, todo)):
                cache[str(i)] = entry
        _write_cache(cache_path, cache)

    # strip failure markers so callers just see "no metadata"
    return {int(k): ({} if (isinstance(v, dict) and v.get("_error")) else v) for k, v in cache.items()}
