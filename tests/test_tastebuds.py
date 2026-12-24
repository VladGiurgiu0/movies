#!/usr/bin/env python3
"""
Tests for Tastebuds.

Run from the repo root with no extra dependencies for the rater tests:

    python3 -m unittest discover -s tests -v

The recommender tests additionally need NumPy (the recommender's only
dependency); they skip automatically if it isn't installed.

These cover the parts most likely to break silently on a future change:
markdown table parsing & counts, atomic writes, the post-rename parsing of
not-interested.md, the ranking metrics (ROC-AUC / average precision), how
ratings become training labels, and the "why this pick" humanizer.
"""

import os
import sys
import json
import tempfile
import unittest

# Make the repo importable regardless of where the tests are run from.
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ML_DIR = os.path.join(ROOT, "ml-recommender")
for p in (ROOT, ML_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

import tastebuds as tb  # noqa: E402

try:
    import numpy  # noqa: F401
    import recommend as rec  # noqa: E402
    HAS_NUMPY = True
except Exception:
    HAS_NUMPY = False


# --------------------------------------------------------------------------
# Sample data builders
# --------------------------------------------------------------------------
MOVIES_MD = """# My Movie Ratings

## Rating code  (this legend table is OUTSIDE the markers and must be ignored)

| Code | Meaning |
|------|---------|
| 3    | liked   |

<!-- TABLE-START -->

| Rating | Status | Title | Year | Genres | TMDb ID | Link | Rated on |
|--------|--------|-------|------|--------|---------|------|----------|
| 3 | Liked | Aftersun | 2022 | Drama | 111 | http://x/111 | 2026-01-01 |
| 1 | Disliked | Loud Movie | 2002 | Comedy | 222 | http://x/222 | 2026-01-01 |
| 2 | Indifferent | Meh Film | 2003 | Drama | 333 | http://x/333 | 2026-01-01 |
| 0 | Not seen | On The List | 2004 | Drama | 444 | http://x/444 | 2026-01-01 |

<!-- TABLE-END -->

| 9 | This row is after TABLE-END and must also be ignored | x | 1 | y | 999 | z | w |
"""

# An old (pre-rename) not-interested file: heading says "Dismissed", but the
# rows between the markers must still parse. This is the state the in-place
# dismissed.md -> not-interested.md migration leaves behind.
NOT_INTERESTED_OLD_MD = """# Dismissed

<!-- TABLE-START -->

| Title | Year | Genres | TMDb ID | Link | Dismissed on |
|-------|------|--------|---------|------|--------------|
| Skip One | 2010 | Drama | 555 | http://x/555 | 2026-01-01 |
| Skip Two | 2011 | Comedy | 666 | http://x/666 | 2026-01-01 |

<!-- TABLE-END -->
"""


class TestRaterParsing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.movies = os.path.join(self.tmp, "movies.md")
        self.notint = os.path.join(self.tmp, "not-interested.md")
        with open(self.movies, "w", encoding="utf-8") as f:
            f.write(MOVIES_MD)
        with open(self.notint, "w", encoding="utf-8") as f:
            f.write(NOT_INTERESTED_OLD_MD)

    def test_ids_only_between_markers(self):
        # The legend row (3 cells) and the post-END row (id 999) must be ignored.
        ids = tb._ids_in(self.movies, tb.MD_ID_COL)
        self.assertEqual(ids, {111, 222, 333, 444})
        self.assertNotIn(999, ids)

    def test_stats_counts_each_code_once(self):
        # stats() reads the module-level MD_PATH; point it at our fixture.
        orig_md, orig_w = tb.MD_PATH, tb.WATCHLIST_PATH
        tb.MD_PATH = self.movies
        tb.WATCHLIST_PATH = os.path.join(self.tmp, "watchlist.md")
        try:
            s = tb.stats()
        finally:
            tb.MD_PATH, tb.WATCHLIST_PATH = orig_md, orig_w
        self.assertEqual((s["3"], s["2"], s["1"], s["0"]), (1, 1, 1, 1))
        self.assertEqual(s["watch"], 0)

    def test_not_interested_parses_after_rename(self):
        # Old "Dismissed" heading, but rows still parse (id column index 3).
        ids = tb._ids_in(self.notint, tb.NOT_INTERESTED_ID_COL)
        self.assertEqual(ids, {555, 666})


class TestAtomicWrite(unittest.TestCase):
    def test_writes_content_and_leaves_no_temp(self):
        tmp = tempfile.mkdtemp()
        target = os.path.join(tmp, "out.json")
        tb._atomic_write(target, '{"hello": 1}')
        with open(target, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"hello": 1})
        # the temp-then-replace must not leave a ".tmp_*.swap" behind
        leftovers = [n for n in os.listdir(tmp) if n.startswith(".tmp_")]
        self.assertEqual(leftovers, [])

    def test_overwrite_is_clean(self):
        tmp = tempfile.mkdtemp()
        target = os.path.join(tmp, "out.txt")
        tb._atomic_write(target, "first")
        tb._atomic_write(target, "second")
        with open(target, encoding="utf-8") as f:
            self.assertEqual(f.read(), "second")


class TestRowEscaping(unittest.TestCase):
    def test_pipe_in_title_does_not_break_a_row(self):
        tmp = tempfile.mkdtemp()
        orig = tb.MD_PATH
        tb.MD_PATH = os.path.join(tmp, "movies.md")
        try:
            tb.append_rating({"id": 777, "title": "Either|Or", "year": "2020",
                              "genres": "Drama|Comedy", "link": "http://x/777"}, 3)
            ids = tb._ids_in(tb.MD_PATH, tb.MD_ID_COL)
        finally:
            tb.MD_PATH = orig
        self.assertEqual(ids, {777})  # one clean row, pipe replaced, id intact


class TestSanitizeChannel(unittest.TestCase):
    def test_defaults_and_clamps(self):
        c = tb.sanitize_channel({"name": "", "genres": [1, 2, 3, 4, 5, 6, 7],
                                 "keywords": ["a"] * 10, "style": "bogus"})
        self.assertEqual(c["name"], "Untitled")
        self.assertLessEqual(len(c["genres"]), 5)
        self.assertLessEqual(len(c["keywords"]), 6)
        self.assertEqual(c["style"], "custom")     # unknown style falls back
        self.assertIn("vote_avg_gte", c)


@unittest.skipUnless(HAS_NUMPY, "NumPy required for the recommender tests")
class TestRecommenderMetrics(unittest.TestCase):
    def test_roc_auc_perfect_and_inverted(self):
        y = [0, 0, 1, 1]
        self.assertAlmostEqual(rec.roc_auc(y, [0.1, 0.2, 0.3, 0.4]), 1.0)
        self.assertAlmostEqual(rec.roc_auc(y, [0.4, 0.3, 0.2, 0.1]), 0.0)

    def test_roc_auc_handles_ties(self):
        # all-equal scores -> no ranking information -> 0.5
        self.assertAlmostEqual(rec.roc_auc([0, 1, 0, 1], [0.5, 0.5, 0.5, 0.5]), 0.5)

    def test_average_precision_perfect(self):
        self.assertAlmostEqual(rec.average_precision([0, 0, 1, 1], [0.1, 0.2, 0.3, 0.4]), 1.0)


@unittest.skipUnless(HAS_NUMPY, "NumPy required for the recommender tests")
class TestRecommenderLabelling(unittest.TestCase):
    def test_build_dataset_weights_and_not_interested(self):
        movies = [
            {"id": 1, "rating": 3},   # liked -> positive
            {"id": 2, "rating": 2},   # indifferent -> negative
            {"id": 3, "rating": 1},   # disliked -> negative
            {"id": 4, "rating": 0},   # not seen -> excluded
        ]
        ni = [{"id": 5, "rating": None}]   # not interested -> negative when weight > 0
        w = {"like": 1.0, "indifferent": 0.5, "disliked": 1.0, "not_interested": 0.3}
        train, y, ww = rec.build_dataset(movies, w, ni)
        self.assertEqual([m["id"] for m in train], [1, 2, 3, 5])
        self.assertEqual(y, [1, 0, 0, 0])
        self.assertEqual(ww, [1.0, 0.5, 1.0, 0.3])     # each carries its reaction's weight
        # a reaction at weight 0 is dropped entirely
        w0 = {"like": 1.0, "indifferent": 0.0, "disliked": 1.0, "not_interested": 0.0}
        train2, _, _ = rec.build_dataset(movies, w0, ni)
        self.assertEqual([m["id"] for m in train2], [1, 3])   # meh + not-interested dropped

    def test_data_signature_changes_with_weights(self):
        movies = [{"id": 1, "rating": 3}, {"id": 2, "rating": 1}]
        a = rec.build_dataset(movies, {"like": 1.0, "indifferent": 0.5, "disliked": 1.0, "not_interested": 0.3}, [])
        b = rec.build_dataset(movies, {"like": 1.0, "indifferent": 0.5, "disliked": 0.4, "not_interested": 0.3}, [])
        self.assertNotEqual(rec.data_signature(*a), rec.data_signature(*b))   # weight change -> retrain

    def test_humanize_feature(self):
        self.assertEqual(rec.humanize_feature("dir=Greta Gerwig"), "directed by Greta Gerwig")
        self.assertEqual(rec.humanize_feature("lang=fr"), "French-language")
        self.assertEqual(rec.humanize_feature("decade=1990"), "1990s")
        self.assertEqual(rec.humanize_feature("genre=Drama"), "Drama")
        self.assertEqual(rec.humanize_feature("kw=heist"), "heist")
        self.assertEqual(rec.humanize_feature("year"), "year")  # no "=" -> unchanged


@unittest.skipUnless(HAS_NUMPY, "NumPy required for the recommender tests")
class TestRecommenderParsing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.movies = os.path.join(self.tmp, "movies.md")
        with open(self.movies, "w", encoding="utf-8") as f:
            f.write(MOVIES_MD)

    def test_load_movies_reads_ratings_and_ids(self):
        items = rec.load_movies(self.movies)
        by_id = {m["id"]: m for m in items}
        self.assertEqual(set(by_id), {111, 222, 333, 444})
        self.assertEqual(by_id[111]["rating"], 3)
        self.assertEqual(by_id[111]["genres"], ["Drama"])


class TestChannelKinds(unittest.TestCase):
    """The redesigned channels: genre / movie / person / keyword, with
    backward-compatible legacy channels and the keyword any/all (OR/AND) switch."""

    def setUp(self):
        self._calls = []
        self._orig = (tb.tmdb_get, tb.resolve_keyword, tb.load_providers, tb._genre_map, tb.API_KEY)
        tb.load_providers = lambda: {"region": "", "providers": []}   # no streaming filter
        tb.resolve_keyword = lambda n: {"coming of age": 10683, "first love": 157303}.get(n.strip().lower())
        tb._genre_map = {18: "Drama", 35: "Comedy"}
        tb.API_KEY = "test"

        def fake(path, params=None):
            self._calls.append((path, dict(params or {})))
            if path.endswith("/recommendations"):
                return {"results": [{"id": 9, "title": "Rec", "poster_path": "/r.jpg", "genre_ids": [35],
                                     "vote_average": 6.5, "release_date": "2019-01-01", "overview": "o"}]}
            if path.endswith("/similar"):
                return {"results": []}
            return {"results": [{"id": 1, "title": "X", "poster_path": "/p.jpg", "genre_ids": [18],
                                 "vote_average": 7.0, "release_date": "2020-01-01", "overview": "o"}],
                    "total_results": 42}
        tb.tmdb_get = fake

    def tearDown(self):
        (tb.tmdb_get, tb.resolve_keyword, tb.load_providers, tb._genre_map, tb.API_KEY) = self._orig

    def _last_discover(self):
        for p, pr in reversed(self._calls):
            if p == "discover/movie":
                return pr
        return None

    def test_legacy_channel_maps_to_discover(self):
        c = tb.sanitize_channel({"name": "Indie", "genres": [18], "keywords": ["independent film"], "style": "acclaimed"})
        self.assertEqual(c["kind"], "discover")
        self.assertEqual(c["match"], "all")          # default preserves old AND behaviour
        self.assertEqual(c["genres"], [18])

    def test_keyword_any_is_or_joined(self):
        c = tb.sanitize_channel({"kind": "discover", "keywords": ["coming of age", "first love"], "match": "any"})
        tb.fetch_channel(c)
        self.assertEqual(self._last_discover().get("with_keywords"), "10683|157303")

    def test_keyword_all_is_and_joined(self):
        c = tb.sanitize_channel({"kind": "discover", "keywords": ["coming of age", "first love"], "match": "all"})
        tb.fetch_channel(c)
        self.assertEqual(self._last_discover().get("with_keywords"), "10683,157303")

    def test_person_channel_uses_with_people(self):
        c = tb.sanitize_channel({"kind": "person", "person_id": 1243, "person_name": "Woody Allen"})
        self.assertEqual(c["kind"], "person")
        tb.fetch_channel(c)
        d = self._last_discover()
        self.assertEqual(d.get("with_people"), "1243")
        self.assertNotIn("with_keywords", d)

    def test_movie_seed_uses_recommendations_not_discover(self):
        c = tb.sanitize_channel({"kind": "movie", "movie_id": 5, "movie_title": "Aftersun"})
        out = tb.fetch_channel(c)
        paths = [p for p, _ in self._calls]
        self.assertTrue(any("movie/5/recommendations" in p for p in paths))
        self.assertFalse(any(p == "discover/movie" for p in paths))
        self.assertGreaterEqual(len(out), 1)

    def test_search_helpers_shapes(self):
        def fake2(path, params=None):
            if path == "search/movie":
                return {"results": [{"id": 5, "title": "Aftersun", "release_date": "2022-05-01", "vote_average": 7.7}]}
            if path == "search/person":
                return {"results": [{"id": 1243, "name": "Woody Allen", "known_for_department": "Directing"}]}
            if path == "search/keyword":
                return {"results": [{"id": 10683, "name": "coming of age"}]}
            return {"results": [], "total_results": 7}
        tb.tmdb_get = fake2
        self.assertEqual(tb.search_movies("after")[0]["year"], "2022")
        self.assertEqual(tb.search_people("woody")[0]["dept"], "Directing")
        kw = tb.search_keywords("coming")[0]
        self.assertEqual((kw["name"], kw["count"]), ("coming of age", 7))


class TestOnboarding(unittest.TestCase):
    """First-run state + in-app key save (no real key/network touched)."""

    def test_save_api_key_validates_and_persists(self):
        orig = (tb.KEY_PATH, tb._test_key, tb.API_KEY, tb._genre_map)
        tmp = tempfile.mkdtemp()
        tb.KEY_PATH = os.path.join(tmp, "tmdb_key.txt")
        tb._test_key = lambda k: None                       # pretend TMDb accepted it
        try:
            ok, _ = tb.save_api_key("0123456789abcdef0123456789abcdef")
            self.assertTrue(ok)
            self.assertEqual(open(tb.KEY_PATH).read().strip(), "0123456789abcdef0123456789abcdef")
            self.assertEqual(tb.API_KEY, "0123456789abcdef0123456789abcdef")

            ok_short, _ = tb.save_api_key("abc")             # too short -> rejected, not persisted
            self.assertFalse(ok_short)

            import urllib.error
            def reject(k):
                raise urllib.error.HTTPError("u", 401, "no", {}, None)
            tb._test_key = reject
            ok_bad, _ = tb.save_api_key("z" * 32)            # TMDb says no -> rejected
            self.assertFalse(ok_bad)
            # the good key from earlier is still the one on disk
            self.assertEqual(open(tb.KEY_PATH).read().strip(), "0123456789abcdef0123456789abcdef")
        finally:
            (tb.KEY_PATH, tb._test_key, tb.API_KEY, tb._genre_map) = orig

    def test_needs_onboarding_logic(self):
        orig = (tb.load_channels, tb.rated_ids, tb.watchlist_ids)
        try:
            tb.load_channels = lambda: []
            tb.rated_ids = lambda: set()
            tb.watchlist_ids = lambda: set()
            self.assertTrue(tb.needs_onboarding())           # fresh: no channels, nothing rated
            tb.load_channels = lambda: [{"kind": "movie"}]
            self.assertFalse(tb.needs_onboarding())          # has a channel
            tb.load_channels = lambda: []
            tb.rated_ids = lambda: {1}
            self.assertFalse(tb.needs_onboarding())          # has a rating
        finally:
            (tb.load_channels, tb.rated_ids, tb.watchlist_ids) = orig


class TestWatchlistView(unittest.TestCase):
    WL_MD = (
        "# Watchlist\n\n<!-- TABLE-START -->\n\n"
        "| Title | Year | Genres | TMDb ID | Link | Added on |\n"
        "|-------|------|--------|---------|------|----------|\n"
        "| Older | 2001 | Drama | 11 | http://x/11 | 2026-01-01 |\n"
        "| Newer | 2002 | Comedy | 22 | http://x/22 | 2026-01-02 |\n\n"
        "<!-- TABLE-END -->\n"
    )

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.wl = os.path.join(self.tmp, "watchlist.md")
        with open(self.wl, "w", encoding="utf-8") as f:
            f.write(self.WL_MD)
        self._orig = (tb.WATCHLIST_PATH, tb._poster_cache, tb._director_cache)
        tb.WATCHLIST_PATH = self.wl
        tb._poster_cache = {}      # nothing cached -> posters come back None
        tb._director_cache = {}

    def tearDown(self):
        (tb.WATCHLIST_PATH, tb._poster_cache, tb._director_cache) = self._orig

    def test_parses_newest_first_no_network(self):
        items = tb.get_watchlist()
        self.assertEqual([m["id"] for m in items], [22, 11])   # reversed = newest on top
        self.assertEqual(items[0]["title"], "Newer")
        self.assertIsNone(items[0]["poster"])                  # cache-only, no fetch
        self.assertEqual(items[1]["genres"], "Drama")


class TestWeights(unittest.TestCase):
    def test_save_weights_clamps_and_persists(self):
        orig = tb.WEIGHTS_PATH
        tb.WEIGHTS_PATH = os.path.join(tempfile.mkdtemp(), "model_weights.json")
        try:
            w = tb.save_weights({"like": 5, "indifferent": -1, "disliked": 1.4,
                                 "not_interested": 0.3, "bogus": 9})
            self.assertEqual(w["like"], 2.0)            # clamped to max 2
            self.assertEqual(w["indifferent"], 0.0)     # clamped to min 0
            self.assertEqual(w["disliked"], 1.4)        # in range, kept
            self.assertNotIn("bogus", w)                # unknown key ignored
            self.assertEqual(tb.load_weights()["disliked"], 1.4)
        finally:
            tb.WEIGHTS_PATH = orig

    def test_stats_includes_not_interested_count(self):
        self.assertIn("notint", tb.stats())


class TestQREncoder(unittest.TestCase):
    """The stdlib QR encoder behind 'Pair a phone'."""

    def test_reed_solomon_known_vector(self):
        # the classic HELLO WORLD v1-Q tutorial vector
        data = [32, 91, 11, 120, 209, 114, 220, 77, 67, 64, 236, 17, 236, 17, 236, 17]
        self.assertEqual(tb._rs_ecc(data, 10),
                         [196, 35, 39, 119, 235, 215, 231, 226, 93, 23])

    def test_format_and_version_bch_known_vectors(self):
        f = ((0b01000 << 10) | tb._bch_remainder(0b01000, 0x537, 11, 15)) ^ 0x5412
        self.assertEqual(format(f, "015b"), "111011111000100")     # ECC-L, mask 0
        f = ((0b00000 << 10) | tb._bch_remainder(0b00000, 0x537, 11, 15)) ^ 0x5412
        self.assertEqual(format(f, "015b"), "101010000010010")     # ECC-M, mask 0
        vi = (7 << 12) | tb._bch_remainder(7, 0x1F25, 13, 18)
        self.assertEqual(format(vi, "018b"), "000111110010010100")  # version 7 info

    def test_pairing_urls_decode(self):
        try:
            import cv2
            import numpy as np
        except Exception:
            self.skipTest("OpenCV not installed")
        det = cv2.QRCodeDetector()
        for t in ("http://192.168.1.23:8765/?t=" + "0123456789abcdef" * 2,
                  "http://10.0.0.5:8765/?t=" + "f" * 32):
            M = tb._qr_matrix(t.encode())
            n, scale, border = len(M), 10, 4
            img = np.full(((n + 2 * border) * scale,) * 2, 255, np.uint8)
            for r in range(n):
                for c in range(n):
                    if M[r][c]:
                        img[(r + border) * scale:(r + border + 1) * scale,
                            (c + border) * scale:(c + border + 1) * scale] = 0
            decoded, _, _ = det.detectAndDecode(img)
            self.assertEqual(decoded, t)

    def test_svg_shape(self):
        svg = tb.qr_svg("http://192.168.0.2:8765/?t=" + "a" * 32)
        self.assertTrue(svg.startswith("<svg") and svg.endswith("</svg>"))
        self.assertIn("crispEdges", svg)


WATCHLIST_SAMPLE_MD = (
    "# Watchlist\n\n<!-- TABLE-START -->\n\n"
    "| Title | Year | Genres | TMDb ID | Link | Added on |\n"
    "|-------|------|--------|---------|------|----------|\n"
    "| Wish One | 2019 | Drama | 777 | http://x/777 | 2026-01-02 |\n\n"
    "<!-- TABLE-END -->\n"
)


class TestShareExport(unittest.TestCase):
    """The share file: full versioned payload, model attached only when valid."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

        def w(name, text):
            p = os.path.join(self.tmp, name)
            with open(p, "w", encoding="utf-8") as f:
                f.write(text)
            return p

        self._orig = (tb.MD_PATH, tb.WATCHLIST_PATH, tb.NOT_INTERESTED_PATH, tb.ML_DATA_DIR)
        tb.MD_PATH = w("movies.md", MOVIES_MD)
        tb.WATCHLIST_PATH = w("watchlist.md", WATCHLIST_SAMPLE_MD)
        tb.NOT_INTERESTED_PATH = w("not-interested.md", NOT_INTERESTED_OLD_MD)
        tb.ML_DATA_DIR = self.tmp     # model.json (if any) lives here during the test

    def tearDown(self):
        (tb.MD_PATH, tb.WATCHLIST_PATH, tb.NOT_INTERESTED_PATH, tb.ML_DATA_DIR) = self._orig

    def test_payload_shape_and_seen_ids(self):
        s = tb.share_export()
        self.assertEqual(s["app"], "tastebuds")
        self.assertEqual(s["version"], tb.SHARE_VERSION)
        self.assertEqual([m["id"] for m in s["likes"]], [111])
        self.assertEqual([m["id"] for m in s["dislikes"]], [222])
        self.assertEqual([m["id"] for m in s["watchlist"]], [777])
        self.assertEqual(s["seen"], [111, 222, 333])   # rated 1/2/3; the 0-shortlist is unseen
        self.assertNotIn("model", s)                   # no model.json -> nothing attached

    def test_saved_file_can_be_added_by_a_friend(self):
        saved = (tb.DATA_DIR, tb.subprocess.Popen, tb.FRIENDS_PATH)
        shown = []
        tb.DATA_DIR, tb.subprocess.Popen = self.tmp, lambda cmd: shown.append(cmd)
        tb.FRIENDS_PATH = os.path.join(self.tmp, "friends.json")
        try:
            self.assertEqual(tb.save_share_file("  Vlad / G. "), "vlad-g-tastebuds.json")
            with open(os.path.join(self.tmp, "vlad-g-tastebuds.json"), encoding="utf-8") as f:
                info = tb.save_friend(json.load(f))
            self.assertEqual(tb.save_share_file(None), "tastebuds.json")
            self.assertEqual(tb.save_share_file("../../x"), "x-tastebuds.json")   # stays in the folder
        finally:
            tb.DATA_DIR, tb.subprocess.Popen, tb.FRIENDS_PATH = saved
        self.assertEqual((info["name"], info["count"]), ("Vlad / G.", 1))
        self.assertEqual(len(shown), 3)

    def test_model_attached_only_when_well_formed(self):
        good = {"vocab": ["genre=Drama"], "theta": [0.5, 0.1], "mu": [0.2], "sd": [1.0],
                "cv": {"auc": 0.7}, "version": "v1"}
        mp = os.path.join(self.tmp, "model.json")
        with open(mp, "w", encoding="utf-8") as f:
            json.dump(good, f)
        s = tb.share_export()
        self.assertEqual(s["model"]["schema"], "v1")
        self.assertEqual(s["model"]["vocab"], ["genre=Drama"])
        with open(mp, "w", encoding="utf-8") as f:
            json.dump(dict(good, theta=[0.5]), f)      # theta must be len(vocab)+1
        self.assertNotIn("model", tb.share_export())

    def test_fm_model_exports_its_linear_twin(self):
        # when a factorization machine is active, Share sends the linear twin
        # stored inside it, so friends' importers keep working unchanged
        fm = {"kind": "fm", "vocab": ["genre=Drama"], "w": [0.4], "b": 0.0,
              "V": [[0.1, 0.2]], "mu": [0.2], "sd": [1.0], "version": "v1",
              "cv": {"auc": 0.8},
              "linear": {"theta": [0.5, 0.1], "mu": [0.2], "sd": [1.0], "cv": {"auc": 0.7}}}
        with open(os.path.join(self.tmp, "model.json"), "w", encoding="utf-8") as f:
            json.dump(fm, f)
        s = tb.share_export()
        self.assertEqual(s["model"]["theta"], [0.5, 0.1])      # the twin, not the FM
        self.assertEqual(s["model"]["cv"], {"auc": 0.7})
        fr = tb._clean_friend(dict(s, name="FMFriend"))
        self.assertIn("model", fr)                             # imports as plain linear


class TestCleanFriend(unittest.TestCase):
    """Importing a friend keeps the new fields, survives old files, rejects junk."""

    def test_full_record_round_trips(self):
        data = {"name": "Anna",
                "likes": [{"id": 1, "title": "A", "year": 2000, "genres": "Drama", "link": ""}],
                "dislikes": [{"id": 2, "title": "B", "year": "2001", "genres": "", "link": ""}],
                "watchlist": [{"id": 3, "title": "C", "year": "2002", "genres": "", "link": ""}],
                "seen": [2, "7", "junk", -1],
                "model": {"schema": "v1", "vocab": ["a", "b"], "theta": [1, 2, 3],
                          "mu": [0, 0], "sd": [1, 1], "cv": {"auc": 0.66}}}
        fr = tb._clean_friend(data)
        self.assertEqual(fr["name"], "Anna")
        self.assertEqual([m["id"] for m in fr["likes"]], [1])
        self.assertEqual([m["id"] for m in fr["dislikes"]], [2])
        self.assertEqual([m["id"] for m in fr["watchlist"]], [3])
        self.assertEqual(fr["seen"], [2, 7])           # ints kept; junk and negatives dropped
        self.assertEqual(fr["model"]["theta"], [1.0, 2.0, 3.0])

    def test_legacy_likes_only_file_still_imports(self):
        fr = tb._clean_friend({"name": "Old", "likes": [{"id": 9, "title": "X"}]})
        self.assertEqual([m["id"] for m in fr["likes"]], [9])
        self.assertEqual(fr["dislikes"], [])
        self.assertEqual(fr["watchlist"], [])
        self.assertEqual(fr["seen"], [])
        self.assertNotIn("model", fr)

    def test_malformed_model_is_dropped(self):
        base = {"name": "Bad", "likes": [],
                "model": {"schema": "v1", "vocab": ["a"], "theta": [1, 2], "mu": [0], "sd": [1]}}
        self.assertIn("model", tb._clean_friend(base))
        for breakit in ({"theta": [1]}, {"mu": [0, 0]}, {"vocab": []}, {"theta": ["x", "y"]}):
            bad = dict(base, model=dict(base["model"], **breakit))
            self.assertNotIn("model", tb._clean_friend(bad), breakit)


class TestShortlistReshow(unittest.TestCase):
    """The Channels toggle: 0-shortlist films can re-enter the rater, and
    re-rating them replaces the old row instead of duplicating it."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.md = os.path.join(self.tmp, "movies.md")
        with open(self.md, "w", encoding="utf-8") as f:
            f.write(MOVIES_MD)
        self._orig = tb.MD_PATH
        tb.MD_PATH = self.md

    def tearDown(self):
        tb.MD_PATH = self._orig

    def test_seen_rated_ids_leaves_shortlist_out(self):
        self.assertEqual(tb.rated_ids(), {111, 222, 333, 444})
        self.assertEqual(tb.seen_rated_ids(), {111, 222, 333})   # 444 is Not seen (0)

    def test_record_rating_replaces_not_duplicates(self):
        movie = {"id": 444, "title": "On The List", "year": "2004",
                 "genres": "Drama", "link": "http://x/444"}
        tb.record_rating(movie, "3")                             # watched it, loved it
        rows = [l for l in tb._table_lines(self.md) if "| 444 |" in l]
        self.assertEqual(len(rows), 1)                           # replaced, not duplicated
        self.assertTrue(rows[0].strip().startswith("| 3 |"))
        self.assertEqual(tb.stats()["0"], 0)
        self.assertEqual(tb.stats()["3"], 2)


class TestRatedView(unittest.TestCase):
    """The Liked/Disliked sheets read movies.md by status, cache-only."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.md = os.path.join(self.tmp, "movies.md")
        with open(self.md, "w", encoding="utf-8") as f:
            f.write(MOVIES_MD)
        self._orig = (tb.MD_PATH, tb._poster_cache, tb._director_cache)
        tb.MD_PATH = self.md
        tb._poster_cache = {}
        tb._director_cache = {}

    def tearDown(self):
        (tb.MD_PATH, tb._poster_cache, tb._director_cache) = self._orig

    def test_filters_by_status(self):
        self.assertEqual([m["id"] for m in tb.get_rated("3")], [111])
        self.assertEqual([m["id"] for m in tb.get_rated("1")], [222])
        self.assertEqual(tb.get_rated("9"), [])


@unittest.skipUnless(HAS_NUMPY, "NumPy not installed")
class TestMovieNight(unittest.TestCase):
    """Group picker: rank normalization, tiers, exclusions, least misery."""

    @staticmethod
    def _features_stub(ids, cache, api_key=None, allow_network=True):
        return {i: {} for i in ids}    # featurize falls back to base features (genres)

    def test_rank01_ties_and_range(self):
        r = rec._rank01([0.1, 0.9, 0.5, 0.5])
        self.assertEqual(r.min(), 0.0)
        self.assertEqual(r.max(), 1.0)
        self.assertAlmostEqual(r[2], r[3])             # ties share a rank
        self.assertTrue((rec._rank01([2.0]) == 1.0).all())

    def test_tiers_exclusions_and_least_misery(self):
        mv = lambda i, g: {"id": i, "title": "M%d" % i, "year": "2000", "genres": [g],
                           "link": "", "poster": "", "overview": ""}
        my_movies = [dict(mv(1, "Drama"), rating=3), dict(mv(2, "Horror"), rating=1)]
        my_watch = [mv(10, "Drama"), mv(11, "Horror"), mv(12, "Drama")]
        friend = {"name": "Anna",
                  "likes": [mv(3, "Drama")], "dislikes": [mv(4, "Horror")],
                  "watchlist": [mv(10, "Drama"), mv(11, "Horror"), mv(13, "Comedy")],
                  "seen": [12]}                        # Anna already saw 12 -> excluded
        orig = (rec.load_movies, rec.load_watchlist, rec.load_friends,
                rec.not_interested_ids, rec.tf.get_features, rec.MODEL_PATH)
        try:
            rec.load_movies = lambda path=None: my_movies
            rec.load_watchlist = lambda path=None: my_watch
            rec.load_friends = lambda: [friend]
            rec.not_interested_ids = lambda path=None: set()
            rec.tf.get_features = self._features_stub
            rec.MODEL_PATH = os.path.join(tempfile.mkdtemp(), "none.json")   # similarity for both
            res = rec.movie_night(["Anna"], n=10, offline=True)
        finally:
            (rec.load_movies, rec.load_watchlist, rec.load_friends,
             rec.not_interested_ids, rec.tf.get_features, rec.MODEL_PATH) = orig
        ids = [p["id"] for p in res["picks"]]
        self.assertNotIn(12, ids)
        self.assertEqual(set(ids), {10, 11, 13})
        tiers = {p["id"]: p["tier"] for p in res["picks"]}
        self.assertEqual((tiers[10], tiers[11], tiers[13]), (0, 0, 1))
        self.assertEqual(ids[0], 10)                   # both like Drama, both shun Horror
        p10 = next(p for p in res["picks"] if p["id"] == 10)
        self.assertEqual(p10["group_score"], min(p10["scores"].values()))   # least misery
        self.assertEqual(res["how"], {"You": "similarity", "Anna": "similarity"})
        self.assertEqual(res["missing"], [])

    def test_fm_learns_interactions_linear_cannot(self):
        # y = x1 XOR x2 is the canonical interaction: no linear model separates it,
        # a rank-k factorization machine does (Rendle 2010).
        import numpy as np
        rng = np.random.default_rng(3)
        X = rng.integers(0, 2, size=(240, 2)).astype(float)
        y = (X[:, 0].astype(int) ^ X[:, 1].astype(int)).astype(float)
        lin = rec.train_logreg(X, y)
        fm = rec.train_fm(X, y, k=4, iters=1500, lr=0.2, seed=1)
        auc_lin = rec.roc_auc(y, rec.proba(lin, X))
        auc_fm = rec.roc_auc(y, rec.fm_proba(fm, X))
        self.assertLess(auc_lin, 0.65)                 # linear can't do XOR
        self.assertGreater(auc_fm, 0.85)               # the FM can
        self.assertGreater(auc_fm, auc_lin + rec.FM_MARGIN)

    def test_model_kind_dispatch(self):
        import numpy as np
        X = np.array([[1.0, 0.0], [0.0, 1.0], [1.0, 1.0]])
        y = np.array([1.0, 0.0, 1.0])
        lin = rec.train_logreg(X, y)
        fm = rec.train_fm(X, y, k=2, iters=200)
        self.assertEqual(rec.model_kind(lin), "linear")
        self.assertEqual(rec.model_kind(fm), "fm")
        self.assertEqual(len(rec.score_model(lin, X)), 3)
        self.assertEqual(len(rec.score_model(fm, X)), 3)
        self.assertEqual(len(rec.linear_weights(lin)), 2)
        self.assertEqual(len(rec.linear_weights(fm)), 2)
        self.assertEqual(rec.top_interactions(lin, ["a=1", "b=1"]), [])   # linear: none

    def test_choose_kind_pref_overrides_gate(self):
        lo = {"auc": 0.70}; hi = {"auc": 0.78}
        self.assertEqual(rec.choose_kind("auto", lo, hi), "fm")       # gate: FM wins
        self.assertEqual(rec.choose_kind("auto", hi, lo), "linear")   # gate: FM loses
        self.assertEqual(rec.choose_kind("auto", lo, {"auc": 0.705}), "linear")  # inside margin
        self.assertEqual(rec.choose_kind("linear", lo, hi), "linear")  # forced beats gate
        self.assertEqual(rec.choose_kind("fm", hi, lo), "fm")
        self.assertEqual(rec.choose_kind("auto", None, hi), "linear")  # no CV -> conservative

    def test_model_of_kind_pulls_twins_from_cache(self):
        fm_root = {"kind": "fm", "vocab": ["a"], "w": [0.1], "b": 0.0, "V": [[0.1]],
                   "mu": [0.0], "sd": [1.0],
                   "linear": {"theta": [0.2, 0.0], "mu": [0.1], "sd": [1.0]}}
        self.assertEqual(rec.model_kind(rec.model_of_kind(fm_root, "auto")), "fm")
        lin = rec.model_of_kind(fm_root, "linear")
        self.assertEqual(rec.model_kind(lin), "linear")
        self.assertEqual(lin["theta"], [0.2, 0.0])
        self.assertEqual(lin["vocab"], ["a"])                          # twin inherits vocab
        lin_root = {"theta": [0.2, 0.0], "vocab": ["a"], "mu": [0.1], "sd": [1.0],
                    "fm_alt": {"w": [0.1], "b": 0.0, "V": [[0.1]], "mu": [0.0], "sd": [1.0]}}
        fm = rec.model_of_kind(lin_root, "fm")
        self.assertEqual(rec.model_kind(fm), "fm")
        self.assertIsNone(rec.model_of_kind({"theta": [0.2, 0.0], "vocab": ["a"]}, "fm"))  # no twin

    def test_own_participant_honors_model_pref(self):
        import numpy as np
        fm_root = {"kind": "fm", "vocab": ["genre=Drama"], "w": [0.1], "b": 0.0,
                   "V": [[0.1, 0.1]], "mu": [0.0], "sd": [1.0], "version": rec.MODEL_VERSION,
                   "linear": {"theta": [0.2, 0.0], "mu": [0.1], "sd": [1.0]}}
        path = os.path.join(tempfile.mkdtemp(), "model.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(fm_root, f)
        orig = rec.MODEL_PATH; rec.MODEL_PATH = path
        try:
            p_auto = rec._own_participant([], "auto")
            p_lin = rec._own_participant([], "linear")
            p_sim = rec._own_participant([], "similarity")
        finally:
            rec.MODEL_PATH = orig
        self.assertEqual(rec.model_kind(p_auto["model"]), "fm")        # auto -> cached root
        self.assertEqual(rec.model_kind(p_lin["model"]), "linear")     # forced -> the twin
        self.assertNotIn("model", p_sim)                               # forced similarity

    def test_friend_model_schema_gate(self):
        feats = [{"genre=Drama": 1.0}]
        good = {"schema": rec.MODEL_VERSION, "vocab": ["genre=Drama"],
                "theta": [1.0, 0.0], "mu": [0.5], "sd": [0.5]}
        _, how, whys = rec._person_scores({"model": good, "likes": []}, feats, {})
        self.assertEqual(how, "model")
        self.assertEqual(len(whys), 1)
        self.assertIn("Drama", whys[0])                # explanation names the driving feature
        _, how2, whys2 = rec._person_scores({"model": dict(good, schema="v999"), "likes": []}, feats, {})
        self.assertEqual(how2, "none")                 # wrong schema, no likes -> neutral
        self.assertEqual(whys2, ["no taste data yet"])

    def _night(self, combine):
        """movie_night on a fixture where average and least misery disagree:
        candidate 20 is loved by You, hated by Anna; candidate 21 is fine for both."""
        mv = lambda i, g: {"id": i, "title": "M%d" % i, "year": "2000", "genres": g if isinstance(g, list) else [g],
                           "link": "", "poster": "", "overview": ""}
        my_movies = [dict(mv(1, "Drama"), rating=3), dict(mv(5, "Comedy"), rating=3),
                     dict(mv(2, "Horror"), rating=1)]
        my_watch = [mv(20, ["Drama", "Drama"]), mv(21, "Comedy")]
        friend = {"name": "Anna", "likes": [mv(3, "Comedy")], "dislikes": [mv(4, "Drama")],
                  "watchlist": [mv(20, "Drama"), mv(21, "Comedy")], "seen": []}
        orig = (rec.load_movies, rec.load_watchlist, rec.load_friends,
                rec.not_interested_ids, rec.tf.get_features, rec.MODEL_PATH)
        try:
            rec.load_movies = lambda path=None: my_movies
            rec.load_watchlist = lambda path=None: my_watch
            rec.load_friends = lambda: [friend]
            rec.not_interested_ids = lambda path=None: set()
            rec.tf.get_features = self._features_stub
            rec.MODEL_PATH = os.path.join(tempfile.mkdtemp(), "none.json")
            return rec.movie_night(["Anna"], n=10, offline=True, combine=combine)
        finally:
            (rec.load_movies, rec.load_watchlist, rec.load_friends,
             rec.not_interested_ids, rec.tf.get_features, rec.MODEL_PATH) = orig

    def test_combine_strategies_rank_differently(self):
        # Anna hates Drama-heavy 20: least misery must put 21 first
        lm = self._night("least_misery")
        self.assertEqual(lm["combine"], "least_misery")
        self.assertEqual([p["id"] for p in lm["picks"]][0], 21)
        for p in lm["picks"]:                          # group score = min of members
            self.assertEqual(p["group_score"], min(p["scores"].values()))
        # avg_no_misery floors 20 (Anna's score below the floor) -> sinks below 21
        anm = self._night("avg_no_misery")
        ids = [p["id"] for p in anm["picks"]]
        self.assertLess(ids.index(21), ids.index(20))
        p20 = next(p for p in anm["picks"] if p["id"] == 20)
        self.assertTrue(p20.get("floored"))
        # every pick carries one why per participant
        for p in anm["picks"]:
            self.assertEqual(set(p["why"].keys()), {"You", "Anna"})
        # bad combine string falls back safely
        self.assertEqual(self._night("nonsense")["combine"], "least_misery")


# --------------------------------------------------------------------------
# Cross-platform release work: pairing on demand, About, Windows-safe writes
# --------------------------------------------------------------------------
class TestReplaceRetry(unittest.TestCase):
    """Windows can lock a file for a moment (editor, sync client, antivirus)."""

    def test_retries_then_succeeds(self):
        calls = {"n": 0}
        real = os.replace

        def flaky(src, dst):
            calls["n"] += 1
            if calls["n"] < 3:
                raise PermissionError("locked")
            return real(src, dst)

        tmp = tempfile.mkdtemp()
        target = os.path.join(tmp, "x.md")
        tb.os.replace = flaky
        try:
            tb._atomic_write(target, "ok")
        finally:
            tb.os.replace = real
        self.assertEqual(calls["n"], 3)
        with open(target, encoding="utf-8") as f:
            self.assertEqual(f.read(), "ok")

    def test_gives_up_and_cleans_temp(self):
        real = os.replace

        def locked(src, dst):
            raise PermissionError("locked")

        tmp = tempfile.mkdtemp()
        tb.os.replace = locked
        try:
            with self.assertRaises(PermissionError):
                tb._atomic_write(os.path.join(tmp, "x.md"), "nope")
        finally:
            tb.os.replace = real
        self.assertEqual([n for n in os.listdir(tmp) if n.startswith(".tmp_")], [])


class TestPairingOnDemand(unittest.TestCase):
    """'Pair a phone' starts a LAN listener only when switched on. Simulated on
    loopback: the 'LAN address' is 127.0.0.2 and the 'phone' connects from
    127.0.0.3 (skipped where those aren't bindable, e.g. stock macOS)."""

    def setUp(self):
        import socket
        import threading
        from http.server import ThreadingHTTPServer
        for ip in ("127.0.0.2", "127.0.0.3"):
            s = socket.socket()
            try:
                s.bind((ip, 0))
            except OSError:
                self.skipTest("extra loopback addresses not available here")
            finally:
                s.close()
        s = socket.socket()
        s.bind(("127.0.0.2", 0))
        self.lan_port = s.getsockname()[1]
        s.close()
        self.saved = {k: getattr(tb, k) for k in
                      ("lan_ip", "_usable_lan_ip", "lan_hostname", "LAN_TOKEN_PATH",
                       "PAIRING_PATH", "LAN_PORT_DEFAULT", "_start_lan_watcher")}
        tb.lan_ip = lambda: "127.0.0.2"
        tb._usable_lan_ip = lambda ip: ip != "127.0.0.1"
        tb.lan_hostname = lambda: None
        tb.LAN_TOKEN_PATH = os.path.join(tempfile.mkdtemp(), "lan_token.txt")
        tb.PAIRING_PATH = os.path.join(tempfile.mkdtemp(), "pairing.json")
        tb.LAN_PORT_DEFAULT = self.lan_port
        tb._start_lan_watcher = lambda: None     # tests drive lan_tick() by hand
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), tb.Handler)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        tb._PAIR_WANTED = False
        tb.disable_lan()
        self.srv.shutdown()
        self.srv.server_close()
        for k, v in self.saved.items():
            setattr(tb, k, v)

    def _req(self, host, port, path, token=None, method="GET", src=None):
        import http.client
        c = http.client.HTTPConnection(host, port, timeout=5,
                                       source_address=(src, 0) if src else None)
        c.request(method, path, body=b"{}" if method == "POST" else None,
                  headers={"X-Token": token} if token else {})
        r = c.getresponse()
        return r.status, r.read().decode("utf-8")

    def _local(self, path, method="GET"):
        return self._req("127.0.0.1", self.port, path, tb.TOKEN, method)

    def _phone(self, path, token=None, method="GET"):
        return self._req("127.0.0.2", self.lan_port, path, token, method, src="127.0.0.3")

    def test_off_until_switched_on(self):
        st, body = self._local("/api/pair")
        self.assertEqual(st, 200)
        self.assertIsNone(json.loads(body)["url"])
        self.assertFalse(tb.LAN_MODE)

    def test_switch_on_pair_and_switch_off(self):
        ok, _ = tb.enable_lan(port=self.lan_port)
        self.assertTrue(ok)
        pt = tb.PAIR_TOKEN
        self.assertNotEqual(pt, tb.TOKEN)                 # the window's token never leaves it
        self.assertEqual(self._phone("/")[0], 403)        # unpaired device
        st, page = self._phone("/?t=" + pt)
        self.assertEqual(st, 200)
        self.assertIn("'%s'" % pt, page)
        self.assertNotIn("'%s'" % tb.TOKEN, page)
        self.assertEqual(self._phone("/api/state", pt)[0], 200)
        self.assertEqual(self._phone("/api/state", "0" * 32)[0], 403)
        # only the computer itself may flip pairing or open its folders
        self.assertEqual(self._phone("/api/pair/disable", pt, "POST")[0], 403)
        self.assertEqual(self._phone("/api/open-data-folder", pt, "POST")[0], 403)
        self.assertIsNone(json.loads(self._phone("/api/about", pt)[1])["data_dir"])
        st, body = self._local("/api/pair/disable", "POST")
        self.assertTrue(json.loads(body)["ok"])
        self.assertFalse(tb.LAN_MODE)
        self.assertEqual(self._local("/api/state")[0], 200)   # window unaffected
        with self.assertRaises(OSError):
            self._phone("/?t=" + pt)                          # listener is gone
        # the pairing token persists, so home-screen icons work again next time
        tb.enable_lan(port=self.lan_port)
        self.assertEqual(tb.PAIR_TOKEN, pt)
        self.assertEqual(self._phone("/?t=" + pt)[0], 200)

    def test_keep_pairing_on_checkbox(self):
        self.assertFalse(tb.pair_on_start())              # off by default
        self.assertIsNone(tb.start_saved_pairing())
        self.assertFalse(tb.LAN_MODE)
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request("POST", "/api/pair/autostart", body=json.dumps({"on": True}),
                  headers={"X-Token": tb.TOKEN})
        self.assertTrue(json.loads(c.getresponse().read())["autostart"])
        self.assertTrue(tb.pair_on_start())
        self.assertTrue(tb.start_saved_pairing())          # next launch: on by itself
        self.assertTrue(tb.LAN_MODE)
        self.assertEqual(self._phone("/api/pair/autostart", tb.PAIR_TOKEN, "POST")[0], 403)
        self.assertTrue(json.loads(self._local("/api/pair")[1])["autostart"])

    def test_follows_a_wifi_change(self):
        import socket
        s = socket.socket()
        try:
            s.bind(("127.0.0.4", self.lan_port))
        except OSError:
            self.skipTest("127.0.0.4 not available")
        finally:
            s.close()
        self.assertTrue(tb.want_pairing(True)[0])
        pt = tb.PAIR_TOKEN
        self.assertIsNone(tb.lan_tick())                   # same network: nothing to do
        tb.lan_ip = lambda: "127.0.0.4"                    # moved to another Wi-Fi
        self.assertEqual(tb.lan_tick(), "moved")
        self.assertEqual(tb.LAN_IP, "127.0.0.4")
        st, _ = self._req("127.0.0.4", self.lan_port, "/?t=" + pt, src="127.0.0.3")
        self.assertEqual(st, 200)
        with self.assertRaises(OSError):
            self._phone("/?t=" + pt)                       # old address released

    def test_waits_for_a_network_then_starts(self):
        tb.lan_ip = lambda: "127.0.0.1"                    # offline
        ok, _ = tb.want_pairing(True)
        self.assertFalse(ok)
        self.assertIsNone(tb.lan_tick())
        tb.lan_ip = lambda: "127.0.0.2"                    # Wi-Fi back
        self.assertEqual(tb.lan_tick(), "started")
        self.assertEqual(self._phone("/?t=" + tb.PAIR_TOKEN)[0], 200)

    def test_switching_off_stops_the_watcher_restarting_it(self):
        tb.want_pairing(True)
        tb.want_pairing(False)
        self.assertIsNone(tb.lan_tick())
        self.assertFalse(tb.LAN_MODE)

    def test_startup_lan_cannot_be_switched_off(self):
        tb.LAN_MODE, tb._LAN_SERVER = True, None              # as after --lan
        try:
            ok, _ = tb.disable_lan()
            self.assertFalse(ok)
        finally:
            tb.LAN_MODE = False


class TestPackagedAppNetwork(unittest.TestCase):
    """The first Mac download showed 'No more candidates' because its bundled
    Python found no root certificates, and the error was swallowed."""

    def test_frozen_app_with_empty_store_uses_certifi(self):
        import subprocess
        try:
            import certifi  # noqa: F401
        except ImportError:
            self.skipTest("certifi not installed")
        code = ("import sys, os; sys.frozen = True; sys.path.insert(0, %r); "
                "import tastebuds, certifi; "
                "print(os.environ.get('SSL_CERT_FILE') == certifi.where())" % ROOT)
        env = dict(os.environ, SSL_CERT_FILE=os.path.join(tempfile.mkdtemp(), "none.pem"),
                   SSL_CERT_DIR=tempfile.mkdtemp(), TASTEBUDS_HOME=tempfile.mkdtemp())
        out = subprocess.run([sys.executable, "-c", code], env=env,
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.stdout.strip(), "True", out.stderr)

    def test_source_install_is_left_alone(self):
        self.assertFalse(getattr(sys, "frozen", False))
        self.assertFalse(tb._ensure_ca_certs())

    def test_unreachable_tmdb_is_reported_not_hidden(self):
        import urllib.error
        saved = {k: getattr(tb, k) for k in ("load_channels", "fetch_channel")}
        tb.load_channels = lambda: [{"name": "x", "enabled": True}]

        def boom(channel):
            raise urllib.error.URLError("CERTIFICATE_VERIFY_FAILED")

        tb.fetch_channel = boom
        tb._buffer.clear()
        try:
            out = tb.next_candidate()
        finally:
            for k, v in saved.items():
                setattr(tb, k, v)
        self.assertEqual(out["error"], "network")
        self.assertIn("CERTIFICATE_VERIFY_FAILED", out["detail"])


class TestAboutAndVersion(unittest.TestCase):
    def test_version_is_semver(self):
        import re
        self.assertRegex(tb.VERSION, r"^\d+\.\d+\.\d+$")

    def test_no_network_means_no_pairing(self):
        saved = tb.lan_ip
        tb.lan_ip = lambda: "127.0.0.1"                       # what lan_ip() returns offline
        try:
            ok, msg = tb.enable_lan()
        finally:
            tb.lan_ip = saved
        self.assertFalse(ok)
        self.assertFalse(tb.LAN_MODE)

    def test_page_carries_tmdb_attribution(self):
        self.assertIn("This product uses the TMDB API but is not endorsed or certified by TMDB.",
                      " ".join(tb.PAGE.split()))


# --------------------------------------------------------------------------
# Lists: move / remove a film, then undo it exactly
# --------------------------------------------------------------------------
class DataFolderCase(unittest.TestCase):
    """Runs against a throwaway data folder and a real local server."""

    def setUp(self):
        import threading
        from http.server import ThreadingHTTPServer
        self.tmp = tempfile.mkdtemp()
        self.saved = {k: getattr(tb, k) for k in
                      ("MD_PATH", "WATCHLIST_PATH", "NOT_INTERESTED_PATH", "_poster_cache", "_director_cache")}
        tb.MD_PATH = os.path.join(self.tmp, "movies.md")
        tb.WATCHLIST_PATH = os.path.join(self.tmp, "watchlist.md")
        tb.NOT_INTERESTED_PATH = os.path.join(self.tmp, "not-interested.md")
        tb._poster_cache, tb._director_cache = {}, {}
        tb._action_stack.clear(); tb._row_order.clear(); tb._undo_tickets.clear()
        for path, text in ((tb.MD_PATH, MOVIES_MD), (tb.WATCHLIST_PATH, TestWatchlistView.WL_MD),
                           (tb.NOT_INTERESTED_PATH, NOT_INTERESTED_OLD_MD)):
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), tb.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        for k, v in self.saved.items():
            setattr(tb, k, v)

    def call(self, path, body=None, method=None):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=5)
        c.request(method or ("GET" if body is None else "POST"), path,
                  body=None if body is None else json.dumps(body), headers={"X-Token": tb.TOKEN})
        r = c.getresponse()
        out = json.loads(r.read().decode("utf-8"))
        c.close()
        return r.status, out

    def files(self):
        out = []
        for p in (tb.MD_PATH, tb.WATCHLIST_PATH, tb.NOT_INTERESTED_PATH):
            with open(p, encoding="utf-8") as f:
                out.append(f.read())
        return out


class TestListUndo(DataFolderCase):
    FILM = {"id": 111, "title": "Aftersun", "year": "2022", "genres": "Drama", "link": "http://x/111"}

    def test_move_then_undo_leaves_files_identical(self):
        before = self.files()
        for status in ("1", "2", "0", "watchlist", "not-interested"):
            st, d = self.call("/api/setstatus", {"movie": self.FILM, "status": status})
            self.assertEqual(st, 200)
            self.assertNotEqual(self.files(), before)
            self.assertTrue(self.call("/api/list-undo", {"undo": d["undo"]})[1]["ok"])
            self.assertEqual(self.files(), before, status)     # word for word, date and order included

    def test_remove_from_watchlist_then_undo(self):
        before = self.files()
        for mid in (11, 22):                                   # first row, last row
            d = self.call("/api/wl-remove", {"id": mid})[1]
            self.assertNotIn(mid, tb.watchlist_ids())
            self.assertTrue(self.call("/api/list-undo", {"undo": d["undo"]})[1]["ok"])
            self.assertEqual(self.files(), before)

    def test_several_changes_undone_in_any_order(self):
        import itertools
        before = self.files()
        films = (111, 222, 333)                                # neighbours in the file
        for target in ("watchlist", "0"):                      # another file / the end of the same one
            for moved in itertools.permutations(films):
                for undone in itertools.permutations(films):
                    t = {i: self.call("/api/setstatus", {"movie": {"id": i, "title": "T"}, "status": target})[1]["undo"]
                         for i in moved}
                    for i in undone:
                        self.assertTrue(self.call("/api/list-undo", {"undo": t[i]})[1]["ok"])
                    self.assertEqual(self.files(), before, (target, moved, undone))

    def test_a_ticket_works_once_and_unknown_ones_change_nothing(self):
        d = self.call("/api/wl-remove", {"id": 11})[1]
        self.call("/api/list-undo", {"undo": d["undo"]})
        before = self.files()
        for t in (d["undo"], "nope", None):
            self.assertFalse(self.call("/api/list-undo", {"undo": t})[1]["ok"])
        self.assertEqual(self.files(), before)

    def test_unknown_status_never_deletes_a_film(self):
        before = self.files()
        self.assertEqual(self.call("/api/setstatus", {"movie": self.FILM, "status": "bogus"})[0], 400)
        self.assertEqual(self.files(), before)

    def test_every_count_has_its_list(self):
        s = tb.stats()
        for st in "3210":
            self.assertEqual(len(self.call("/api/rated?status=" + st)[1]["items"]), s[st], st)

    def test_not_interested_leaves_the_not_seen_list(self):
        film = {"id": 444, "title": "On The List", "year": "2004", "genres": "Drama", "link": "http://x/444"}
        before = self.files()
        d = self.call("/api/not-interested", {"movie": film})[1]
        self.assertEqual((d["stats"]["0"], d["stats"]["notint"]), (0, 3))
        self.call("/api/rec-undo", {"type": "not-interested", "movie": film, "undo": d["undo"]})
        self.assertEqual(self.files(), before)
        # libraries from before this change can hold a film in both files: count it once
        with tb._io_lock:
            tb.append_not_interested(film)
        self.assertEqual(tb.stats()["0"], 0)
        self.assertEqual(tb.get_rated("0"), [])


class TestRaterUndo(DataFolderCase):
    def test_undo_brings_back_the_not_seen_entry(self):
        # a re-shown Not seen film, rated by mistake: undo used to drop it from the file
        film = {"id": 444, "title": "On The List", "year": "2004", "genres": "Drama", "link": "http://x/444"}
        before = self.files()
        for path, body in (("/api/rate", {"rating": 3, "movie": film}), ("/api/watchlist", {"movie": film})):
            self.call(path, body)
            self.assertNotEqual(self.files(), before)
            self.assertEqual(self.call("/api/undo", {})[1]["movie"]["id"], 444)
            self.assertEqual(self.files(), before, path)

    def test_nothing_to_undo_says_so(self):
        self.assertTrue(self.call("/api/undo", {})[1]["nothing"])

    def test_recommender_undo_with_and_without_ticket(self):
        film = {"id": 9, "title": "New", "year": "2020", "genres": "Drama", "link": "http://x/9"}
        before = self.files()
        d = self.call("/api/rate", {"rating": 1, "movie": film, "stack": False})[1]
        self.call("/api/rec-undo", {"type": "rate", "movie": film, "undo": d["undo"]})
        self.assertEqual(self.files(), before)
        self.call("/api/rate", {"rating": 1, "movie": film, "stack": False})
        self.call("/api/rec-undo", {"type": "rate", "movie": film})     # e.g. after a restart
        self.assertEqual(self.files(), before)


class TestFailedLookupsAreNotRemembered(unittest.TestCase):
    def test_offline_poster_and_director_are_retried(self):
        keys = ("tmdb_get", "API_KEY", "_poster_cache", "_director_cache", "POSTER_CACHE_PATH", "DIRECTOR_CACHE_PATH")
        saved = {k: getattr(tb, k) for k in keys}
        tmp = tempfile.mkdtemp()
        tb.API_KEY, tb._poster_cache, tb._director_cache = "k", {}, {}
        tb.POSTER_CACHE_PATH = os.path.join(tmp, "p.json")
        tb.DIRECTOR_CACHE_PATH = os.path.join(tmp, "d.json")

        def offline(path, params):
            raise OSError("offline")
        try:
            tb.tmdb_get = offline
            self.assertIsNone(tb.fetch_poster(5))
            self.assertIsNone(tb.fetch_director(5))
            tb.tmdb_get = lambda path, params: {"poster_path": "/a.jpg", "crew": [{"job": "Director", "name": "D"}]}
            self.assertTrue(tb.fetch_poster(5).endswith("/a.jpg"))
            self.assertEqual(tb.fetch_director(5), "D")
        finally:
            for k, v in saved.items():
                setattr(tb, k, v)


class TestFriendLinks(unittest.TestCase):
    def test_only_web_links_survive_an_import(self):
        fr = tb._clean_friend({"name": "X", "likes": [
            {"id": 1, "title": "A", "link": "https://www.themoviedb.org/movie/1"},
            {"id": 2, "title": "B", "link": "javascript:alert(1)"}]})
        self.assertEqual([m["link"] for m in fr["likes"]], ["https://www.themoviedb.org/movie/1", ""])


# --------------------------------------------------------------------------
# Updates
# --------------------------------------------------------------------------
class TestUpdater(unittest.TestCase):
    """GitHub, the download, and the installer are all simulated."""
    BODY = b"pretend installer" * 1000

    def setUp(self):
        import hashlib
        self.saved = {k: getattr(tb, k) for k in ("VERSION", "can_install_updates", "QUIT_APP")}
        self.urlopen, self.platform = tb.urllib.request.urlopen, sys.platform
        self.tempdir = tempfile.tempdir
        tempfile.tempdir = tempfile.mkdtemp()
        tb.VERSION, tb.can_install_updates = "1.1.0", lambda: True
        tb._update.clear(); tb._update.update(state="idle")
        sys.platform = "darwin"
        self.release = {"tag_name": "v1.2.0", "html_url": "https://github.com/VladGiurgiu0/movies/releases/tag/v1.2.0",
                        "assets": [{"name": n, "size": len(self.BODY),
                                    "digest": "sha256:" + hashlib.sha256(self.BODY).hexdigest(),
                                    "browser_download_url": tb.RELEASE_FILES + "v1.2.0/" + n}
                                   for n in tb.UPDATE_FILES.values()]}
        self.body, self.asked = self.BODY, []

        def fake(req, timeout=None):
            import io
            self.asked.append(req.full_url)
            return io.BytesIO(json.dumps(self.release).encode() if req.full_url == tb.RELEASE_API else self.body)
        tb.urllib.request.urlopen = fake

    def tearDown(self):
        tb.urllib.request.urlopen, sys.platform = self.urlopen, self.platform
        tempfile.tempdir = self.tempdir
        tb._update.clear(); tb._update.update(state="idle")
        for k, v in self.saved.items():
            setattr(tb, k, v)

    def _download(self):
        import time
        self.assertTrue(tb.start_update_download()[0])
        for _ in range(200):
            if tb.update_status()["state"] != "downloading":
                break
            time.sleep(0.01)
        return tb.update_status()

    def test_versions_compare_as_numbers(self):
        self.assertGreater(tb._version_tuple("v1.10.0"), tb._version_tuple("1.9.9"))
        self.assertIsNone(tb._version_tuple("nightly"))

    def test_same_or_older_release_is_not_offered(self):
        for tag in ("v1.1.0", "v1.0.9"):
            self.release["tag_name"] = tag
            d = tb.check_for_update()
            self.assertTrue(d["ok"])
            self.assertFalse(d["newer"], tag)

    def test_download_is_checked_then_opened_and_the_app_quits(self):
        import threading
        d = tb.check_for_update()
        self.assertTrue(d["newer"] and d["can_install"])
        self.assertEqual(self._download()["state"], "ready")
        opened, quit_ = [], threading.Event()
        popen, timer = tb.subprocess.Popen, tb.threading.Timer
        tb.subprocess.Popen = lambda cmd: opened.append(cmd)
        tb.threading.Timer = lambda s, f: timer(0.01, f)
        tb.QUIT_APP = quit_.set
        try:
            self.assertEqual(tb.install_update(), (True, ""))
            self.assertTrue(quit_.wait(2))
        finally:
            tb.subprocess.Popen, tb.threading.Timer = popen, timer
        self.assertEqual(opened[0][0], "open")
        self.assertTrue(opened[0][1].endswith("Tastebuds-Mac.dmg"))

    def test_damaged_download_is_deleted_never_opened(self):
        tb.check_for_update()
        self.body = self.BODY[:-1] + b"X"
        self.assertEqual(self._download()["state"], "error")
        self.assertFalse(tb.install_update()[0])
        self.assertEqual(os.listdir(os.path.join(tempfile.gettempdir(), "tastebuds-update")), [])

    def test_only_our_own_release_files_with_a_checksum(self):
        for change in ({"browser_download_url": "https://example.com/Tastebuds-Mac.dmg"}, {"digest": None},
                       {"name": "Other.dmg"}):
            keep = dict(self.release["assets"][0])
            self.release["assets"][0].update(change)
            self.assertFalse(tb.check_for_update()["can_install"], change)
            self.assertFalse(tb.start_update_download()[0])
            self.release["assets"][0] = keep

    def test_running_from_code_only_informs(self):
        tb.can_install_updates = self.saved["can_install_updates"]
        d = tb.check_for_update()
        self.assertTrue(d["newer"])
        self.assertFalse(d["can_install"])

    def test_offline_and_busy_are_explained(self):
        import urllib.error

        def offline(req, timeout=None):
            raise urllib.error.URLError("no route")

        def busy(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 403, "rate limit", {}, None)
        tb.urllib.request.urlopen = offline
        self.assertIn("internet connection", tb.check_for_update()["error"])
        tb.urllib.request.urlopen = busy
        self.assertIn("busy", tb.check_for_update()["error"])

    def test_nothing_is_contacted_until_asked(self):
        tb.update_status()
        self.assertEqual(self.asked, [])

    def test_file_names_match_the_release_workflow(self):
        with open(os.path.join(ROOT, ".github", "workflows", "release.yml"), encoding="utf-8") as f:
            wf = f.read()
        for name in tb.UPDATE_FILES.values():
            self.assertIn("dist/" + name, wf)


# --------------------------------------------------------------------------
# Recommender: key lookup, speed-up without changing the model, one at a time
# --------------------------------------------------------------------------
@unittest.skipUnless(HAS_NUMPY, "NumPy not installed")
class TestRecommenderData(unittest.TestCase):
    def test_key_in_the_data_folder_is_found(self):
        # the app saves the key in the data folder; the recommender used to look
        # only next to the code, and silently went without film details
        env = os.environ.pop("TMDB_API_KEY", None)
        tmp = tempfile.mkdtemp()
        with open(os.path.join(tmp, "tmdb_key.txt"), "w", encoding="utf-8") as f:
            f.write("abc123\n")
        try:
            self.assertEqual(rec.tf.resolve_api_key(tmp), "abc123")
        finally:
            if env is not None:
                os.environ["TMDB_API_KEY"] = env

    def test_details_are_fetched_cached_and_failures_retried(self):
        cache = os.path.join(tempfile.mkdtemp(), "features_cache.json")
        calls = []

        def fetch(i, key):
            calls.append(i)
            if i == 3 and calls.count(3) == 1:
                raise OSError("hiccup")
            return {"original_language": "en", "runtime": 90 + i}
        a = rec.tf.get_features(range(1, 21), cache, api_key="k", fetch=fetch)
        self.assertEqual((a[7]["runtime"], a[3]), (97, {}))
        self.assertEqual(sorted(calls), list(range(1, 21)))
        b = rec.tf.get_features(range(1, 21), cache, api_key="k", fetch=fetch)
        self.assertEqual(b[3]["runtime"], 93)
        self.assertEqual(len(calls), 21)                       # only the failed one again

    def test_model_is_retrained_once_details_arrive(self):
        a = ([{"id": 1}], [1], [1.0])
        self.assertNotEqual(rec.data_signature(*a, 0), rec.data_signature(*a, 1))

    def test_fallback_never_offers_dismissed_films(self):
        mv = lambda i, r: {"id": i, "rating": r}
        orig = rec.not_interested_ids
        rec.not_interested_ids = lambda path=None: {2}
        try:
            c, src = rec.candidates_for("discover", True, [mv(1, 0), mv(2, 0), mv(3, 0), mv(4, 3)], [{"id": 3}])
        finally:
            rec.not_interested_ids = orig
        self.assertEqual(([m["id"] for m in c], src), ([1], "shortlist"))


@unittest.skipUnless(HAS_NUMPY, "NumPy not installed")
class TestFastTraining(unittest.TestCase):
    """The fast routes must give the same model as the textbook gradient descent."""

    def setUp(self):
        import numpy as np
        rng = np.random.default_rng(0)
        self.X = np.where(rng.random((40, 150)) < 0.06, rng.random((40, 150)), 0.0)
        self.X[5] = 0.0                                        # a film with no features at all
        self.X[:, 9] = 0.0                                     # a feature no film has
        self.y = (rng.random(40) < 0.6).astype(float)
        self.w = rng.choice([0.3, 0.5, 1.0], 40)
        pos, neg = self.y.sum(), (1 - self.y).sum()
        sw = self.w * np.where(self.y == 1, 40 / (2 * pos), 40 / (2 * neg))
        self.sw = sw / sw.mean()

    def test_linear(self):
        import numpy as np
        mu, sd = self.X.mean(0), self.X.std(0)
        sd[sd < 1e-8] = 1.0
        Xb = np.hstack([(self.X - mu) / sd, np.ones((40, 1))])
        th = np.zeros(151)
        for _ in range(300):
            p = 1 / (1 + np.exp(-np.clip(Xb @ th, -30, 30)))
            g = Xb.T @ ((p - self.y) * self.sw) / 40
            g[:-1] += th[:-1] / 40
            th -= 0.5 * g
        got = rec.train_logreg(self.X, self.y, self.w, iters=300)
        np.testing.assert_allclose(got["theta"], th, atol=1e-9)

    def test_fm(self):
        import numpy as np
        X, X2 = self.X, self.X ** 2
        V = np.random.default_rng(0).normal(0.0, 0.03, size=(150, 6))
        wv, b = np.zeros(150), 0.0
        for _ in range(300):
            S = X @ V
            z = b + X @ wv + 0.5 * (S * S - X2 @ (V * V)).sum(1)
            g = (1 / (1 + np.exp(-np.clip(z, -30, 30))) - self.y) * self.sw / 40
            gw = X.T @ g + wv / 40
            gV = X.T @ (g[:, None] * S) - V * (X2.T @ g)[:, None] + 2.0 / 40 * V
            b -= 0.1 * g.sum(); wv = wv - 0.1 * gw; V = V - 0.1 * gV
        got = rec.train_fm(X, self.y, self.w, iters=300)
        np.testing.assert_allclose(got["w"], wv, atol=1e-9)
        np.testing.assert_allclose(got["V"], V, atol=1e-9)
        self.assertAlmostEqual(got["b"], b, places=9)


@unittest.skipUnless(HAS_NUMPY, "NumPy not installed")
class TestOneRecommenderRunAtATime(unittest.TestCase):
    def test_train_and_recommend_together_in_the_packaged_app(self):
        """In-process runs share argv and stdout; at the same time they used to
        swap each other's answers ("Couldn't parse the recommender's output")."""
        import subprocess
        code = r"""
import os, sys, json, threading, time
sys.path[:0] = [ROOT, os.path.join(ROOT, "ml-recommender")]
import tastebuds as tb, recommend as rec
def slow(**kw):
    time.sleep(0.2)
    return {"train_only": kw["train_only"], "n": kw["n"]}
rec.run = slow
out = {}
def go(name, args): out[name] = tb.run_recommender(args)
ts = [threading.Thread(target=go, args=a) for a in (("t", ["--train-only"]), ("r", ["--n", "5"]))]
[t.start() for t in ts]; [t.join() for t in ts]
print(json.dumps(out))
""".replace("ROOT", repr(ROOT))
        env = dict(os.environ, TASTEBUDS_INPROC="1", TASTEBUDS_HOME=tempfile.mkdtemp())
        r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(out["t"], [True, {"train_only": True, "n": 15}], r.stderr)
        self.assertEqual(out["r"], [True, {"train_only": False, "n": 5}])


class TestPageText(unittest.TestCase):
    def test_background_blur_stays_outside_the_panels(self):
        # Inside a scrolling panel, WebKit (the Mac app) painted the blur over
        # the panel: tall windows such as Model flashed up and vanished.
        css = tb.PAGE[:tb.PAGE.index("</style>")]
        self.assertNotIn(".overlay::before", css)
        self.assertEqual(css.count("-webkit-backdrop-filter"), 1)
        self.assertLess(tb.PAGE.index('<div id="dim"></div>'), tb.PAGE.index('class="overlay"'))

    def test_festival_buttons_work_without_a_search(self):
        import re
        block = tb.PAGE[tb.PAGE.index("const F_QUICK="):].split(";", 1)[0]
        rows = re.findall(r"\['([^']+)','([^']+)','(Q\d+)'\]", block)
        self.assertEqual(len(rows), 9)
        self.assertEqual(len({r[2] for r in rows}), 9)
        for short, name, qid in rows:
            ch = tb.sanitize_channel({"kind": "festival", "name": short, "festival_id": qid,
                                      "festival_name": name, "level": "shown"})
            self.assertEqual(ch["festival_id"], qid)

    def test_no_leftover_jargon_or_broken_tooltips(self):
        for word in ("0-shortlist", "cold start", "factorization machine", "LOWEST fan", "With a floor",
                     "cross-validation decide", "metadata cache"):
            self.assertNotIn(word, tb.PAGE)


# --------------------------------------------------------------------------
# Not interested, inside the Not seen list
# --------------------------------------------------------------------------
class TestNotInterestedList(DataFolderCase):
    def test_list_remove_and_undo(self):
        before = self.files()
        items = self.call("/api/not-interested")[1]["items"]
        self.assertEqual([m["id"] for m in items], [666, 555])          # newest first
        self.assertEqual(items[0]["title"], "Skip Two")
        d = self.call("/api/wl-remove", {"id": 555, "list": "not-interested"})[1]
        self.assertEqual(tb.not_interested_ids(), {666})
        self.call("/api/list-undo", {"undo": d["undo"]})
        self.assertEqual(self.files(), before)
        self.assertEqual(self.call("/api/wl-remove", {"id": 11, "list": "movies"})[0], 400)
        self.assertEqual(self.files(), before)


class TestFriendFile(unittest.TestCase):
    def test_other_json_files_are_refused(self):
        for junk in ([], {"name": "x"}, {"likes": "all"}, "hello"):
            with self.assertRaises(ValueError):
                tb.save_friend(junk)


# --------------------------------------------------------------------------
# Where you watch, for films that don't come from TMDb discover
# --------------------------------------------------------------------------
class WhereCase(unittest.TestCase):
    """Netflix (8) in Austria; even film ids stream there."""
    KEYS = ("tmdb_get", "load_providers", "PROVIDERS_CACHE_PATH", "FESTIVAL_CACHE_PATH", "_wikidata_get",
            "_genre_map", "MD_PATH", "WATCHLIST_PATH", "NOT_INTERESTED_PATH")

    def setUp(self):
        self.saved = {k: getattr(tb, k) for k in self.KEYS}
        tmp = tempfile.mkdtemp()
        tb.PROVIDERS_CACHE_PATH = os.path.join(tmp, "ml", "providers_cache.json")
        tb.FESTIVAL_CACHE_PATH = os.path.join(tmp, "festival_cache.json")
        tb.MD_PATH, tb.WATCHLIST_PATH, tb.NOT_INTERESTED_PATH = (os.path.join(tmp, n) for n in "abc")
        tb._genre_map = {18: "Drama"}
        tb._festival_failed.clear()
        self.prefs, self.calls = {"region": "AT", "providers": [8]}, []
        tb.load_providers = lambda: self.prefs

        def fake(path, params=None):
            self.calls.append(path)
            m = path.split("/")
            if path.endswith("/watch/providers"):
                i = int(m[1])
                if i == 7:
                    raise OSError("no answer")
                return {"results": {"AT": {"flatrate": [{"provider_id": 8 if i % 2 == 0 else 9}]}}}
            film = lambda i: {"id": i, "title": "F%d" % i, "poster_path": "/p.jpg", "genres": [{"id": 18, "name": "Drama"}],
                              "release_date": "2020-01-01", "vote_average": 7}
            if path.endswith("/recommendations"):
                return {"results": [dict(film(i), genre_ids=[18]) for i in range(1, 11)]}
            return film(int(m[1]))
        tb.tmdb_get = fake

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(tb, k, v)


class TestWhereYouWatch(WhereCase):
    def test_filter_cache_and_doubtful_films(self):
        self.assertEqual(tb.available_ids(range(1, 9)), {2, 4, 6, 7, 8})     # 7: lookup failed -> kept
        n = len(self.calls)
        self.assertEqual(tb.available_ids(range(1, 9)), {2, 4, 6, 7, 8})
        self.assertEqual(len(self.calls), n + 1)                            # only 7 is asked again
        self.prefs = {"region": "", "providers": []}
        self.assertEqual(tb.available_ids([1, 2, 3]), {1, 2, 3})            # off: everything
        self.assertEqual(len(self.calls), n + 1)

    def test_more_like_a_movie_channels_follow_it(self):
        out = tb.fetch_channel(tb.sanitize_channel({"kind": "movie", "name": "x", "movie_id": 99}))
        self.assertEqual({m["id"] for m in out}, {2, 4, 6, 7, 8, 10})

    @unittest.skipUnless(HAS_NUMPY, "NumPy not installed")
    def test_friends_and_not_seen_films_follow_it(self):
        saved = rec.rater
        rec.rater = tb
        try:
            c = [{"id": i} for i in range(1, 1001)]
            out = rec.streamable(c)
            self.assertTrue(out and all(m["id"] % 2 == 0 or m["id"] == 7 for m in out))
            self.assertLessEqual(len(self.calls), rec.STREAM_CHECK_CAP)     # never a thousand lookups
            self.prefs = {"region": "", "providers": []}
            self.assertEqual(len(rec.streamable(c)), 1000)
        finally:
            rec.rater = saved


# --------------------------------------------------------------------------
# Festival channels (Wikidata is simulated)
# --------------------------------------------------------------------------
class TestFestivals(WhereCase):
    def setUp(self):
        super().setUp()
        self.asked, self.down, self.broken, self.gate = [], False, (), None
        self.films = {"wdt:P5072": [2, 5], "wdt:P166": [4], "wdt:P1411": [6]}
        for d in (tb._festival_failed, tb._festival_empty, tb._festival_jobs):
            d.clear()

        def wikidata(url, params, timeout=20):
            if self.gate:
                self.gate.wait(10)
            if self.down:
                raise OSError("unreachable")
            self.asked.append(params)
            if url == tb.WIKIDATA_API:
                return {"search": [
                    {"id": "Q1", "label": "Sundance", "description": "city in Wyoming"},
                    {"id": "Q189887", "label": "Sundance Film Festival", "description": "annual film festival"},
                    {"id": "Q5", "label": "Sundance Special Jury Prize", "description": "film award"}]}
            q = params["query"]
            if "SELECT DISTINCT ?e" in q:
                rows = [{"e": {"value": "http://www.wikidata.org/entity/Q111827709"}}]
            else:
                if any(b in q for b in self.broken):
                    raise OSError("timeout")
                rows = [{"tmdb": {"value": str(i)}} for k, v in self.films.items() if "?film %s ?e" % k in q for i in v]
                rows.append({"tmdb": {"value": "junk"}})
            return {"results": {"bindings": rows}}
        tb._wikidata_get = wikidata
        self._sleep, tb.time.sleep = tb.time.sleep, lambda s: None
        self.ch = {"kind": "festival", "name": "Sundance", "festival_id": "Q189887",
                   "festival_name": "Sundance Film Festival", "level": "shown"}

    def tearDown(self):
        if self.gate:
            self.gate.set()
        for j in list(tb._festival_jobs.values()):
            j["done"].wait(10)
        tb.time.sleep = self._sleep
        super().tearDown()

    def age(self, **kw):
        """Pretend the saved list is old."""
        with open(tb.FESTIVAL_CACHE_PATH, encoding="utf-8") as fh:
            d = json.load(fh)
        d["Q189887"].update(kw)
        with open(tb.FESTIVAL_CACHE_PATH, "w", encoding="utf-8") as fh:
            json.dump(d, fh)

    def test_search_leaves_out_what_is_not_a_festival(self):
        self.assertEqual([r["id"] for r in tb.search_festivals("sundance")], ["Q189887", "Q5"])

    def test_levels_include_each_other_and_are_cached(self):
        f = tb.festival_films("Q189887", "Sundance Film Festival")
        self.assertEqual((f["shown"], f["nominated"], f["won"]), ([2, 4, 5, 6], [4, 6], [4]))
        routes = [p["query"] for p in self.asked if "P4947" in p.get("query", "")]
        self.assertEqual(len(routes), len(tb.FESTIVAL_ROUTES))           # small questions, one per route
        for q in routes:                                                 # festival, prize, and edition
            self.assertIn("wd:Q189887 wd:Q5 wd:Q111827709", q)
        n = len(self.asked)
        self.assertEqual(tb.festival_films("Q189887"), f)
        self.assertEqual(len(self.asked), n)

    def test_a_slow_answer_never_blocks_the_page(self):
        import threading
        self.gate = threading.Event()                                    # Wikidata takes its time
        self.assertEqual(tb.festival_status("Q189887", "Sundance Film Festival")["state"], "looking")
        ch = tb.sanitize_channel(self.ch)
        with self.assertRaises(tb.FestivalPending):
            tb.festival_films("Q189887", patience=0.01)
        saved = tb.load_channels
        tb.load_channels = lambda: [ch]
        tb._buffer.clear()
        try:
            out = tb.next_candidate()                                    # says so, instead of hanging
        finally:
            tb.load_channels = saved
        self.assertEqual((out["error"], out["detail"]), ("festival", "Sundance Film Festival"))
        job = tb._festival_jobs["Q189887"]
        self.gate.set()
        self.assertTrue(job["done"].wait(10))
        d = tb.festival_status("Q189887")
        self.assertEqual((d["state"], d["counts"]["shown"]), ("ready", 4))

    def test_other_channels_dont_wait_for_a_festival(self):
        import threading
        self.gate = threading.Event()
        saved, fetch = tb.load_channels, tb.fetch_channel
        other = {"kind": "discover", "name": "Comedies", "enabled": True}
        tb.load_channels = lambda: [dict(self.ch, enabled=True), other]
        tb._festival_job("Q189887", "x")["waited"] = True
        tb.fetch_channel = lambda c: [{"id": 987654, "title": "ok"}] if c is other else fetch(c)
        tb._buffer.clear()
        try:
            for _ in range(6):
                tb._shown_session.discard(987654)
                self.assertEqual(tb.next_candidate()["id"], 987654)
        finally:
            tb.load_channels, tb.fetch_channel = saved, fetch
            tb._shown_session.discard(987654)

    def test_half_an_answer_is_kept_but_not_for_long(self):
        self.broken = ("wdt:P1411",)
        f = tb.festival_films("Q189887", "Sundance Film Festival")
        self.assertEqual(f["shown"], [2, 4, 5])
        with open(tb.FESTIVAL_CACHE_PATH, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["Q189887"]["ttl"], 86400)     # asks again tomorrow
        # and it never replaces a fuller list
        self.broken = ()
        self.age(ts=0)
        tb.festival_films("Q189887", "Sundance Film Festival")
        [j["done"].wait(10) for j in list(tb._festival_jobs.values())]
        self.assertEqual(tb.festival_films("Q189887")["shown"], [2, 4, 5, 6])
        self.broken = ("wdt:P5072",)
        self.age(ts=0)
        tb.festival_films("Q189887")
        [j["done"].wait(10) for j in list(tb._festival_jobs.values())]
        self.assertEqual(tb._cached_festival("Q189887")[0]["shown"], [2, 4, 5, 6])

    def test_lists_saved_by_the_first_version_still_count(self):
        with open(tb.FESTIVAL_CACHE_PATH, "w", encoding="utf-8") as fh:
            json.dump({"Q189887": {"shown": [1, 2], "nominated": [2], "won": [], "ts": __import__("time").time(),
                                   "name": "Sundance Film Festival"}}, fh)
        self.assertEqual(tb.festival_status("Q189887")["counts"], {"shown": 2, "nominated": 1, "won": 0})
        self.assertEqual(self.asked, [])

    def test_old_list_is_used_when_wikidata_is_down(self):
        f = tb.festival_films("Q189887", "Sundance Film Festival")
        self.age(ts=0)
        self.down = True
        self.assertEqual(tb.festival_films("Q189887"), f)
        with self.assertRaises(OSError):
            tb.festival_films("Q42")
        self.assertEqual(tb.festival_status("Q42")["state"], "error")
        self.down = False
        with self.assertRaises(OSError):                                 # a recent failure fails fast
            tb.festival_films("Q42")
        self.assertEqual(tb.festival_status("Q42", retry=True)["state"], "looking")   # Try again really tries

    def test_a_festival_without_films_ends_the_search(self):
        self.films = {}
        tb.festival_status("Q189887")
        [j["done"].wait(10) for j in list(tb._festival_jobs.values())]
        d = tb.festival_status("Q189887")
        self.assertEqual((d["state"], d["counts"]["shown"]), ("ready", 0))

    def test_channel_skips_logged_films_and_follows_where_you_watch(self):
        ch = tb.sanitize_channel(self.ch)
        self.assertEqual((ch["kind"], ch["festival_id"], ch["level"]), ("festival", "Q189887", "shown"))
        self.assertEqual({m["id"] for m in tb.fetch_channel(ch)}, {2, 4, 6})      # 5 doesn't stream
        tb.append_rating({"id": 4, "title": "x"}, 3)
        out = tb.fetch_channel(ch)
        self.assertEqual({m["id"] for m in out}, {2, 6})
        self.assertEqual((out[0]["genres"], out[0]["channel"]), ("Drama", "Sundance"))
        self.assertEqual(tb.fetch_channel(dict(ch, level="won")), [])

    def test_only_real_wikidata_ids_reach_the_query(self):
        ch = tb.sanitize_channel(dict(self.ch, festival_id="Q1 } DROP", level="x"))
        self.assertEqual((ch["festival_id"], ch["level"]), ("", "shown"))
        self.assertEqual(tb.festival_films("Q1 }")["shown"], [])
        self.assertEqual(self.asked, [])


@unittest.skipUnless(HAS_NUMPY, "NumPy not installed")
class TestWatchlistsAreAHeadStart(unittest.TestCase):
    def test_taste_can_overtake_a_watchlist(self):
        mv = lambda i, g: {"id": i, "title": "M%d" % i, "year": "2000", "genres": g, "link": "", "poster": "", "overview": ""}
        mine = [dict(mv(1, ["Drama"]), rating=3), dict(mv(2, ["Horror"]), rating=1)]
        # 10 is on both watchlists but neither of them likes horror; 11 and 12 are on one list
        friend = {"name": "Anna", "likes": [mv(3, ["Drama"])], "dislikes": [mv(4, ["Horror"])],
                  "watchlist": [mv(10, ["Horror"]), mv(12, ["Drama", "Comedy"])], "seen": []}
        keys = ("load_movies", "load_watchlist", "load_friends", "not_interested_ids", "MODEL_PATH")
        saved = {k: getattr(rec, k) for k in keys}
        feats = rec.tf.get_features
        try:
            rec.load_movies = lambda path=None: mine
            rec.load_watchlist = lambda path=None: [mv(10, ["Horror"]), mv(11, ["Drama"])]
            rec.load_friends = lambda: [friend]
            rec.not_interested_ids = lambda path=None: set()
            rec.tf.get_features = lambda ids, cache, api_key=None, allow_network=True: {i: {} for i in ids}
            rec.MODEL_PATH = os.path.join(tempfile.mkdtemp(), "none.json")
            for how in rec.COMBINE_OPS:
                ids = [p["id"] for p in rec.movie_night(["Anna"], n=10, offline=True, combine=how)["picks"]]
                self.assertEqual((ids[0], ids[-1]), (11, 10), how)       # used to be 10 first, always
        finally:
            for k, v in saved.items():
                setattr(rec, k, v)
            rec.tf.get_features = feats


if __name__ == "__main__":
    unittest.main()
