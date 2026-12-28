#!/usr/bin/env python3
"""Heti vezetői összefoglaló a gaps.db-ből, AI-hívás nélkül.

python3 weekly_report.py              # reports/latest_report.md és konzol
python3 weekly_report.py --telegram   # a fentiek, és küldés Telegramra

A küldéshez a TELEGRAM_BOT_TOKEN és a TELEGRAM_CHAT_ID környezeti változó kell.
"""

import argparse
import html
import json
import os
import re
import sqlite3
import sys
import urllib.error
import urllib.request
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from gaps_db import DB_FILE, GAPS_QUERY, connect, database_url

REPORT_FILE = Path(__file__).resolve().parent / "reports" / "latest_report.md"
DAYS = 7
TOP_COUNT = 3
WATCHED_LIMIT = 10
TELEGRAM_API = "https://api.telegram.org"
TELEGRAM_LIMIT = 4000  # a Telegram korlátja 4096 karakter üzenetenként


class Markdown:
    """A fájl formátuma."""

    @staticmethod
    def text(value):
        return re.sub(r"([\\`*_\[\]<>#|])", r"\\\1", value)

    @staticmethod
    def title(value):
        return f"# {Markdown.text(value)}"

    @staticmethod
    def heading(value):
        return f"## {Markdown.text(value)}"

    @staticmethod
    def bold(value):
        return f"**{Markdown.text(value)}**"

    @staticmethod
    def link(label, url):
        return f"[{Markdown.text(label)}](<{url}>)"


class TelegramHtml:
    """A Telegram üzenetformátuma; minden sor önmagában lezárt HTML."""

    @staticmethod
    def text(value):
        return html.escape(value)

    @staticmethod
    def bold(value):
        return f"<b>{html.escape(value)}</b>"

    title = heading = bold

    @staticmethod
    def link(label, url):
        return f'<a href="{html.escape(url)}">{html.escape(label)}</a>'


def shorten(value, limit=200):
    """Egysoros, rövidített szöveg."""
    value = " ".join(value.split())
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


def collect(conn, now):
    """A jelentés adatai: az elmúlt 7 nap új találatai, vagy ha nincs, a legutóbbi futásé."""
    since = (now - timedelta(days=DAYS)).isoformat(timespec="seconds")
    cursor = conn.execute(GAPS_QUERY)
    names = [column[0] for column in cursor.description]
    gaps = [dict(zip(names, row)) for row in cursor]
    latest = conn.execute(
        "SELECT id, topic, started_at FROM runs WHERE status = 'ok' ORDER BY started_at DESC, id DESC LIMIT 1"
    ).fetchone()
    new = [gap for gap in gaps if (gap["first_seen"] or "") >= since]
    found = new
    if not new and latest:
        ids = {gap_id for (gap_id,) in conn.execute("SELECT gap_id FROM sightings WHERE run_id = ?", latest[:1])}
        found = [gap for gap in gaps if gap["id"] in ids]
    runs = dict(conn.execute("SELECT status, COUNT(*) FROM runs WHERE started_at >= ? GROUP BY status", (since,)))
    return {
        "now": now,
        "new": new,
        "found": found,
        "latest": latest,
        "runs": runs,
        # Az adatbázis sorrendje: fájdalom-pontszám, összefoglalt probléma, kézi elemzés, hozzászólások.
        "top": [
            gap for gap in found if gap["statusz"] != "elvetve" and gap["lehetoseg"] != "nem piaci rés"
        ][:TOP_COUNT],
        "watched": [gap for gap in gaps if gap["statusz"] == "vizsgálom"],
    }


def local_date(moment):
    return moment.astimezone().strftime("%Y-%m-%d")


def source_link(style, gap):
    label = gap["platform"] if gap["forras"] in ("", gap["platform"]) else f"{gap['platform']}, {gap['forras']}"
    return style.link(label, gap["link"])


def build_report(data, style):
    """A jelentés szövege a megadott formátumban."""
    now, new, found = data["now"], data["new"], data["found"]
    lines = [style.title(f"Heti piaci összefoglaló, {local_date(now)}"), ""]

    period = f"{local_date(now - timedelta(days=DAYS))} – {local_date(now)}"
    lines.append(f"{style.bold(f'{len(new)} új találat')} az elmúlt {DAYS} napban ({period}), "
                 f"{data['runs'].get('ok', 0)} sikeres kutatásból.")
    if new:
        summarized = sum(gap["tipus"] == "összefoglalt probléma" for gap in new)
        platforms = Counter(gap["platform"] for gap in new).most_common(3)
        lines.append(f"Ebből {summarized} összefoglalt probléma, {len(new) - summarized} nyers találat. "
                     "Fő források: " + style.text(", ".join(f"{name} ({count})" for name, count in platforms)) + ".")
    elif data["latest"]:
        _, topic, started_at = data["latest"]
        lines.append(f"Ezért a lista a legutóbbi futásból készült: {style.text(shorten(topic))} "
                     f"({local_date(datetime.fromisoformat(started_at))}, {len(found)} találat).")
    if failed := data["runs"].get("failed", 0):
        lines.append(style.bold(f"Figyelem: {failed} sikertelen kutatás volt a héten."))

    lines += ["", style.heading(f"Top {TOP_COUNT} probléma"), ""]
    if not data["top"]:
        lines.append("Nincs kiemelhető találat.")
    for number, gap in enumerate(data["top"], 1):
        score = f", fájdalom: {gap['fajdalom']}/5" if gap["fajdalom"] else ""
        lines.append(f"{number}. {style.bold(shorten(gap['problema']))} ({source_link(style, gap)}{score})")
        if gap["idezet"]:
            lines.append(f"   - Idézet: „{style.text(shorten(gap['idezet']))}”")
        if gap["otlet"]:
            lines.append(f"   - Ötlet: {style.text(shorten(gap['otlet']))}")
    if data["top"] and not any(gap["fajdalom"] for gap in data["top"]):
        lines += ["", "Ezekhez nincs AI-pontszám. A sorrend alapja: összefoglalt probléma, "
                  "kézi elemzés, majd a hozzászólások száma."]

    watched = data["watched"]
    lines += ["", style.heading(f"Vizsgálom státuszban ({len(watched)})"), ""]
    if not watched:
        lines.append("Jelenleg egy találat sincs vizsgálat alatt.")
    lines += [f"- {style.text(shorten(gap['problema']))} ({source_link(style, gap)})"
              for gap in watched[:WATCHED_LIMIT]]
    if len(watched) > WATCHED_LIMIT:
        lines.append(f"- … és még {len(watched) - WATCHED_LIMIT}")
    return "\n".join(lines) + "\n"


def split_message(text, limit=TELEGRAM_LIMIT):
    """Sorhatáron darabol, így HTML-címke nem szakad ketté."""
    parts, current = [], ""
    for line in text.splitlines(keepends=True):
        if current and len(current) + len(line) > limit:
            parts.append(current)
            current = ""
        current += line
    return [*parts, current] if current.strip() else parts


def telegram_settings():
    """Token és chat-azonosító, vagy None, ha a küldés nincs beállítva."""
    names = ["TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"]
    values = [os.environ.get(name, "").strip() for name in names]
    if missing := [name for name, value in zip(names, values) if not value]:
        print(f"Telegram-küldés kihagyva, nincs beállítva: {', '.join(missing)}")
        return None
    # A token az URL része: hibás értéknél a könyvtár hibaüzenete kiírná.
    if not re.fullmatch(r"\d+:[\w-]+", values[0], re.ASCII):
        raise ValueError("a TELEGRAM_BOT_TOKEN formátuma hibás")
    return values


def send_telegram(settings, text):
    token, chat_id = settings
    for part in split_message(text):
        body = {"chat_id": chat_id, "text": part, "parse_mode": "HTML",
                "link_preview_options": {"is_disabled": True}}
        request = urllib.request.Request(
            f"{TELEGRAM_API}/bot{token}/sendMessage",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                response.read()
        except urllib.error.HTTPError as error:
            try:
                reason = json.loads(error.read())["description"]
            except (ValueError, KeyError, TypeError):
                reason = error.reason
            raise OSError(f"a Telegram elutasította az üzenetet ({error.code}): {reason}") from None
        except OSError as error:
            raise OSError(f"a Telegram nem érhető el: {getattr(error, 'reason', error)}") from None


def main():
    parser = argparse.ArgumentParser(description="Heti összefoglaló a gaps.db-ből.")
    parser.add_argument("--telegram", action="store_true", help="küldés Telegramra, ha be van állítva")
    args = parser.parse_args()
    settings, exit_code = None, 0
    if args.telegram:
        try:
            settings = telegram_settings()
        except ValueError as error:  # a jelentés ettől még elkészül
            print(f"Hiba: {error}", file=sys.stderr)
            exit_code = 1
    try:
        # Ellenőrzés nélkül a connect() üres helyi adatbázist hozna létre. Postgreshez nem kell fájl.
        if not database_url() and not DB_FILE.exists():
            raise FileNotFoundError("nincs gaps.db, futtasd előbb: python3 parse_gaps.py")
        with closing(connect()) as conn:
            data = collect(conn, datetime.now(timezone.utc))
        report = build_report(data, Markdown)
        REPORT_FILE.parent.mkdir(exist_ok=True)
        REPORT_FILE.write_text(report, encoding="utf-8")
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f"Hiba: {error}", file=sys.stderr)
        if settings:  # a leállás ne maradjon észrevétlen
            try:
                send_telegram(settings, f"A heti összefoglaló nem készült el: {html.escape(str(error))}")
            except OSError as send_error:
                print(f"Hiba: {send_error}", file=sys.stderr)
        return 1

    print(report)
    print(f"Mentve: {REPORT_FILE}")
    if settings:
        try:
            send_telegram(settings, build_report(data, TelegramHtml))
        except OSError as error:
            print(f"Hiba: {error}", file=sys.stderr)
            return 1
        print("Elküldve Telegramra.")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
