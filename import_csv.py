#!/usr/bin/env python3
"""A meglévő CSV-k átvétele a gaps.db-be. Ismételten futtatható, nem duplikál."""

import csv
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from gaps_db import backup, connect, store_run, utc_iso
from parse_gaps import FIELDS, OUTPUT_FILE, link_key

ANALYSIS_FILE = Path(__file__).resolve().parent / "uzleti_elemzes.csv"
ANALYSIS_FIELDS = ["celcsoport", "kezdotoke", "otlet", "tanulsag", "alap"]


def read_csv(path, fields):
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        missing = set(fields) - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"{path.name}: hiányzó oszlopok: {', '.join(sorted(missing))}")
        return [{field: unescape(row[field] or "") for field in fields} for row in reader]


def unescape(value):
    """A CSV-be írt, Excel-képlet elleni aposztróf eltávolítása."""
    return value[1:] if value.startswith(("'=", "'+", "'-", "'@")) else value


def import_gaps(conn):
    """Csak a még ismeretlen posztokat veszi át, hogy egy kutatás ne számítson kétszer."""
    known = {key for (key,) in conn.execute("SELECT link_key FROM gaps")}
    rows = {link_key(row["link"]): row for row in read_csv(OUTPUT_FILE, FIELDS)}
    new = {key: row for key, row in rows.items() if key not in known}
    if not new:
        return 0
    started_at = utc_iso(OUTPUT_FILE.stat().st_mtime)
    return store_run(conn, "CSV-import", OUTPUT_FILE.name, started_at, new)[1]


def import_analyses(conn):
    """Kézi elemzések; változatlan elemzésből nem készül új sor."""
    added = 0
    with conn:
        for row in read_csv(ANALYSIS_FILE, ["link", *ANALYSIS_FIELDS]):
            gap = conn.execute(
                "SELECT id FROM gaps WHERE link_key = ?", (link_key(row["link"]),)
            ).fetchone()
            if gap is None:
                print(f"Figyelem: nincs ilyen poszt, elemzés kihagyva: {row['link']}", file=sys.stderr)
                continue
            values = tuple(row[field] for field in ANALYSIS_FIELDS)
            latest = conn.execute(
                f"""SELECT {', '.join(ANALYSIS_FIELDS)} FROM analyses
                    WHERE gap_id = ? AND keszitette = 'kézi' ORDER BY id DESC LIMIT 1""",
                gap,
            ).fetchone()
            if latest == values:
                continue
            conn.execute(
                f"""INSERT INTO analyses (gap_id, {', '.join(ANALYSIS_FIELDS)}, keszitette, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, 'kézi', ?)""",
                (*gap, *values, utc_iso()),
            )
            added += 1
    return added


def main():
    try:
        backup()
        with closing(connect()) as conn:
            gaps, analyses = import_gaps(conn), import_analyses(conn)
    except (OSError, ValueError, csv.Error, sqlite3.Error) as error:
        print(f"Hiba: {error}", file=sys.stderr)
        return 1
    print(f"Átvéve: {gaps} új poszt, {analyses} új elemzés.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
