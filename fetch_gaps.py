#!/usr/bin/env python3
"""Élő kutatás a Hacker News és a Reddit nyilvános keresőjében, kulcs és AI nélkül.

python3 fetch_gaps.py "invoice automation"
python3 fetch_gaps.py "ecommerce returns" --mode hianyossag --days 30 --limit 40
python3 fetch_gaps.py "bookkeeping" --subreddit smallbusiness

Importálva: fetch_gaps.research("invoice automation", mode="res")
"""

import argparse
import html
import json
import math
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.client import HTTPException

from gaps_db import backup, connect, store_failure, store_full_texts, store_run, utc_iso
from parse_gaps import link_key, strip_usernames

USER_AGENT = "python:forum-research-script:v1.0"
HN_URL = "https://hn.algolia.com/api/v1/search"
REDDIT_URL = "https://www.reddit.com"
MODES = {"res": "Piaci rés keresése", "hianyossag": "Saját iparág / cég hiányosságai"}
# A téma mellé tett kifejezések; az üres a témára önmagában keres.
MODE_TERMS = {
    "res": ["", "looking for", "is there a tool", "manually"],
    "hianyossag": ["", "problem", "frustrating", "alternative"],
}
MAX_TEXT = 10_000
REDDIT_PAUSE = 1.0  # másodperc két kérés között
JOB_THREADS = re.compile(r"who is hiring|who wants to be hired|seeking freelancer", re.I)

# Fájdalomjelek: címke -> minta. Csak előszűrés, a szöveg értelmét nem vizsgálja.
SIGNALS = {
    "frusztráció": r"frustrat|annoy(ing|ed)|\bhate\b|nightmare|painful|pain point|fed up|idegesít|bosszant",
    "időveszteség": r"time[- ]consuming|wast(e|ing) (of )?time|tedious|hours (a|per|every|each) |takes forever|időigényes",
    "kézi munka": r"\bmanual(ly)?\b|by hand|spreadsheet|copy[- ]?past|kézzel|kézi ",
    "megoldást keres": r"looking for|is there (a|an|any)\b|wish there|recommendations?\b|how do you|keresek|megoldást keres",
    "fizetne érte": r"(would|willing to|happy to|gladly) pay|fizetnék",
    "drága": r"expensive|overpriced|price (hike|increase)|\bdrág",
    "hibás vagy hiányos": r"(doesn|didn|don)['’]t work|\bbroken\b|\bbuggy\b|unreliable|terrible|awful|missing feature|nem működik",
    "váltana": r"alternatives? to|switch(ed|ing)? (from|away)|migrat(ed|ing) (from|away)|cancell?ed",
}
SIGNAL_PATTERNS = {label: re.compile(pattern, re.I) for label, pattern in SIGNALS.items()}


class SourceError(Exception):
    """Egy forrás nem adott használható választ."""


@dataclass
class Result:
    """Egy kutatás eredménye; run_id nélkül nem készült új futás."""

    run_id: int | None = None
    found: int = 0
    new: int = 0
    errors: list[str] = field(default_factory=list)


def prefilter(text, score, comments):
    """AI nélküli ígéretesség 0–100 között, és a szövegben talált fájdalomjelek.

    Jelenként 15 pont, legfeljebb 60, az aktivitásra legfeljebb 40. A saját terméket
    bemutató poszt 20 pont levonást kap.
    """
    signals = [label for label, pattern in SIGNAL_PATTERNS.items() if pattern.search(text)]
    activity = max(score or 0, 0) + 2 * max(comments or 0, 0)
    points = min(60, 15 * len(signals)) + min(40, 13 * math.log10(1 + activity))
    if re.match(r"\s*(show|launch) hn\b", text, re.I):
        points -= 20
    return max(0, round(points)), signals


def fetch_json(name, url, params):
    """JSON lekérése; minden hálózati hiba érthető SourceError lesz."""
    request = urllib.request.Request(
        f"{url}?{urllib.parse.urlencode(params)}",
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        reasons = {403: "elutasította a kérést (403)", 429: "túl sok kérés, próbáld később (429)"}
        raise SourceError(f"{name}: {reasons.get(error.code, f'hibát adott vissza ({error.code})')}") from None
    except (OSError, HTTPException) as error:
        raise SourceError(f"{name}: nem érhető el ({getattr(error, 'reason', error)})") from None
    except ValueError:
        raise SourceError(f"{name}: a válasz nem értelmezhető") from None


def plain_text(value):
    """A Hacker News HTML-szövege sima szövegként."""
    value = re.sub(r"<p>", "\n\n", value or "", flags=re.I)
    return html.unescape(re.sub(r"<[^>]+>", "", value)).strip()


def make_row(title, text, platform, source, created, link, score, comments):
    """Egy találat a gaps_db.store_run() formátumában, a teljes szöveggel együtt."""
    title = " ".join(strip_usernames(title).split())
    text = strip_usernames(text).strip()[:MAX_TEXT]
    return {
        "problema": title,
        "leiras": " ".join(text.split())[:500],
        "tipus": "nyers találat",
        "platform": platform,
        "forras": source,
        "datum": datetime.fromtimestamp(created, timezone.utc).strftime("%Y-%m-%d"),
        "link": link,
        "score": score,
        "comments": comments,
        # Hozzászólásnál a cím maga a szöveg eleje, ezt nem ismételjük meg.
        "full_text": text if " ".join(text.split()).startswith(title.rstrip("…")) else f"{title}\n{text}" if text else "",
    }


def search_hacker_news(query, since, subreddit=None):
    data = fetch_json("Hacker News", HN_URL, {
        "query": query, "tags": "(story,comment)", "hitsPerPage": 50,
        "numericFilters": f"created_at_i>{since}", "typoTolerance": "false",
    })
    for hit in data["hits"]:
        story, item_url = hit.get("title"), f"https://news.ycombinator.com/item?id={hit['objectID']}"
        if JOB_THREADS.search(story or hit.get("story_title") or ""):
            continue
        if story:
            url = hit.get("url") or ""
            link = url if url.startswith(("https://", "http://")) else item_url
            yield make_row(story, plain_text(hit.get("story_text")), "Hacker News", "Hacker News",
                           hit["created_at_i"], link, hit.get("points"), hit.get("num_comments"))
        elif text := plain_text(hit.get("comment_text")):
            title = " ".join(text.split())
            title = title if len(title) <= 120 else title[:119].rsplit(" ", 1)[0] + "…"
            thread = " ".join((hit.get("story_title") or "ismeretlen szál").split())
            yield make_row(title, text, "Hacker News", f"hozzászólás itt: {thread}",
                           hit["created_at_i"], item_url, None, len(hit.get("children") or []))


def search_reddit(query, since, subreddit=None):
    days = (time.time() - since) / 86400
    period = next((name for name, length in [("day", 1), ("week", 7), ("month", 31)] if days <= length), "year")
    path = f"/r/{subreddit}/search.json" if subreddit else "/search.json"
    params = {"q": query, "sort": "relevance", "t": period, "limit": 50, "type": "link", "raw_json": 1}
    if subreddit:
        params["restrict_sr"] = 1
    data = fetch_json("Reddit", REDDIT_URL + path, params)
    for child in data["data"]["children"]:
        post = child["data"]
        if post["created_utc"] < since:
            continue
        text = post.get("selftext") or ""
        yield make_row(post["title"], "" if text in ("[removed]", "[deleted]") else text, "Reddit",
                       f"r/{post['subreddit']}", post["created_utc"],
                       f"https://www.reddit.com{post['permalink']}", post.get("score"), post.get("num_comments"))


def collect(search, name, query, terms, since, limit, subreddit, pause=0.0):
    """Egy forrás legígéretesebb találatai link_key szerint, és a hiba, ha volt.

    Hibánál az addig megérkezett találatok megmaradnak, a forrást nem kérdezzük tovább.
    """
    rows, error = {}, None
    # A témának a szövegben is szerepelnie kell, nem csak a poszt linkjében.
    words = [word.rstrip("s") for word in query.casefold().split() if len(word) > 2]
    for number, term in enumerate(terms):
        if number:
            time.sleep(pause)
        try:
            for row in search(f"{query} {term}".strip(), since, subreddit):
                text = f"{row['problema']} {row['full_text']} {row['forras']}".casefold()
                if all(word in text for word in words):
                    rows.setdefault(link_key(row["link"]), row)
        except SourceError as source_error:
            error = str(source_error)
            break
        except (KeyError, TypeError, AttributeError):
            error = f"{name}: megváltozott válaszformátum"
            break

    def points(item):
        row = item[1]
        return prefilter(f"{row['problema']} {row['full_text']}", row["score"], row["comments"])[0]

    return dict(sorted(rows.items(), key=points, reverse=True)[:limit]), error


def research(query, mode="res", limit=25, subreddit=None, days=90):
    """Keresés mindkét forrásban, és mentés új futásként. `limit`: találat forrásonként."""
    query = " ".join(query.split())
    subreddit = (subreddit or "").strip().removeprefix("/").removeprefix("r/") or None
    if not 2 <= len(query) <= 100:
        raise ValueError("a téma 2–100 karakter hosszú legyen")
    if mode not in MODES:
        raise ValueError(f"ismeretlen mód: {mode}")
    if not 1 <= limit <= 100 or not 1 <= days <= 365:
        raise ValueError("a limit 1–100, az időtáv 1–365 nap lehet")
    if subreddit and not re.fullmatch(r"\w{2,21}", subreddit, re.ASCII):
        raise ValueError("hibás subreddit-név")

    started_at, since = utc_iso(), int(time.time()) - days * 86400
    rows, result = {}, Result()
    for search, name, pause in [(search_hacker_news, "Hacker News", 0.0), (search_reddit, "Reddit", REDDIT_PAUSE)]:
        found, error = collect(search, name, query, MODE_TERMS[mode], since, limit, subreddit, pause)
        for key, row in found.items():
            rows.setdefault(key, row)
        if error:
            result.errors.append(error)

    topic = f"{query} – {MODES[mode]}" + (f", r/{subreddit}" if subreddit else "")
    errors = "; ".join(result.errors) or None
    backup()
    with closing(connect()) as conn:
        if not rows:
            store_failure(conn, topic, None, started_at, errors or "nincs találat")
            return result
        result.found = len(rows)
        result.run_id, result.new = store_run(conn, topic, None, started_at, rows, errors)
        store_full_texts(conn, {key: row["full_text"] for key, row in rows.items() if row["full_text"]})
    return result


def main():
    parser = argparse.ArgumentParser(description="Élő kutatás kulcs és AI nélkül (Hacker News, Reddit).")
    parser.add_argument("query", help="téma vagy iparág, angolul érdemes")
    parser.add_argument("--mode", choices=MODES, default="res",
                        help="res: új piaci rés; hianyossag: saját iparág vagy cég hiányosságai")
    parser.add_argument("--limit", type=int, default=25, help="találat forrásonként (alap: 25)")
    parser.add_argument("--subreddit", help="a Reddit-keresés szűkítése, pl. smallbusiness")
    parser.add_argument("--days", type=int, default=90, help="időtáv napokban (alap: 90)")
    args = parser.parse_args()
    try:
        result = research(args.query, args.mode, args.limit, args.subreddit, args.days)
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f"Hiba: {error}", file=sys.stderr)
        return 1
    for error in result.errors:
        print(f"Forráshiba: {error}", file=sys.stderr)
    if result.run_id is None:
        print("Nincs találat, nem készült új futás.")
        return 1 if result.errors else 0
    print(f"{result.found} találat, ebből {result.new} új. Futás: #{result.run_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
