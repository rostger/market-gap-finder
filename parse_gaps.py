#!/usr/bin/env python3
"""last30days kutatási fájlok betöltése a gaps.db adatbázisba, duplikált posztok nélkül.

Paraméter nélkül minden még be nem töltött fájlt betölt, a legfrissebbet mindig újra,
és abból a market_gaps.csv-t is frissíti.
Megadott fájlok betöltése (csak adatbázisba): python3 parse_gaps.py fájl.md [fájl2.md ...]
A Markdown csak kivonatot tartalmaz, a hosszabb szöveg a skill JSON-riportjából jön.
"""

import csv
import json
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from urllib.parse import urlparse

from gaps_db import DB_FILE, backup, connect, safe_error, store_failure, store_full_texts, store_run, utc_iso

INPUT_DIR = Path.home() / "Documents" / "Last30Days"
# A skill minden kutatáskor felülírja, ezért a következő kutatás előtt kell betölteni.
REPORT_FILE = Path.home() / ".config" / "last30days" / "last-report.json"
OUTPUT_FILE = Path(__file__).resolve().parent / "market_gaps.csv"
FIELDS = ["problema", "leiras", "tipus", "platform", "forras", "datum", "link"]

TOPIC = re.compile(r"^# last30days[^:]*: (.+)$", re.MULTILINE)
SECTION = re.compile(r"^## (.+)$")
PLATFORM = re.compile(r"^### (.+?) \((\d+) items?\)$")
ITEM = re.compile(r"^\*\*\S+\*\* \(score:.*?(\d{4}-\d{2}-\d{2})?\)(?: \[(.*)\])?$")
SCORE = re.compile(r"([\d,]+) (?:score|points?)\b")
COMMENTS = re.compile(r"([\d,]+) (?:num_)?comments?\b")
LINK = re.compile(r"^\s+\[(https?://[^\]]+)\]\(")
SOURCE = re.compile(r"^\s+\*([^*]+)\*$")
NOTE = re.compile(r"^- (?:\*\*)?(.+?)(?:\*\*)? \((https?://[^)\s]+)\) [—–-] (.+)$")


def find_latest(folder):
    """A legutóbb módosított .md fájl."""
    if not folder.is_dir():
        raise FileNotFoundError(f"Nincs ilyen mappa: {folder}")
    files = [p for p in folder.glob("*.md") if p.is_file()]
    if not files:
        raise FileNotFoundError(f"Nincs .md fájl a mappában: {folder}")
    return max(files, key=lambda p: p.stat().st_mtime)


def find_unloaded(conn, folder, latest):
    """A legfrissebbnél régebbi, még egyszer sem próbált fájlok, időrendben."""
    known = {name for (name,) in conn.execute("SELECT source_file FROM runs")}
    files = [p for p in folder.glob("*.md") if p.is_file() and p != latest and p.name not in known]
    return sorted(files, key=lambda p: p.stat().st_mtime)


def link_key(url):
    """Ismétlődések szűréséhez: Reddit-szálnál az azonosító, másnál a teljes URL."""
    match = re.search(r"reddit\.com/r/[^/]+/comments/(\w+)", url)
    return match.group(1) if match else url.rstrip("/")


def platform_from_url(url):
    host = (urlparse(url).hostname or "").removeprefix("www.")
    return "Reddit" if host.endswith("reddit.com") else host


def engagement(pattern, text):
    """Szám a „11 score, 20 num_comments” jellegű részből; ha nincs benne, None."""
    match = pattern.search(text or "")
    return int(match.group(1).replace(",", "")) if match else None


def parse_item(block, platform, date, stats):
    """Egy találat: cím, link, közösség, majd a leírás a hozzászólásokig."""
    title, link, source, description = "", "", "", []
    for line in block:
        text = line.strip()
        if text.startswith(("Top comment ", "Insights:")):
            break
        if not text:
            continue
        if not title:
            title = text
        elif not link and (match := LINK.match(line)):
            link = match.group(1)
        elif not source and (match := SOURCE.match(line)):
            source = match.group(1)
        else:
            description.append(text)
    if not title or not link:
        return None
    if platform == "Reddit" and source:
        source = f"r/{source}"
    details = " ".join(description)
    return {
        "problema": title,
        "leiras": "" if details == title else details,
        "tipus": "nyers találat",
        "platform": platform,
        "forras": source,
        "datum": date or "",
        "link": link,
        "score": engagement(SCORE, stats),
        "comments": engagement(COMMENTS, stats),
    }


def parse(text):
    """Visszaadja a sorokat és a figyelmeztetéseket."""
    rows, warnings = {}, []
    lines = text.splitlines()
    section, platform = "", ""
    expected = found = 0

    for i, line in enumerate(lines):
        if match := SECTION.match(line):
            section, platform = match.group(1), ""
        elif section == "All Items by Source":
            if match := PLATFORM.match(line):
                platform = match.group(1)
                expected += int(match.group(2))
            elif platform and (match := ITEM.match(line)):
                block = []
                for following in lines[i + 1:]:
                    if following.startswith(("## ", "### ")) or ITEM.match(following):
                        break
                    block.append(following)
                row = parse_item(block, platform, match.group(1), match.group(2))
                if row:
                    found += 1
                    rows.setdefault(link_key(row["link"]), row)
                else:
                    warnings.append(f"Hiányos találat kihagyva ({i + 1}. sor).")
        elif "Supplemental" in section or "Follow-up" in section:
            if match := NOTE.match(line):
                source, link, problem = match.groups()
                # Ha a szál már szerepel, a kézzel összefoglalt probléma felülírja a címét.
                row = rows.setdefault(link_key(link), {
                    "leiras": "", "platform": platform_from_url(link),
                    "forras": source, "datum": "", "link": link,
                })
                row.update(problema=problem, tipus="összefoglalt probléma")

    if found != expected:
        warnings.append(f"A fájl {expected} találatot jelez, ebből {found} volt feldolgozható.")
    return list(rows.values()), warnings


def strip_usernames(text):
    """Felhasználónevet nem tárolunk."""
    return re.sub(r"\bu/[\w-]+", "u/…", text or "")


def read_full_texts(path):
    """Posztszövegek a skill JSON-riportjából, link_key szerint."""
    data = json.loads(path.read_text(encoding="utf-8"))
    texts = {}
    try:
        reports = [entry["report"] for entry in data["reports"]] if "reports" in data else [data]
        for report in reports:
            for items in report["items_by_source"].values():
                for item in items:
                    text = strip_usernames(item.get("body")).strip()
                    key = link_key(item["url"])
                    only_title = text == (item.get("title") or "").strip()
                    if not only_title and len(text) > len(texts.get(key, "")):
                        texts[key] = text
    except (AttributeError, KeyError, TypeError) as error:
        raise ValueError(f"{path.name}: ismeretlen riportszerkezet ({error!r})") from error
    return texts


def load_full_texts(conn, path):
    """A szöveg csak kiegészítés: hibás riport miatt a betöltés nem áll le."""
    try:
        updated = store_full_texts(conn, read_full_texts(path))
    except (OSError, ValueError) as error:
        print(f"Figyelem: a posztok szövege nem tölthető be: {error}", file=sys.stderr)
        return
    print(f"{path.name}: {updated} posztnál új vagy hosszabb szöveg mentve.")


def clean(value):
    """CSV-cella: egysoros szöveg; a képletnek látszó cellát az Excel ne futtassa le."""
    value = " ".join(value.split())
    return "'" + value if value.startswith(("=", "+", "-", "@")) else value


def save(rows, path):
    # utf-8-sig: az Excel így helyesen jeleníti meg az ékezeteket.
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows({field: clean(row[field]) for field in FIELDS} for row in rows)


def load(conn, source):
    """Egy kutatási fájl betöltése; a hibás futás is bekerül a runs táblába."""
    started_at = utc_iso(source.stat().st_mtime)
    topic = source.stem
    try:
        text = source.read_text(encoding="utf-8")
        if match := TOPIC.search(text):
            topic = match.group(1).strip()
        rows, warnings = parse(text)
        for warning in warnings:
            print(f"Figyelem: {source.name}: {warning}", file=sys.stderr)
        if not rows:
            raise ValueError("nincs feldolgozható találat")
    except (OSError, ValueError) as error:  # a UnicodeDecodeError is ValueError
        store_failure(conn, topic, source.name, started_at, str(error))
        raise ValueError(f"{source.name}: {error}") from error

    _, new = store_run(conn, topic, source.name, started_at, {link_key(row["link"]): row for row in rows})
    print(f"{source.name}: {len(rows)} találat, ebből {new} új poszt.")
    return rows


def main(args):
    try:
        paths = [Path(arg) for arg in args] or [find_latest(INPUT_DIR), REPORT_FILE]
        sources = [path for path in paths if path.suffix != ".json"]
        reports = [path for path in paths if path.suffix == ".json"]
        backup()
        with closing(connect()) as conn:
            if not args:
                for older in find_unloaded(conn, INPUT_DIR, sources[0]):
                    try:
                        load(conn, older)
                    except ValueError as error:  # régi, hibás fájl ne akassza meg a frisset
                        print(f"Figyelem: kihagyva: {error}", file=sys.stderr)
            for source in sources:
                rows = load(conn, source)
            for report in reports:
                load_full_texts(conn, report)
        print(f"Adatbázis: {DB_FILE}")
        if not args:
            save(rows, OUTPUT_FILE)
            print(f"A legfrissebb futás CSV-ben: {OUTPUT_FILE}")
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f"Hiba: {safe_error(error)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
