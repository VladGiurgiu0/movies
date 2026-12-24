# Tastebuds

> **your movie taste — and your buddies'.** Private, on your machine, made with love.

**Download:** [Mac (Apple Silicon)](https://github.com/VladGiurgiu0/movies/releases/latest/download/Tastebuds-Mac.dmg)
· [Windows 10/11](https://github.com/VladGiurgiu0/movies/releases/latest/download/Tastebuds-Windows-Setup.exe)
· [how to install](INSTALL.md) — one file, one double-click. (The "Source code"
downloads on the Releases page are for developers; you don't need them.)

**Tastebuds** is a tiny, local movie companion. You rate the films you've seen,
one at a time, and it learns *your* taste and starts recommending films
you'll actually love. The name is a little pun: **taste** — the palate it learns
from your ratings — and **buds** — your buddies, since you can swap libraries with
friends and get recommendations from theirs.

The whole point is **ownership**: you own your data *and* the model. Your ratings
are plain Markdown files you can open and read; the recommender is a small,
transparent model trained right on your laptop — not a black box in someone
else's cloud. No accounts, no tracking, no algorithm deciding for you in the dark.
Think of it as a cozy, own-your-data home for your film life — open source, and
made with love.

It runs in your browser but stays entirely local: a small Python web server, fed
by [The Movie Database (TMDb)](https://www.themoviedb.org). The rater itself uses
only the Python standard library; the optional recommender adds a single
dependency (NumPy).

## Get started

**The easy way — download and open, no Python, no terminal.**

- **Mac (Apple Silicon, M1 or newer):** [Tastebuds-Mac.dmg](https://github.com/VladGiurgiu0/movies/releases/latest/download/Tastebuds-Mac.dmg) —
  open it and drag Tastebuds into Applications.
- **Windows 10/11:** [Tastebuds-Windows-Setup.exe](https://github.com/VladGiurgiu0/movies/releases/latest/download/Tastebuds-Windows-Setup.exe) —
  run it; it installs for your user only, no administrator rights needed.

These links always fetch the newest version, so they are the ones to send to
friends.

The downloads aren't signed yet, so the very first launch shows a one-time
security warning. [INSTALL.md](INSTALL.md) shows exactly what to click, on
both systems.

**From the code, on a Mac — two double-clicks.**

1. Get the code: **Code → Download ZIP** on GitHub (unzip it anywhere you like),
   or `git clone https://github.com/VladGiurgiu0/movies.git`.
2. In the folder, double-click **`Install Tastebuds.command`**. It checks Python
   (macOS offers to install its own if missing), sets up the recommender, and puts
   **DEV_Tastebuds — with its own icon — in ~/Applications**, then opens it.
   (It runs the code in this folder, so your edits apply on its next start; the
   different name keeps it apart from the downloaded Tastebuds.) If macOS
   warns about an unidentified developer (ZIP downloads), right-click the file and
   choose **Open**, once.
3. Done. From now on it launches like any app — Spotlight, Launchpad, or the Dock.
   Prefer not to install? Double-click **`Start Tastebuds.command`** instead to
   run it straight from the folder.

**Anywhere else (or if you like terminals):**

```bash
git clone https://github.com/VladGiurgiu0/movies.git
cd movies
python3 tastebuds.py
```

**First run:** a short in-app setup asks for a TMDb key — paste one a friend
shared with you, or get your own free one (guided, about two minutes — see
[Get your own TMDb API key](#get-your-own-tmdb-api-key)) — and helps you build
your first channel from a film you love. There is nothing to configure
up front, and everything the app writes stays in plain files you own.

**On your phone or tablet:** one QR scan — see
[On your phone or tablet](#on-your-phone-or-tablet-home-wi-fi).

## Features

- **One-at-a-time rating** with a clean, minimal UI (automatic light/dark),
  showing each film's poster, director, year, TMDb rating, and source channel.
- **One window that flips** — a single card with **Rate** on the front and
  **Recommendations** on the back; tap the flip button to turn it over (with a
  3D card-flip animation). Less on screen, more focus.
- **Four verdicts** on an ordinal scale plus a separate watchlist:
  - `3` Liked · `2` Indifferent · `1` Disliked · `0` Not seen
  - **Add to Watchlist** for "want to watch later"
  - Films marked **Not seen** sit out by default; a toggle at the bottom of
    **Channels** re-shows them so you can re-decide — re-rating replaces the old
    entry, never duplicates it. A small **i** in each window's footer explains
    in plain English what every button does.
- **My lists** — one window for all your films, above the card and visible on
  both faces. Switch between **Watchlist**, **Liked**, **Indifferent**,
  **Disliked**, **Not seen**, and **Not interested**, and search by title,
  director, genre, or year. Click a film's title to open it on TMDb, or move it
  to another list. A film you've just moved or removed stays in place, greyed
  out, with an **Undo** button until you close the window; undo puts the entry
  back exactly as it was, original date included. Films in *Not interested* can
  be allowed as suggestions again.
- **Find a movie** — the magnifier next to **My lists**. Search for any film and add
  it to a list, or change what you said about it before.
- **Channels** — the pools your movies come from, built five ways: by **genre**,
  **"more like a movie"** you love (TMDb's neighbours of a seed film), **films by
  a person** (a director or actor), a **festival or award** (films shown,
  nominated, or awarded at Sundance, Cannes, the Oscars, and many others), or a
  **keyword** (a real TMDb tag, picked from
  live results with film counts, with an *any / all* switch). Mix as many as you
  like; your taste model ranks whatever they bring in. Toggle, edit, or remove any
  of them; they persist to `channels.json`.
- **Where you watch** — pick your **country and streaming services** (Netflix,
  MUBI, Disney+, …) at the top of the window, and everything Tastebuds shows you
  is limited to titles you can actually stream: Rate Movies, Recommendations
  (friends' favorites included), and Movie night. The button turns blue while the
  filter is on. Your own lists always show everything. Powered by TMDb's JustWatch
  data; saved to `providers.json`.
- **Never repeats** — anything already in `movies.md`, `watchlist.md`, or
  `not-interested.md` is skipped, and **the recommender won't re-show a film
  you've already seen this session**, so every "Next" is fresh.
- **Undo last action** in *both* windows — each keeps its **own history**, so
  undo in one never reverses something done in the other. A film that was on your
  Not seen list goes back there. In the recommender it
  also steps back through **Next recommendation**, so a skipped film is one
  click from returning.
- **Train** (in the **Model** panel) — learns a model from your ratings and shows
  in plain English how well it works and what shapes your recommendations, with
  the technical numbers underneath. A **model switch** gives you the final say: *Auto*
  (cross-validation decides), or force *Similarity*, *Linear*, or *FM* — the
  choice applies everywhere, including Movie night.
- **Recommend** — surfaces films ranked by your taste, **one at a time** with a
  **Next** button and a **Safe / Balanced / Exploratory** control; rate /
  add-to-watchlist / mark *Not interested* on any pick inline. Powered by
  [`ml-recommender/`](ml-recommender/).
- **Share with friends** — the share button next to **My lists**. **Save your taste
  file** and send it: your liked and disliked films, your watchlist, the ids of
  what you've seen, and — once trained — your **taste model**. **Add a friend's
  file** in the same place; older likes-only files still work. In
  Recommendations, a **"from" menu** switches
  whose taste you recommend from: *your* taste or any friend's.
- **Movie night** — flip the **light switch** above the card and the lights go
  down: a projector screen takes the card's place. Check in the buddies who are
  there, start the projector, and it picks **one film for all of you**:
  candidates come from everyone's watchlists (plus a few fresh finds when those
  run short), filtered to your streaming services. Being on watchlists gives a
  film a head start, but your tastes decide. Every participant's taste scores every candidate — their exported
  model when available, otherwise similarity to their likes and dislikes — and
  the group chooses **how to decide**: *Nobody suffers* (least misery, the
  default), *Crowd pleaser* (average), or *Best of both* (average, but films
  someone scores very low sink to the back). Each person's match and a one-line
  **why** are shown on screen, and buddies can be added or removed right from
  the panel. See [How movie night decides](#how-movie-night-decides-and-why)
  for the research behind these choices.
- **Updates** — **About → Check for updates** looks for a newer version, downloads
  it, checks it, and opens the installer. See [Updating](#updating).
- **Guided first run** — on a fresh start, a short onboarding helps you paste your
  TMDb key, make your first channel (just name a film you love), and learn how
  rating works — so there's something to do from minute one.

## Requirements

- **Python 3.8+** and a free TMDb API key (see below).
- **The rater (`tastebuds.py`) needs nothing else** — pure standard library,
  so `python3 tastebuds.py` just works.
- **The recommender** (the in-app **Train** and **Recommend** features) needs
  **NumPy** — install it once with:

  ```bash
  pip install -r ml-recommender/requirements.txt
  ```

  It's optional: skip it and the rater works fully; the Recommend panel will just
  prompt you to install NumPy when you first try it.

## Get your own TMDb API key

The app needs a TMDb API key to fetch movies, posters, and metadata. If a
friend shared their key with you, just paste it in the first-run setup and skip
this section. Otherwise, getting your own is free and takes about two minutes.

1. **Create an account** at <https://www.themoviedb.org/signup> and verify your
   email.
2. Open the API settings page: <https://www.themoviedb.org/settings/api>
   (Profile → **Settings** → **API**).
3. Click **Create** / **Request an API Key** and choose **Developer**.
4. Accept the terms, then fill in the short application form. For personal use
   you can keep it simple — e.g. application name "Tastebuds", type
   "Personal/Education", URL `http://localhost`, and a one-line description.
5. After submitting, copy the value labelled **API Key (v3 auth)** — a 32-character
   hex string (it looks like `0123456789abcdef0123456789abcdef`).

Then give the key to the app in **either** way:

- **Option A (in the app):** just run it — the **first-run onboarding** asks for
  your key and saves it to `tmdb_key.txt` for you. No file editing needed.
- **Option B (file):** create a file named `tmdb_key.txt` in your data folder
  (`~/Tastebuds`; **About** shows where it is) and paste the key as its only
  contents.
- **Option C (env var):** `export TMDB_API_KEY=your_key_here`

> Your key is personal — keep it private. `tmdb_key.txt` and `.env` are listed in
> `.gitignore` so they are never committed.

## Run it

```bash
python3 tastebuds.py
```

A browser tab opens automatically. **The first time**, a short setup walks you
through your key and your first channel; after that you go straight to rating.
Press `Ctrl+C` in the terminal to stop.

**Where your data lives** — one rule everywhere (terminal, app, recommender):
an explicit `TASTEBUDS_HOME` environment variable always wins; otherwise a
library already sitting next to the code keeps working as-is; otherwise —
every fresh setup — everything goes to a tidy **`~/Tastebuds`** folder, so the
code folder stays clean. Either way your ratings are in `movies.md`, saved
titles in `watchlist.md`, and every file is plain text you can open, back up,
or move (move the folder + set `TASTEBUDS_HOME`, and everything follows).

## On your phone or tablet (home Wi-Fi)

Pairing is **off until you switch it on**. Click the **phone** button (top right,
next to the Movie night switch) and then **Turn on pairing**: from then until
you quit (or click **Turn off pairing**), phones and tablets on the same Wi-Fi
can reach Tastebuds — but only those that scan the code. Your computer may ask
once whether Tastebuds can accept incoming connections; choose **Allow**. To
have pairing switch itself on every time Tastebuds starts, tick **Keep pairing
on when Tastebuds starts** in the same panel.

While pairing is on, Tastebuds follows your computer to another Wi-Fi within a
few seconds, so a paired phone keeps working wherever both devices share a
network. University, hotel, and café networks often block devices from
reaching each other; home Wi-Fi or a phone hotspot works.

Scan the QR code with the phone's camera, and in Safari choose **Share → Add to Home
Screen**. Tastebuds now opens from the phone like an app — same data, same
model, served by your computer. The pairing link uses your computer's Bonjour
name (`your-mac.local`) plus a private token that stays stable across
restarts — so the home-screen icon survives router-assigned IP changes, and
even a move to a different Wi-Fi as long as phone and computer are on the
same network. (Both devices must always share a network: nothing is relayed
through any cloud.) Devices without the token only ever see a "not paired"
page, and the data API stays locked regardless. Your films never leave the
house.

## The macOS app — details

The installer from [Get started](#get-started) is an ordinary, readable shell
script: it checks Python, installs NumPy (and tries pywebview, for a native
window — without it the app opens in your browser, which works just as well),
creates your data folder at `~/Tastebuds`, and assembles `DEV_Tastebuds.app` in
`~/Applications`. **Run it again anytime** — it only refreshes what's there.
DEV_Tastebuds and a downloaded Tastebuds share the same data folder, so run
one at a time: if one is already open, starting the other just shows the open one.

The app behaves like a proper Mac citizen: the window's **close button hides
it into the Dock** while the server keeps running — so a paired phone or
tablet stays connected while pairing is on. Click the Dock icon to bring the window back; quit
for real with **Cmd+Q** (or right-click the Dock icon → Quit). Launching the
app while it's already running simply opens the running one.
Your data is never touched by installing or updating: it lives in plain files
in `~/Tastebuds` (or next to the code, if you started that way).

The self-contained `Tastebuds.app` in the [Releases](https://github.com/VladGiurgiu0/movies/releases)
is built by GitHub (see [Making a release](#making-a-release)). To build one
locally instead:

```bash
pip install pyinstaller pywebview numpy
make app          # builds dist/Tastebuds.app
make selftest     # headless health check of the build
```

Unsigned builds show a one-time Gatekeeper warning on first launch
([INSTALL.md](INSTALL.md) has the clicks). See the `Makefile` for .dmg
packaging and notarization notes.

## Windows — details

`Tastebuds-Windows-Setup.exe` installs Tastebuds for your user only (into
`%LOCALAPPDATA%\Programs\Tastebuds`, no administrator rights), with a
Start-menu entry, an optional desktop icon, and an uninstaller in
**Settings → Apps**. Python and NumPy are bundled; the window uses the Edge
engine built into Windows. Closing the window quits, as Windows apps do.
Your data lives in plain files in `%USERPROFILE%\Tastebuds`, and installing,
updating, or uninstalling never touches it. **About → Open data folder** shows it
in Explorer (the same button opens Finder on a Mac).

## Updating

Open **About** and click **Check for updates**. Nothing is contacted until you
do. If there is a newer version, the downloaded app fetches the installer from
this repository's Releases, compares it with the SHA-256 checksum GitHub
publishes for that file, and opens it only if they match. Then Tastebuds closes
so it can be replaced:

- **Mac:** drag Tastebuds onto Applications in the window that opens, choose
  **Replace**, and open Tastebuds again.
- **Windows:** click through the installer; Tastebuds starts again at the end.

Your data folder is never touched. Versions before 1.1.0 don't have this button:
download the new version once from the links at the top. A copy that runs from
the code folder (DEV_Tastebuds, or `python3 tastebuds.py`) only tells you about
the new version; update it with `git pull`.

## Channels

Channels are the pools your movies are drawn from. Open **Channels** to add as
many as you like — and toggle, **edit**, or remove any. There are five kinds:

- **Genre** — pick one or more genres and a style.
- **More like a movie** — name a film you love; you get TMDb's neighbours of it.
- **Films by a person** — a director or actor; you get films they were cast or
  crew on.
- **Festival or award** — pick Sundance, Cannes, Berlin, Venice, the Oscars, or
  search for another, then choose films that were *shown*, *nominated*, or
  *awarded* there. TMDb doesn't offer this information to apps yet, so it comes
  from [Wikidata](https://www.wikidata.org), the free database behind Wikipedia.
  Volunteers write it, so some films are missing, more so for smaller festivals.
  The first lookup of a festival can take a minute. It runs in the background, so
  you can add the channel right away.
  To see what it knows about one:
  `python3 tastebuds.py --festival "Sundance Film Festival"`
- **Keyword** — search TMDb's tags and pick a real one (shown with its film
  count), with an **any / all** switch when you add several.

For the genre and keyword kinds, a **style** sets the sort and quality floor:

- *Popular* — sorted by popularity, modest quality floor
- *Acclaimed* — sorted by rating, higher vote threshold
- *Hidden gems* — high rating, lower popularity (surfaces obscure films)

Whatever your channels surface, the recommender ranks it by your taste — so the
pools just need to point in roughly the right direction. Channels live in
`channels.json`, so you can also edit them by hand.

## Files

| File | Tracked by git? | What it is |
|------|-----------------|------------|
| `tastebuds.py` | yes | the whole app |
| `channels.json` | **no** (git-ignored) | your channels — created when you add your first one (onboarding or the Channels panel) |
| `movies.md` | **no** (git-ignored) | your personal ratings |
| `watchlist.md` | **no** (git-ignored) | your personal watchlist |
| `not-interested.md` | **no** (git-ignored) | films you marked *Not interested* |
| `providers.json` | **no** (git-ignored) | your country + chosen streaming services |
| `friends.json` | **no** (git-ignored) | imported friends (one entry per friend: likes, dislikes, watchlist, seen ids, and their taste model when shared) |
| `director_cache.json` | **no** (git-ignored) | cached director names — auto-created, makes cards load faster |
| `festival_cache.json` | **no** (git-ignored) | which films belong to your festival channels — auto-created, refreshed monthly |
| `*-tastebuds.json` | **no** (git-ignored) | your taste file, when you save one to share |
| `poster_cache.json` | **no** (git-ignored) | cached poster paths for the watchlist view — auto-created |
| `model_weights.json` | **no** (git-ignored) | how strongly each reaction trains your model — set in the Model panel |
| `tmdb_key.txt` | **no** (git-ignored) | your private API key |
| `lan_token.txt` | **no** (git-ignored) | the private pairing token for your phones — created the first time you turn on pairing |
| `pairing.json` | **no** (git-ignored) | whether pairing switches on by itself at start (the Pair panel checkbox) |

The data files are git-ignored so a public repo never leaks your taste log or
key. The script recreates empty `movies.md` / `watchlist.md` from built-in
templates whenever they're missing, so a fresh clone just works.

## Recommender

The [`ml-recommender/`](ml-recommender/) folder has a working recommender that
learns from your ratings in three stages: **content similarity** while labels
are few, a compact **logistic-regression model** once you've rated enough, and a
**factorization machine** [10] — the same linear model plus learned pairwise
feature interactions ("English-language × Animation") — which takes over
automatically, but *only* when it beats the linear model in cross-validation by
a clear margin. That conservatism is deliberate: across recommender-systems
research, well-tuned simple models beat complex ones far more often than
published results suggest [11, 12, 13], so every upgrade here has to prove
itself on *your* data before it touches your recommendations — and the Model
panel's **model switch** overrides the automatic choice whenever you want the
final say. Everything is NumPy-only, with a Core ML export for on-device use in
the works; see its [README](ml-recommender/README.md) for the details.

## How movie night decides (and why)

Movie night is a small group recommender system. Its design follows what the
group-recommendation literature has found empirically:

**Score-level aggregation (an ensemble), not a merged model.** Every
participant's taste model scores every candidate, and a group operator combines
those scores at decision time. Keeping per-person scores intact is what makes a
veto expressible — least misery is a minimum over members, which no single
merged weight vector can represent — and it is also what keeps every pick
explainable per person [5, 6].

**Watchlists are a head start, not a verdict.** A film on everyone's watchlist
gets a bonus worth a quarter of the score scale, and a film on some of them gets
a proportional share. So wanting to see a film counts, but a film that suits the
group's taste clearly better still wins, whichever decision rule is chosen.

**Rank normalization.** Model probabilities and similarity scores live on
different scales, so each participant's scores are converted to percentile
ranks over the shared candidate pool before combining — the standard
rank-aggregation approach in group recommendation [7].

**Three decision rules, chosen by the group.** *Nobody suffers* (least misery:
a film's group score is its lowest fan's score), *Crowd pleaser* (the average),
and *Best of both* (average without misery: the mean, but films below any one
person's floor sink to the back). These are the strategies people naturally use
when choosing for their own groups [5]. The literature finds no single best
rule: two large user studies showed the most effective strategy depends on how
much the group's preferences diverge [1]; the average often wins on accuracy in
benchmarks over ephemeral groups [2] while least misery wins in other domains
[3]; and which rule is used measurably affects how well people understand the
recommendation [4]. *Nobody suffers* is the default because a movie night is a
single shared experience: one person's misery costs the evening more than extra
average enthusiasm gains it [5, 6].

**Short per-person explanations.** Each projection carries one line per
participant — the top feature contributions from their model, or the nearest
film they liked. Explanations that reference every group member's preferences
improve perceived fairness, consensus, and satisfaction [8], and people
struggle to judge group picks without them [9]; at the same time, longer and
more detailed explanations do not improve actual understanding [4], so the
lines stay short.

Numbered citations are collected in [References](#references) at the end.

## Tests

A small test suite covers the fragile parts (markdown parsing, atomic writes,
the ranking metrics, and how ratings become training labels). The rater tests
use only the standard library; the recommender tests need NumPy and skip
automatically if it isn't installed. From the repo root:

```bash
python3 -m unittest discover -s tests -v
```

The same suite runs automatically on macOS, Windows, and Linux for every push
(`.github/workflows/tests.yml`).

## Making a release

The downloads for friends are built by GitHub Actions
(`.github/workflows/release.yml`) — no Mac or Windows build machine needed.

1. Bump `VERSION` near the top of `tastebuds.py` (e.g. `"1.0.1"`), commit, push.
2. Tag it with the same number and push the tag:
   `git tag v1.0.1 && git push origin v1.0.1`
3. The workflow runs the tests, builds the Mac `.dmg` and the Windows installer,
   runs `--selftest` on each built app, and attaches both to a **draft** release.
   Check it under **Releases**, then press **Publish**. From then on, downloaded
   copies find it under **About → Check for updates**. (The updater looks for
   the two file names the workflow uses, so keep them as they are.)

For a dry run without a release, use **Actions → release → Run workflow**; the
builds are attached to the run as downloadable artifacts.

## References

1. Barile, F., Draws, T., Inel, O., et al. (2023). Evaluating explainable social
   choice-based aggregation strategies for group recommendation. *User Modeling
   and User-Adapted Interaction*, 33.
2. Ceh-Varela, E., Cao, H., & Lauw, H. W. (2022). Performance evaluation of
   aggregation-based group recommender systems for ephemeral groups. *ACM
   Transactions on Intelligent Systems and Technology*, 13(6).
3. Ahmad, H. S., Nurjanah, D., & Rismala, R. (2017). A combination of individual
   model on memory-based group recommender system to the books domain. *5th
   International Conference on Information and Communication Technology*.
4. Waterschoot, C., Barile, F., & Tintarev, N. (2025). With friends like these,
   who needs explanations? Evaluating user understanding of group
   recommendations. *Proceedings of the 33rd ACM Conference on User Modeling,
   Adaptation and Personalization (UMAP)*.
5. Masthoff, J. (2015). Group recommender systems: Aggregation, satisfaction and
   group attributes. In *Recommender Systems Handbook* (2nd ed.). Springer.
6. O'Connor, M., Cosley, D., Konstan, J. A., & Riedl, J. (2001). PolyLens: A
   recommender system for groups of users. *Proceedings of ECSCW 2001*.
7. Baltrunas, L., Makcinskas, T., & Ricci, F. (2010). Group recommendations with
   rank aggregation and collaborative filtering. *Proceedings of the 4th ACM
   Conference on Recommender Systems (RecSys)*.
8. Tran, T. N. T., Atas, M., Felfernig, A., et al. (2019). Towards social
   choice-based explanations in group recommender systems. *Proceedings of the
   27th ACM Conference on User Modeling, Adaptation and Personalization (UMAP)*.
9. Dokoupil, P., Peska, L., & Barile, F. (2025). Effects of quantitative
   explanations on fairness perception in group recommender systems.
   *Proceedings of the 33rd ACM Conference on User Modeling, Adaptation and
   Personalization (UMAP)*.
10. Rendle, S. (2010). Factorization machines. *Proceedings of the 10th IEEE
    International Conference on Data Mining (ICDM)*.
11. Ferrari Dacrema, M., Cremonesi, P., & Jannach, D. (2019). Are we really
    making much progress? A worrying analysis of recent neural recommendation
    approaches. *Proceedings of the 13th ACM Conference on Recommender Systems
    (RecSys)*.
12. Rendle, S., Zhang, L., & Koren, Y. (2019). On the difficulty of evaluating
    baselines: A study on recommender systems. *arXiv:1905.01395*.
13. Anelli, V. W., Bellogín, A., Di Noia, T., et al. (2022). Top-N
    recommendation algorithms: A quest for the state-of-the-art. *Proceedings
    of the 30th ACM Conference on User Modeling, Adaptation and Personalization
    (UMAP)*.

## Credits

Festival and award information comes from [Wikidata](https://www.wikidata.org)
(public domain, CC0).

Movie data and images come from [The Movie Database (TMDB)](https://www.themoviedb.org).
This product uses the TMDB API but is not endorsed or certified by TMDB.

## License

Released under the [MIT License](LICENSE) — © 2026 Vlad Giurgiu. You're free to
use, modify, and distribute it; it comes with no warranty.
