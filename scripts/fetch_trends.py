#!/usr/bin/env python3
"""
UKI Free-to-Play Search Demand - Google Trends fetcher and page builder (United Kingdom only).

A sister of the UK Betting Demand dashboard: same Google Trends client, rate limiting,
ESPN fixture feed and single-file build, extended for Free-to-Play (FTP):

  * topics carry a `vertical` (sports | gaming) for the dashboard's Sports / Gaming toggle
  * competitor FTP games get their own weekly series plus shared-scale groups
    (joined through `competitor_anchor`, like the betting dashboard's brand groups)
  * big jackpot wins (data/jackpots.json) and in-stadium FTP ad fixtures
    (data/ftp_ads.json) are built into the page
  * optional daily UK weather (Open-Meteo, free, no key) for the weather overlay

What it writes
  data/trends.json        all Google Trends data (source of truth)
  data/status.json        last success / error per dataset
  data/topic_ids.json     topic IDs looked up through Trends autocomplete (config.json is never rewritten)
  data/topic_resolution.json  what each lookup matched, to check by hand
  data/trends.js, data/fixtures.js   what index.html loads
  data/latest.json, data/latest.js   copied to the public data repo for the "Get latest data" button
  dashboard.html          the whole dashboard in one self-contained file (Chart.js and data inlined)
  site/index.html         the same file, named for hosting (drop it into quick.flutteruki.com)

No third-party packages: standard-library Python 3.9+ only.

Usage
  python3 scripts/fetch_trends.py              # refresh whatever is stale
  python3 scripts/fetch_trends.py --force      # refresh everything
  python3 scripts/fetch_trends.py --only topic_fpl,yoy:/g/11bwf528_3   # named datasets only
  python3 scripts/fetch_trends.py --build-only # no network, just rebuild the page files

Environment (all optional)
  SERPAPI_KEY       SerpApi Google Trends as a fallback when Google rate-limits us
                    (weekly series only; the daily and compare pulls need Google's
                    compare-time-periods mode)
  TRENDS_PROVIDER   "google" (default), "serpapi" or "auto" (default when SERPAPI_KEY is set)
  HTTPS_PROXY       standard proxy variable, honoured by urllib
  TRENDS_MIN_SLEEP / TRENDS_MAX_SLEEP   seconds between requests (default 6/14)
  TRENDS_RELAX_X509_STRICT=1   for local runs behind a company TLS-inspection proxy:
                    keeps certificate checking on but drops Python 3.13's extra strict flag

How it avoids getting blocked (unchanged from the betting dashboard)
  * one warm-up page load to collect Google's cookie, then reuse it
  * browser-like headers, a single session, no parallel requests
  * a randomised 6-14 s pause between every request
  * on HTTP 429 it backs off (60 s, 120 s, 240 s, with jitter) and retries
  * a circuit breaker: after 3 blocked requests in a row it stops calling Google for the run
  * each dataset has a time-to-live, so a back-up run only pulls what is out of date
  * a failed pull never overwrites good data: the last good copy is kept and marked stale
"""

from __future__ import annotations

import argparse
import datetime as dt
import http.cookiejar
import json
import os
import random
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CONFIG = ROOT / "config.json"
TRENDS_JSON = DATA / "trends.json"
STATUS_JSON = DATA / "status.json"
FIXTURES_JSON = DATA / "fixtures.json"
MATCHES_JSON = DATA / "matches.json"
JACKPOTS_JSON = DATA / "jackpots.json"
FTP_ADS_JSON = DATA / "ftp_ads.json"
TOPIC_IDS_JSON = DATA / "topic_ids.json"
RESOLUTION_JSON = DATA / "topic_resolution.json"
ESPN = "https://site.api.espn.com/apis/site/v2/sports/soccer/{code}/scoreboard?dates={ymd}"
LATEST_VAR = "UKF2P_LATEST"  # global the page's "Get latest data" button looks for in latest.js

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
MIN_SLEEP = float(os.environ.get("TRENDS_MIN_SLEEP", "6"))
MAX_SLEEP = float(os.environ.get("TRENDS_MAX_SLEEP", "14"))
BACKOFF = [60, 120, 240]
BREAKER_LIMIT = 3


def _ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if os.environ.get("TRENDS_RELAX_X509_STRICT") == "1" and hasattr(ssl, "VERIFY_X509_STRICT"):
        ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return ctx


SSL_CTX = _ssl_context()
HTTPS = urllib.request.HTTPSHandler(context=SSL_CTX)


class Blocked(Exception):
    """Google answered 429 (or similar) after all retries."""


def log(msg: str) -> None:
    print(f"[{dt.datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def today_utc() -> dt.date:
    return dt.datetime.now(dt.timezone.utc).date()


def pause() -> None:
    time.sleep(random.uniform(MIN_SLEEP, MAX_SLEEP))


def strip_xssi(text: str) -> dict:
    """Trends prefixes JSON with )]}' to stop hijacking; drop it."""
    i = text.find("{")
    if i < 0:
        raise ValueError("no JSON object in response")
    return json.loads(text[i:])


def slug(s: str) -> str:
    """Same rule as slugQ() in index.html: lower case, runs of other characters -> '_'."""
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


def http_json(url: str, timeout: int = 60) -> dict | list:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.build_opener(HTTPS).open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


# --------------------------------------------------------------------------- #
# Provider 1: Google Trends web endpoints (free)
# --------------------------------------------------------------------------- #
class GoogleTrends:
    BASE = "https://trends.google.com/trends/api"

    def __init__(self, hl: str, geo: str):
        self.hl = hl
        self.geo = geo
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar), HTTPS)
        self.warmed = False

    def _get(self, url: str) -> str:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": UA,
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": f"{self.hl},en;q=0.8",
                "Referer": f"https://trends.google.com/trends/explore?geo={self.geo}&hl={self.hl}",
            },
        )
        for attempt in range(len(BACKOFF) + 1):
            try:
                with self.opener.open(req, timeout=40) as r:
                    return r.read().decode("utf-8")
            except urllib.error.HTTPError as e:
                if e.code in (429, 503) and attempt < len(BACKOFF):
                    wait = BACKOFF[attempt] + random.uniform(0, 20)
                    log(f"  HTTP {e.code}, backing off {wait:.0f}s")
                    time.sleep(wait)
                    continue
                if e.code in (429, 503):
                    raise Blocked(f"HTTP {e.code}") from e
                raise
        raise Blocked("retries exhausted")

    def warm_up(self) -> None:
        if self.warmed:
            return
        try:
            self._get(f"https://trends.google.com/trends/explore?geo={self.geo}&hl={self.hl}")
        except Blocked:
            raise
        except Exception as e:  # cookie page failing is not fatal
            log(f"  warm-up page failed ({e}); continuing")
        self.warmed = True
        pause()

    def _explore(self, terms: list[str], time_range) -> list[dict]:
        times = time_range if isinstance(time_range, list) else [time_range] * len(terms)
        req = {
            "comparisonItem": [{"keyword": t, "geo": self.geo, "time": tm} for t, tm in zip(terms, times)],
            "category": 0,
            "property": "",
        }
        url = f"{self.BASE}/explore?hl={self.hl}&tz=0&req=" + urllib.parse.quote(json.dumps(req))
        return strip_xssi(self._get(url))["widgets"]

    def _widget(self, kind: str, widget: dict) -> dict:
        url = (
            f"{self.BASE}/widgetdata/{kind}?hl={self.hl}&tz=0&req="
            + urllib.parse.quote(json.dumps(widget["request"]))
            + "&token="
            + widget["token"]
        )
        return strip_xssi(self._get(url))

    def timeseries(self, terms: list[str], time_range: str) -> dict:
        self.warm_up()
        widgets = self._explore(terms, time_range)
        w = next(x for x in widgets if x["id"] == "TIMESERIES")
        pause()
        d = self._widget("multiline", w)
        rows = d["default"]["timelineData"]
        return {
            "t": [int(r["time"]) for r in rows],
            "v": [r["value"] for r in rows],
            "p": [1 if r.get("isPartial") else 0 for r in rows],
        }

    def multirange(self, term: str, ranges: list[str]) -> dict:
        """One term over several date ranges on ONE shared scale (Trends' compare-time-periods)."""
        self.warm_up()
        widgets = self._explore([term] * len(ranges), ranges)
        w = next(x for x in widgets if x["id"] == "TIMESERIES")
        pause()
        rows = self._widget("multirange", w)["default"]["timelineData"]
        n = len(ranges)
        return {
            "ranges": ranges,
            "t": [int(rows[0]["columnData"][i]["time"]) for i in range(n)],
            "v": [[r["columnData"][i]["value"] for r in rows] for i in range(n)],
            "p": [[1 if r["columnData"][i].get("isPartial") else 0 for r in rows] for i in range(n)],
        }

    def autocomplete(self, text: str) -> list[dict]:
        """Topic suggestions Google Trends shows in its search box: [{mid, title, type}]."""
        self.warm_up()
        d = strip_xssi(self._get(f"{self.BASE}/autocomplete/{urllib.parse.quote(text)}?hl={self.hl}&tz=0"))
        return d.get("default", {}).get("topics", [])


# --------------------------------------------------------------------------- #
# Provider 2: SerpApi (paid, optional) - same output shape, weekly series only
# --------------------------------------------------------------------------- #
class SerpApi:
    URL = "https://serpapi.com/search.json"

    def __init__(self, key: str, hl: str, geo: str):
        self.key, self.hl, self.geo = key, hl.split("-")[0], geo

    def _call(self, **params) -> dict:
        params.update({"engine": "google_trends", "api_key": self.key, "geo": self.geo, "hl": self.hl, "tz": "0"})
        d = http_json(self.URL + "?" + urllib.parse.urlencode(params))
        if "error" in d:
            raise RuntimeError(d["error"])
        return d

    def timeseries(self, terms: list[str], time_range: str) -> dict:
        d = self._call(q=",".join(terms), date=time_range, data_type="TIMESERIES")
        rows = d["interest_over_time"]["timeline_data"]
        return {
            "t": [int(r["timestamp"]) for r in rows],
            "v": [[int(x.get("extracted_value", 0)) for x in r["values"]] for r in rows],
            "p": [1 if r.get("partial_data") else 0 for r in rows],
        }

    def multirange(self, term: str, ranges: list[str]) -> dict:
        raise NotImplementedError("daily compare-time-periods pulls are Google-only")

    def autocomplete(self, text: str) -> list[dict]:
        raise NotImplementedError("topic lookup is Google-only")


# --------------------------------------------------------------------------- #
# Football fixtures and results (ESPN public scoreboard, no key) - as the betting dashboard
# --------------------------------------------------------------------------- #
def _espn(code: str, day: dt.date) -> dict:
    return http_json(ESPN.format(code=code, ymd=day.strftime("%Y%m%d")), timeout=30)


def fetch_matches(cfg: dict) -> dict:
    """Fixtures/results for each league in config, past `days_back` to `days_ahead`,
    plus the same window `compare_years_back` years earlier (364-day steps) for
    year-on-year fixture comparisons. Finished days are cached for good."""
    store = load_json(MATCHES_JSON, {"days": {}, "matches": {}})
    today = today_utc()
    start, end = today - dt.timedelta(days=cfg["days_back"]), today + dt.timedelta(days=cfg["days_ahead"])
    windows = [(start - dt.timedelta(days=364 * k), end - dt.timedelta(days=364 * k)) for k in range(cfg.get("compare_years_back", 0) + 1)]
    home = set(cfg.get("home_nations", []))
    leagues = [(c, lg, False) for c, lg in cfg["leagues"].items()] + [(c, lg, True) for c, lg in cfg.get("international", {}).items()]
    recent = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=3)).isoformat()
    calls = 0
    for code, lg, intl in leagues:
        for w0, w1 in windows:
            try:
                first = _espn(code, min(today, w1))
                calls += 1
            except Exception as e:  # noqa: BLE001
                log(f"  fixtures {code}: {e}")
                continue
            league = (first.get("leagues") or [{}])[0]
            cal = league.get("calendar", [])
            days = []
            if league.get("calendarType") == "day" and len(cal) > 3:
                days = sorted({dt.date.fromisoformat(s[:10]) for s in cal if isinstance(s, str)})
                days = [d for d in days if w0 <= d <= w1]
            if not days:
                midweek = lg.get("midweek_only", False)
                days = [w0 + dt.timedelta(days=i) for i in range((w1 - w0).days + 1)]
                days = [d for d in days if not midweek or d.weekday() in (1, 2, 3)]
            for d in days:
                key = f"{code}:{d.isoformat()}"
                seen = store["days"].get(key)
                if seen and d < today - dt.timedelta(days=3) and seen.get("final"):
                    continue
                if seen and d > today and seen.get("at", "") > recent:
                    continue
                try:
                    j = _espn(code, d)
                    calls += 1
                    time.sleep(0.2)
                except Exception as e:  # noqa: BLE001
                    log(f"  fixtures {code} {d}: {e}")
                    continue
                final = True
                for ev in j.get("events", []):
                    comp = ev["competitions"][0]["competitors"]
                    h = next((c for c in comp if c["homeAway"] == "home"), None)
                    a = next((c for c in comp if c["homeAway"] == "away"), None)
                    if not h or not a:
                        continue
                    hn, an = h["team"]["displayName"], a["team"]["displayName"]
                    if intl and hn not in home and an not in home:
                        continue
                    state = ev["status"]["type"]["state"]
                    final = final and state == "post"
                    store["matches"][ev["id"]] = [code, ev["date"], hn, an,
                                                  f'{h.get("score","")}-{a.get("score","")}' if state == "post" else "", state]
                store["days"][key] = {"at": now_iso(), "final": final}
    keep = lambda day: any((w0 - dt.timedelta(days=7)).isoformat() <= day <= (w1 + dt.timedelta(days=7)).isoformat() for w0, w1 in windows)  # noqa: E731
    store["matches"] = {k: v for k, v in store["matches"].items() if keep(v[1][:10])}
    store["days"] = {k: v for k, v in store["days"].items() if keep(k.split(":")[1])}
    store["updated"] = now_iso()
    MATCHES_JSON.write_text(json.dumps(store, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    log(f"fixtures: {len(store['matches'])} matches across {len(windows)} window(s) ({calls} ESPN calls)")
    return store


# --------------------------------------------------------------------------- #
# UK weather (Open-Meteo, free, no key): daily rain and mean temperature, averaged over cities
# --------------------------------------------------------------------------- #
def fetch_weather(wcfg: dict, days: int) -> dict:
    locs = wcfg["locations"]
    lat = ",".join(str(l["lat"]) for l in locs)
    lon = ",".join(str(l["lon"]) for l in locs)
    end = today_utc() - dt.timedelta(days=1)
    start = end - dt.timedelta(days=days)
    common = f"latitude={lat}&longitude={lon}&daily=precipitation_sum,temperature_2m_mean&timezone=Europe%2FLondon"
    # The archive lags a few days, so the most recent days come from the forecast API's past_days.
    arch = http_json(f"https://archive-api.open-meteo.com/v1/archive?{common}&start_date={start}&end_date={end - dt.timedelta(days=6)}")
    recent = http_json(f"https://api.open-meteo.com/v1/forecast?{common}&past_days=14&forecast_days=1")
    by_day: dict[str, list[list[float]]] = {}
    for src in (arch, recent):  # recent last, so it fills the archive's missing days
        for loc in (src if isinstance(src, list) else [src]):
            d = loc["daily"]
            for k, day in enumerate(d["time"]):
                if day > end.isoformat():
                    continue
                r, t = d["precipitation_sum"][k], d["temperature_2m_mean"][k]
                if r is None or t is None:
                    continue
                by_day.setdefault(day, [[], []])
                by_day[day][0].append(r)
                by_day[day][1].append(t)
    dates = sorted(by_day)
    return {
        "locations": [l["name"] for l in locs],
        "dates": dates,
        "rain": [round(sum(by_day[d][0]) / len(by_day[d][0]), 2) for d in dates],
        "temp": [round(sum(by_day[d][1]) / len(by_day[d][1]), 2) for d in dates],
    }


# --------------------------------------------------------------------------- #
# Config helpers
# --------------------------------------------------------------------------- #
def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def effective_config(config: dict) -> dict:
    """config.json plus topic IDs looked up earlier (data/topic_ids.json). config.json is never rewritten."""
    ids = load_json(TOPIC_IDS_JSON, {})
    for t in config["topics"]:
        hit = ids.get(t["id"])
        if not t.get("term") and hit:
            t["term"] = hit["term"]
            t.setdefault("trends_name", f'{hit["title"]} (Google Trends topic: {hit["type"]}, looked up automatically)')
        t.setdefault("queries", [])
        t.setdefault("vertical", "sports")
    config["groups"] = build_groups(config)
    return config


def build_groups(config: dict) -> dict:
    """Every weekly five-year Google request, generated from topics, queries and competitors.
    Each group is ONE request with up to 5 terms on one 0-100 scale."""
    ttl = config.get("intervals", {}).get("weekly_ttl_hours", 144)
    groups: dict = {}
    topic_terms = {t["term"] for t in config["topics"] if t.get("term")}
    for t in config["topics"]:
        if not t.get("term"):
            continue
        groups["topic_" + t["id"]] = {"family": "topic", "topic": t["id"], "terms": [t["term"]], "time": "today 5-y", "ttl_hours": ttl}
        for q in t.get("queries", []):
            groups.setdefault("q_" + slug(q), {"family": "query", "topic": t["id"], "terms": [q], "time": "today 5-y", "ttl_hours": ttl})
    comps = config.get("competitors", [])
    for c in comps:
        if c["term"] in topic_terms:
            continue  # already pulled as a topic; the page reuses that series
        groups["comp_" + c["id"]] = {"family": "competitor", "competitor": c["id"], "terms": [c["term"]], "time": "today 5-y", "ttl_hours": ttl}
    anchor = config.get("competitor_anchor")
    if anchor and comps:
        others = list(dict.fromkeys(c["term"] for c in comps if c["term"] != anchor))
        for i in range(0, len(others), 4):
            groups[f"cs{i // 4 + 1}"] = {"family": "competitor_shared", "terms": [anchor] + others[i:i + 4], "time": "today 5-y", "ttl_hours": ttl}
    if config.get("brand_intelligence"):
        a = config.get("anchor")
        bterms = [b["term"] for b in config.get("brands", []) if b["term"] != a]
        for i in range(0, len(bterms), 4):
            groups[f"br{i // 4 + 1}"] = {"family": "brand", "terms": [a] + bterms[i:i + 4], "time": "today 5-y", "ttl_hours": ttl}
    return groups


def is_stale(status: dict, key: str, ttl_hours: float) -> bool:
    s = status.get(key, {})
    if not s.get("ok_at"):
        return True
    last = dt.datetime.strptime(s["ok_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    return dt.datetime.now(dt.timezone.utc) - last > dt.timedelta(hours=ttl_hours)


def yoy_ranges(days: int, years_back: int) -> list[str]:
    """Last `days` days to yesterday, plus the same weekdays 1..years_back years earlier (364-day steps)."""
    end = today_utc() - dt.timedelta(days=1)
    out = []
    for k in range(years_back + 1):
        e = end - dt.timedelta(days=364 * k)
        out.append(f"{(e - dt.timedelta(days=days - 1)).isoformat()} {e.isoformat()}")
    return out


def last_complete_day(trends: dict, config: dict) -> dt.date:
    """Last non-partial day of the first topic's daily series (what the page calls REF.last)."""
    yoy = trends.get("yoy", {})
    for t in config["topics"]:
        y = yoy.get(t.get("term"))
        if y and y.get("v"):
            n = len(y["v"][0])
            last = n - 1
            while last > 0 and y["p"][0][last]:
                last -= 1
            return dt.datetime.fromtimestamp(y["t"][0], dt.timezone.utc).date() + dt.timedelta(days=last)
    return today_utc() - dt.timedelta(days=2)


def compare_ranges(per: str, last: dt.date) -> list[str] | None:
    """The four exact periods the Overview compares: this period, the one before, and the same
    weekdays 364 and 728 days earlier. Week = last completed Monday-Sunday week; mtd = month to date."""
    r = lambda a, b: f"{a.isoformat()} {b.isoformat()}"  # noqa: E731
    if per == "week":
        sun = last - dt.timedelta(days=(last.weekday() + 1) % 7)
        mon = sun - dt.timedelta(days=6)
        spans = [(mon, sun), (mon - dt.timedelta(days=7), sun - dt.timedelta(days=7))]
    else:
        a = last.replace(day=1)
        n = (last - a).days + 1
        if n < 7:
            return None  # too short for a daily compare; the page uses the 120-day series instead
        spans = [(a, last), (a - dt.timedelta(days=n), a - dt.timedelta(days=1))]
    a, b = spans[0]
    spans += [(a - dt.timedelta(days=364 * k), b - dt.timedelta(days=364 * k)) for k in (1, 2)]
    return [r(x, y) for x, y in spans]


def looks_valid(series: dict, n_terms: int) -> bool:
    v = series.get("v") or []
    if len(v) < 20 or any(len(row) != n_terms for row in v):
        return False
    return any(any(x > 0 for x in row) for row in v)


# --------------------------------------------------------------------------- #
# Topic lookup for topics added with "term": null
# --------------------------------------------------------------------------- #
def resolve_topics(google: GoogleTrends, config: dict) -> None:
    ids = load_json(TOPIC_IDS_JSON, {})
    log_rows = load_json(RESOLUTION_JSON, [])
    todo = [t for t in config["topics"] if not t.get("term") and t["id"] not in ids and t.get("search")]
    for t in todo:
        try:
            cands = google.autocomplete(t["search"])
        except Exception as e:  # noqa: BLE001
            log(f"  topic lookup {t['id']}: {e}")
            continue
        titles = {x.lower() for x in t.get("titles", [t["search"]])}
        want_type = (t.get("type") or "").lower()
        hit = next((c for c in cands if c.get("title", "").lower() in titles and (not want_type or want_type in c.get("type", "").lower())), None)
        log_rows = [r for r in log_rows if r.get("id") != t["id"]]
        log_rows.append({"id": t["id"], "search": t["search"], "at": now_iso(),
                         "matched": ({"term": hit["mid"], "title": hit["title"], "type": hit["type"]} if hit else None),
                         "candidates": [[c.get("mid"), c.get("title"), c.get("type")] for c in cands[:8]]})
        if hit:
            ids[t["id"]] = {"term": hit["mid"], "title": hit["title"], "type": hit["type"], "at": now_iso()}
            log(f"  topic {t['id']} -> {hit['mid']} ({hit['title']}, {hit['type']})")
        else:
            log(f"  topic {t['id']}: no match for {t['search']!r}; set its term by hand in config.json")
        pause()
    TOPIC_IDS_JSON.write_text(json.dumps(ids, indent=1, ensure_ascii=False), encoding="utf-8")
    RESOLUTION_JSON.write_text(json.dumps(log_rows, indent=1, ensure_ascii=False), encoding="utf-8")


# --------------------------------------------------------------------------- #
# Page build
# --------------------------------------------------------------------------- #
PAGE_CONFIG_KEYS = ("title", "subtitle", "credit", "stakeholder", "portfolio_label", "live_data_url", "live_data_scripts",
                    "geo", "verticals", "topic_categories", "ftp_categories", "topics", "competitors", "competitor_anchor",
                    "brands", "our_brands", "anchor", "brand_intelligence", "fixture_popularity", "ambiguous_terms",
                    "groups", "yoy_daily")


def build_js(trends: dict, status: dict, config: dict) -> None:
    payload = dict(trends)
    payload["status"] = status
    payload["config"] = {k: config[k] for k in PAGE_CONFIG_KEYS if k in config}
    trends_js = "window.TRENDS = " + json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + ";\n"
    (DATA / "trends.js").write_text(trends_js, encoding="utf-8")

    fixtures = load_json(FIXTURES_JSON, {"events": []})
    m = load_json(MATCHES_JSON, {"matches": {}})
    ffc = config.get("football_feed", {})
    leagues = {**ffc.get("leagues", {}), **ffc.get("international", {})}
    uniq = {}
    for v in m.get("matches", {}).values():  # one row per fixture, preferring the one with a result
        k = (v[0], v[1][:10], v[2], v[3])
        if k not in uniq or (v[4] and not uniq[k][4]):
            uniq[k] = [v[0], v[1], v[2], v[3], v[4]]
    fixtures["matches"] = sorted(uniq.values(), key=lambda r: r[1])
    fixtures["leagues"] = {k: v["name"] for k, v in leagues.items()}
    fixtures["matches_updated"] = m.get("updated")
    fixtures["jackpots"] = load_json(JACKPOTS_JSON, {"wins": []}).get("wins", [])
    ads = load_json(FTP_ADS_JSON, {})
    fixtures["ftp_ads"] = {"clubs": ads.get("clubs", []), "matches": ads.get("matches", [])}
    fixtures_js = "window.FIXTURES = " + json.dumps(fixtures, separators=(",", ":"), ensure_ascii=False) + ";\n"
    (DATA / "fixtures.js").write_text(fixtures_js, encoding="utf-8")

    # Public "latest data" files for the Get latest data button (copied to the data repo by the workflow).
    latest = {"trends": payload, "fixtures": fixtures}
    (DATA / "latest.json").write_text(json.dumps(latest, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    (DATA / "latest.js").write_text(f"window.{LATEST_VAR} = " + json.dumps(latest, separators=(",", ":"), ensure_ascii=False) + ";\n", encoding="utf-8")

    # One self-contained file (data and chart library inlined) that can be emailed, opened offline or hosted.
    try:
        page = (ROOT / "index.html").read_text(encoding="utf-8")
        lib = ROOT / "vendor" / "chart.umd.js"
        if lib.exists():
            page = re.sub(r'<script src="https://cdnjs[^"]*chart[^"]*"></script>',
                          lambda _: "<script>" + lib.read_text(encoding="utf-8").replace("</script", "<\\/script") + "</script>", page, flags=re.I)
        page = page.replace("<head>", "<head>\n<script>window.SNAPSHOT=true;</script>", 1)
        for name, text in (("trends.js", trends_js), ("fixtures.js", fixtures_js)):
            tag = f'<script src="data/{name}"></script>'
            page = page.replace(tag, "<script>\n" + text.replace("</", "<\\/") + "\n</script>")
        (ROOT / "dashboard.html").write_text(page, encoding="utf-8")
        (ROOT / "site").mkdir(exist_ok=True)
        (ROOT / "site" / "index.html").write_text(page, encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        log(f"  single-file build skipped: {e}")
    log("rebuilt data/trends.js, data/fixtures.js, data/latest.*, dashboard.html and site/index.html")


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--only", default="")
    ap.add_argument("--build-only", action="store_true")
    args = ap.parse_args()

    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    if config.get("geo") != "GB":
        log("config.json geo must be GB (United Kingdom); this dashboard is UK-only")
        return 2
    DATA.mkdir(exist_ok=True)
    trends = load_json(TRENDS_JSON, {})
    for k in ("groups", "yoy", "compare"):
        trends.setdefault(k, {})
    status = load_json(STATUS_JSON, {})

    if args.build_only:
        build_js(trends, status, effective_config(config))
        return 0

    key = os.environ.get("SERPAPI_KEY", "").strip()
    mode = os.environ.get("TRENDS_PROVIDER", "auto" if key else "google").lower()
    google = GoogleTrends(config["hl"], config["geo"]) if mode in ("google", "auto") else None
    serp = SerpApi(key, config["hl"], config["geo"]) if key and mode in ("serpapi", "auto") else None
    if not google and not serp:
        log("TRENDS_PROVIDER=serpapi needs SERPAPI_KEY")
        return 2

    if google:
        try:
            resolve_topics(google, config)
        except Blocked as e:
            log(f"topic lookup blocked ({e}); carrying on")
    config = effective_config(config)
    iv = config.get("intervals", {})
    only = {x.strip() for x in args.only.split(",") if x.strip()}
    want = lambda k, ttl: (k in only) if only else (args.force or is_stale(status, k, ttl))  # noqa: E731

    # Jobs in priority order: topic daily series first (they drive the Overview), then the exact
    # compares, then weekly series, then the example queries.
    jobs: list[tuple] = []
    yd = config["yoy_daily"]
    ranges = yoy_ranges(yd["days"], yd["years_back"])
    topic_terms = list(dict.fromkeys(t["term"] for t in config["topics"] if t.get("term")))
    query_terms = [q for t in config["topics"] if t.get("term") for q in t["queries"] if q not in topic_terms]
    query_terms = list(dict.fromkeys(query_terms))
    for term in topic_terms:
        if want("yoy:" + term, iv.get("topic_daily_ttl_hours", 20)):
            jobs.append(("yoy", term, None))
    for per in ("week", "mtd"):
        for t in config["topics"]:
            if t.get("term") and t.get("compare", True) and want(f"cmp:{per}:{t['term']}", iv.get("compare_ttl_hours", 20)):
                jobs.append(("cmp", t["term"], per))
    for gid, g in config["groups"].items():
        if g["family"] in ("topic", "competitor", "competitor_shared", "brand") and want(gid, g["ttl_hours"]):
            jobs.append(("ts", gid, g))
    for term in query_terms:
        if want("yoy:" + term, iv.get("query_daily_ttl_hours", 68)):
            jobs.append(("yoy", term, None))
    for gid, g in config["groups"].items():
        if g["family"] == "query" and want(gid, g["ttl_hours"]):
            jobs.append(("ts", gid, g))

    ff = config.get("football_feed")
    if ff and not only:
        try:
            fetch_matches(ff)
            status["fixtures:espn"] = {"ok_at": now_iso(), "source": "espn scoreboard", "error": None, "tried_at": now_iso()}
        except Exception as e:  # noqa: BLE001
            status.setdefault("fixtures:espn", {})["error"] = f"{type(e).__name__}: {e}"
            log(f"fixtures feed failed: {e}")
    wc = config.get("weather", {})
    if wc.get("enabled") and (("weather" in only) if only else (args.force or is_stale(status, "weather", wc.get("ttl_hours", 20)))):
        try:
            trends["weather"] = fetch_weather(wc, yd["days"] + 364 * yd["years_back"] + 14)
            status["weather"] = {"ok_at": now_iso(), "source": "open-meteo", "error": None, "tried_at": now_iso()}
            log(f"weather: {len(trends['weather']['dates'])} days")
        except Exception as e:  # noqa: BLE001
            status.setdefault("weather", {})["error"] = f"{type(e).__name__}: {e}"
            log(f"weather failed: {e}")

    log(f"{len(jobs)} Google Trends job(s) to run; provider mode = {mode}")
    blocked_in_a_row, google_off, changed = 0, False, 0
    for kind, ident, spec in jobs:
        if kind == "ts":
            skey = ident
        elif kind == "yoy":
            skey = "yoy:" + ident
        else:
            skey = f"cmp:{spec}:{ident}"
        if kind == "cmp":
            cr = compare_ranges(spec, last_complete_day(trends, config))
            if cr is None:
                continue
        st = status.setdefault(skey, {})
        st["tried_at"] = now_iso()
        result, source, err = None, None, None
        providers = []
        if google and not google_off:
            providers.append(("google", google))
        if serp and kind == "ts":
            providers.append(("serpapi", serp))
        if not providers:
            st["error"] = st.get("error") or "skipped: Google stopped for this run (rate limit)"
            continue
        for name, prov in providers:
            try:
                log(f"{kind} {ident}{' ' + spec if kind == 'cmp' else ''} via {name}")
                if kind == "ts":
                    r = prov.timeseries(spec["terms"], spec["time"])
                    if not looks_valid(r, len(spec["terms"])):
                        raise ValueError("response failed sanity checks (empty / all-zero / wrong width)")
                elif kind == "yoy":
                    r = prov.multirange(ident, ranges)
                    if len(r["v"][0]) < 28 or not any(r["v"][0]):
                        raise ValueError("daily response failed sanity checks (empty or all zero)")
                else:
                    r = prov.multirange(ident, cr)
                    if any(len(x) != len(r["v"][0]) for x in r["v"]) or len(r["v"][0]) < 7:
                        raise ValueError("compare response failed sanity checks")
                result, source = r, name
                if name == "google":
                    blocked_in_a_row = 0
                break
            except Blocked as e:
                err = f"{name}: blocked ({e})"
                log("  " + err)
                if name == "google":
                    blocked_in_a_row += 1
                    if blocked_in_a_row >= BREAKER_LIMIT:
                        google_off = True
                        log("  circuit breaker: no more Google calls this run")
            except Exception as e:  # noqa: BLE001
                err = f"{name}: {type(e).__name__}: {e}"
                log("  " + err)
        if result is not None:
            if kind == "ts":
                trends["groups"][ident] = {"terms": spec["terms"], "time": spec["time"], **result}
            elif kind == "yoy":
                trends["yoy"][ident] = result
            else:
                trends["compare"].setdefault(spec, {})[ident] = result
            st.update({"ok_at": now_iso(), "source": source, "error": None})
            changed += 1
        else:
            st["error"] = err or "no provider available"
        if google and not google_off:
            pause()

    # Drop data for anything removed from config.json.
    for gid in list(trends["groups"]):
        if gid not in config["groups"]:
            trends["groups"].pop(gid)
    keep = set(topic_terms) | set(query_terms)
    for t in list(trends["yoy"]):
        if t not in keep:
            trends["yoy"].pop(t)
    for per in list(trends["compare"]):
        for t in list(trends["compare"][per]):
            if t not in topic_terms:
                trends["compare"][per].pop(t)
    trends.pop("related", None)
    trends["geo"] = config["geo"]
    trends["pulled"] = now_iso()
    TRENDS_JSON.write_text(json.dumps(trends, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    STATUS_JSON.write_text(json.dumps(status, indent=1, sort_keys=True), encoding="utf-8")
    build_js(trends, status, config)

    failed = [k for k, v in status.items() if v.get("error")]
    log(f"done: {changed} updated, {len(failed)} with errors {failed if failed else ''}")
    # Exit 0 even with some failures so the workflow still publishes the last good data.
    return 0


if __name__ == "__main__":
    sys.exit(main())
