# UKI Free-to-Play Search Demand

> **Where this runs:** this public repo holds the code, the data and the daily refresh. GitHub Actions minutes are free on public repos. The daily workflow writes `latest.json` / `latest.js` at the top level and in `docs/` (served by GitHub Pages) for the dashboard's **Get latest data** button. The old private repo is no longer used.

Created by Jacob Whitmore, for the Free-to-Play team (Super 6 and ITV7).

A sister of the UK Betting Demand dashboard, built on the same code. It shows UK Google Trends demand for Free-to-Play (FTP) games, split into **Sports FTP** and **Gaming FTP**, so that FTP performance (entries, players) can be read against the market. For example, if Super 6 entries fall over a few weeks and Super 6, FPL and prediction searches fall too, the market is the likely cause. The dashboard refreshes itself on GitHub and needs no Claude usage to run.

FTP games are non-licensed: no deposit is needed to play. That is why they can be supported on Sky Sports, ITV and other channels where gambling advertising is restricted.

## How to view it

Every refresh saves the whole dashboard as one file in this repository: **`dashboard.html`**, plus a copy at **`site/index.html`** ready to host.

- **Host it:** download `site/index.html` and drop it into quick.flutteruki.com.
- **Open it locally:** download `dashboard.html` (*Download raw file*, top right) and double-click it. It needs no install and works offline.

The **⟳ Get latest data** button loads the newest daily data from this repo, so a hosted or emailed copy never goes stale. The top bar shows when the data was refreshed.

The **View** toggle in the top bar (All FTP / Sports FTP / Gaming FTP) filters every tab. It sits in the page address (`?vertical=sports`), so you can share a link to a single view.

## How to refresh it

- **Automatically:** every day at about 6am UK time, with back-up runs at 9am and 1pm in case GitHub starts the first one late.
- **On demand:** Actions → **Daily Google Trends refresh** → **Run workflow**. Leave *force* unticked for a normal refresh; tick it to re-pull everything.

A normal refresh takes 20–40 minutes, because it waits between Google requests so it is not blocked. A forced refresh can hit Google's rate limit before it finishes. When that happens it stops cleanly, keeps the good data, and the next run fills in the rest.

**Editing the page or config** (`index.html`, `config.json`, `data/fixtures.json`, `data/jackpots.json`, `data/ftp_ads.json`) rebuilds `dashboard.html` within a minute without calling Google.

## What is on each tab

| Tab | What it answers |
|---|---|
| 01 Overview | Combined FTP demand: WOW headline, then YOY and 2YOY; fixture popularity; daily chart (last 8 weeks or month to date) with jackpot markers and an optional UK rainfall overlay; "What changed", including what drove the move (Premier League gameweeks, international breaks, FPL deadlines, jackpots); topic table by FTP category, with a combined row per category |
| 02 Weekly Analysis | Any completed Monday–Sunday week for a topic, a category or everything combined: WOW, YOY, 2YOY; a Google Trends-style compare chart; last 120 days daily; example queries; that week's fixtures |
| 03 Monthly Analysis | 24-month monthly average, month to date vs last year, queries. Uses exactly the same figures as Overview's month to date |
| 04 FTP Category Trends | Prediction, Fantasy, Trivia, Elimination (Sports) and Spin & win, Gaming free offers (Gaming): each category's WOW/MOM, YOY, 2YOY, 13-week momentum and 26-week outlook, and a weekly chart of all categories on one indexed scale |
| 05 Competitors | Competitor FTP games from the competitor slides (mechanic, jackpot, prizes) with search interest on one scale (joined through Super 6), plus each game's own YOY and momentum |
| 06 Event Demand | Football fixture popularity (ESPN), weekly or monthly, by competition, with **★** on matches that have in-stadium FTP advertising, plus the big racing days |
| 07 Outlook | 26-week seasonal forecast per topic or category, with method note and back-test |
| 08 Reporting & Exports | Plain-text weekly flash (by category, our games, gameweeks, jackpots) to paste into email or Teams; CSV exports; data status |

Every metric has an **i** icon explaining it. Every chart has **Copy PNG** and **⤓ PNG** buttons.

## What is tracked (`config.json`)

**Topics** each have a `vertical` (sports or gaming), a `category` (the FTP category) and a `group` (the term group from the FTP brief). Where Google Trends has a **topic** it is used, because a topic counts every way people search for the subject: Prediction game, Fantasy football, Fantasy Premier League, Sky Sports, ITV, Slot machine, and the Premier League, Champions League and World Cup (the same IDs as the betting dashboard). The FTP game names (Super 6, ITV7, Super Spins, Prize Machine and the competitor games) have no topic, so they are **search terms**, and only that exact wording counts.

**Context topics** (`"in_combined": false`): Sky Sports, ITV, the football competitions, "free to play", "free bet" and slot machines. They are shown so you can see the broadcast and football backdrop, but they are kept out of the headline because they are far broader than FTP.

**Adding a topic:** add an entry with an `id`, `label`, `term`, `vertical` and `category`. To have the refresh find the Google Trends topic ID for you, set `"term": null` and add `search` (the text to type), `titles` (the topic names to accept) and optionally `type`. The ID it finds goes into `data/topic_ids.json`, and the match is logged in `data/topic_resolution.json` for you to check. `config.json` itself is never rewritten. A topic with no match stays hidden until you set its term by hand. The weekly Google request for a topic is generated automatically.

**Queries:** examples listed under each topic. They are not the topic figure; Google's whole topic or term is.

**Competitors** (`competitors`): game, brand, sport, mechanic, jackpot, prizes and the search term. They are pulled in groups of up to five terms, each group including `competitor_anchor` (Super 6), so all competitors sit on one scale, like the betting dashboard's brand chart.

**Brands:** our FTP brands (Super 6, Sky Bet Free-to-Play, Paddy Power free games, Betfair free games) are kept in config with `"brand_intelligence": false`, so they are not pulled and don't clash with Share of Search reporting.

## Hand-edited data files

| File | What to put in it |
|---|---|
| `data/jackpots.json` | Big jackpot wins (date, game, amount). Drawn as dashed gold lines on every demand chart and noted in "What changed" and the flash |
| `data/ftp_ads.json` | Matches with in-stadium FTP advertising: `clubs` (every home match at that ground, optionally `from` / `to`) or single `matches`. They get a ★ on Event Demand and Weekly Analysis |
| `data/fixtures.json` | Other key events (racing, tournaments). Big ITV Racing days are included |

## How to read it

- **Google Trends is relative interest, not volume.** A term's share of all UK searches, scaled 0–100 inside one request.
- **Compare % changes, not levels, across topics.** Each topic is on its own scale.
- **Combined figures:** each topic is indexed to its own last-year average (= 100), then the topics are averaged with equal weight. This way a big term (Fantasy Premier League) never swamps a small one (Super 6), and the 0–100 scales of different topics are never mixed.
- **Labels:** WOW (week on week), MOM (same day numbers last month), YOY (same weekdays 364 days earlier), 2YOY (728 days earlier).
- **Exact-period comparisons:** the last completed week and month to date come from a separate pull of just the compared periods, as the Google Trends site does. That stops small terms rounding to 0%.
- **Too sparse:** low-volume terms come back from Google with zero days. A week with two or more zero days, or an average under 3, is not compared. Expect this for several competitor games.
- **Gameweeks:** Premier League kick-offs are grouped into gameweeks, and the FPL deadline is shown as 90 minutes before the first kick-off.
- **Weather (exploratory):** UK daily rain and temperature, averaged over London, Birmingham, Manchester, Glasgow, Cardiff and Belfast (Open-Meteo, free). The note compares wet days with dry days for the same weekday. Correlation is not cause.

## Google rate limits

The fetcher pauses 6–14 seconds between requests, backs off when Google returns "too many requests", stops after three blocked requests in a row, and never overwrites good data with a failure (the dashboard marks stale data). Daily series refresh every day, example queries every three days, and five-year weekly series every six days.

## Set-up (one-off)

1. Nothing is needed for publishing: the workflow commits to this repo with its built-in token. **Settings → Pages** serves `main` / `docs`.
2. **`SERPAPI_KEY`** and **`TRENDS_PROXY`** are optional. Without them the fetcher calls Google Trends directly.

## Files

| File | What it is |
|---|---|
| `dashboard.html`, `site/index.html` | The whole dashboard in one file, rebuilt on every refresh |
| `index.html` | The dashboard page source (loads `data/*.js`) |
| `config.json` | Topics, categories, competitors, fixtures, weather, refresh intervals |
| `data/trends.json` | All Google Trends data (source of truth) |
| `data/matches.json` | Football fixtures and results (ESPN) |
| `data/status.json` | Last success / error per dataset |
| `data/latest.json`, `data/latest.js` | Copied to `latest.*` and `docs/latest.*` for the Get latest data button |
| `scripts/fetch_trends.py` | The fetcher and page builder (standard-library Python, no installs) |
| `.github/workflows/daily.yml` | The daily refresh job |

**Run it on your own computer:** `python3 scripts/fetch_trends.py`. On a company network that inspects TLS, set `TRENDS_RELAX_X509_STRICT=1` first. Google may still rate-limit office networks, so GitHub Actions is the normal place to run it.

## Backlog

- Google Search Console: brand / non-brand clicks for the FTP sites (Super 6, ITV7), as on the betting backlog.
- Super 6 entries and ITV7 players overlaid on search demand, once an export is available.
- In-stadium FTP ad fixtures (`data/ftp_ads.json`) to be filled in by the FTP team.
