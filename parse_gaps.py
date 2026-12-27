#!/usr/bin/env python3
"""A legfrissebb last30days nyers kutatási fájlból market_gaps.csv-t készít."""

import csv
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

INPUT_DIR = Path.home() / "Documents" / "Last30Days"
OUTPUT_FILE = Path(__file__).resolve().parent / "market_gaps.csv"
FIELDS = ["problema", "leiras", "tipus", "platform", "forras", "datum", "link"]

SECTION = re.compile(r"^## (.+)$")
PLATFORM = re.compile(r"^### (.+?) \((\d+) items?\)$")
ITEM = re.compile(r"^\*\*\S+\*\* \(score:.*?(\d{4}-\d{2}-\d{2})?\)(?: \[.*\])?$")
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


def link_key(url):
    """Ismétlődések szűréséhez: Reddit-szálnál az azonosító, másnál a teljes URL."""
    match = re.search(r"reddit\.com/r/[^/]+/comments/(\w+)", url)
    return match.group(1) if match else url.rstrip("/")


def platform_from_url(url):
    host = (urlparse(url).hostname or "").removeprefix("www.")
    return "Reddit" if host.endswith("reddit.com") else host


def parse_item(block, platform, date):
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
                row = parse_item(block, platform, match.group(1))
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


def clean(value):
    """Egysoros szöveg; a képletnek látszó cellát az Excel ne futtassa le."""
    value = " ".join(value.split())
    return "'" + value if value.startswith(("=", "+", "-", "@")) else value


def save(rows, path):
    # utf-8-sig: az Excel így helyesen jeleníti meg az ékezeteket.
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows({field: clean(row[field]) for field in FIELDS} for row in rows)


def main():
    try:
        source = find_latest(INPUT_DIR)
        rows, warnings = parse(source.read_text(encoding="utf-8"))
        for warning in warnings:
            print(f"Figyelem: {warning}", file=sys.stderr)
        if not rows:
            print(f"Hiba: nincs feldolgozható találat: {source}", file=sys.stderr)
            return 1
        save(rows, OUTPUT_FILE)
    except UnicodeDecodeError as error:
        print(f"Hiba: a bemeneti fájl nem UTF-8 kódolású: {error}", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"Hiba: {error}", file=sys.stderr)
        return 1

    print(f"Forrás: {source.name}")
    print(f"{len(rows)} sor mentve ide: {OUTPUT_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
