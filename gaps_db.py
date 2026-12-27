"""A gaps.db SQLite adatbázis: séma, megnyitás, napi mentés és deduplikált betöltés."""

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

DB_FILE = Path(__file__).resolve().parent / "gaps.db"
STATUSES = ["új", "vizsgálom", "elvetve"]  # a gaps.statusz megengedett értékei

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY,
    topic       TEXT NOT NULL,
    source_file TEXT UNIQUE,              -- egy fájlhoz egy futás tartozik
    started_at  TEXT NOT NULL,            -- ISO 8601, UTC
    status      TEXT NOT NULL CHECK (status IN ('running', 'ok', 'failed')),
    error       TEXT
);

CREATE TABLE IF NOT EXISTS gaps (
    id           INTEGER PRIMARY KEY,
    link_key     TEXT NOT NULL UNIQUE,    -- a parse_gaps.link_key() értéke
    link         TEXT NOT NULL,
    problema     TEXT NOT NULL,
    leiras       TEXT NOT NULL DEFAULT '',
    tipus        TEXT NOT NULL CHECK (tipus IN ('nyers találat', 'összefoglalt probléma')),
    platform     TEXT NOT NULL,
    forras       TEXT NOT NULL DEFAULT '',
    published_at TEXT,
    full_text    TEXT NOT NULL DEFAULT '', -- a mentett leghosszabb szöveg (poszt, esetleg hozzászólások)
    statusz      TEXT NOT NULL DEFAULT 'új' CHECK (statusz IN ('új', 'vizsgálom', 'elvetve'))
);

-- Melyik futásban bukkant fel a poszt: ez a trendek alapja.
CREATE TABLE IF NOT EXISTS sightings (
    run_id   INTEGER NOT NULL REFERENCES runs(id),
    gap_id   INTEGER NOT NULL REFERENCES gaps(id),
    score    INTEGER,                     -- a platform saját pontszáma (upvote, HN-pont)
    comments INTEGER,
    PRIMARY KEY (run_id, gap_id)
);

-- Új elemzés új sor, így a korábbi pontszám is megmarad.
CREATE TABLE IF NOT EXISTS analyses (
    id          INTEGER PRIMARY KEY,
    gap_id      INTEGER NOT NULL REFERENCES gaps(id),
    iparag      TEXT,
    lehetoseg   TEXT CHECK (lehetoseg IN ('új termék', 'folyamathiba', 'versenytárs hibája', 'nem piaci rés')),
    fajdalom    INTEGER CHECK (fajdalom BETWEEN 1 AND 5),
    versenytars TEXT,
    celcsoport  TEXT,
    kezdotoke   TEXT,
    otlet       TEXT,
    tanulsag    TEXT,
    alap        TEXT NOT NULL,            -- mire épül: teljes szál, kivonat vagy csak összefoglaló
    keszitette  TEXT NOT NULL,            -- modell és promptverzió, vagy 'kézi'
    created_at  TEXT NOT NULL,
    idezet      TEXT,                     -- a pontszámot alátámasztó, szó szerinti idézet
    input_hash  TEXT                      -- az elemzett szöveg lenyomata: változott-e azóta
);

CREATE INDEX IF NOT EXISTS idx_analyses_gap ON analyses (gap_id, created_at);
"""

# Régebbi adatbázisból hiányozható oszlopok; a meglévő sorokhoz nem nyúl.
NEW_COLUMNS = [
    ("gaps", "full_text", "TEXT NOT NULL DEFAULT ''"),
    ("gaps", "statusz", "TEXT NOT NULL DEFAULT 'új' CHECK (statusz IN ('új', 'vizsgálom', 'elvetve'))"),
    ("analyses", "idezet", "TEXT"),
    ("analyses", "input_hash", "TEXT"),
]

# A full_text és a statusz szándékosan nincs itt: csak a store_full_texts() és a
# store_status() írja őket, így az újratöltés nem törli a saját státuszt.
# Ismert posztnál a nyers cím nem írhatja felül a már összefoglalt problémát,
# és üres érték sem törölhet korábban mentett adatot.
UPSERT_GAP = """
INSERT INTO gaps (link_key, link, problema, leiras, tipus, platform, forras, published_at)
VALUES (:link_key, :link, :problema, :leiras, :tipus, :platform, :forras, NULLIF(:datum, ''))
ON CONFLICT (link_key) DO UPDATE SET
    problema = CASE WHEN gaps.tipus = 'összefoglalt probléma' AND excluded.tipus = 'nyers találat'
                    THEN gaps.problema ELSE excluded.problema END,
    tipus = CASE WHEN gaps.tipus = 'összefoglalt probléma'
                 THEN gaps.tipus ELSE excluded.tipus END,
    leiras = COALESCE(NULLIF(excluded.leiras, ''), gaps.leiras),
    forras = COALESCE(NULLIF(excluded.forras, ''), gaps.forras),
    published_at = COALESCE(excluded.published_at, gaps.published_at)
RETURNING id
"""


# A kézi üzleti elemzés és az AI-pontozás külön sor az analyses táblában,
# ezért mindkettőből külön a legfrissebbet vesszük. A sorrend a fontosságot követi.
GAPS_QUERY = """
SELECT g.id, g.problema, COALESCE(NULLIF(g.leiras, ''), g.full_text) AS leiras, g.tipus,
       g.platform, g.forras, COALESCE(g.published_at, '') AS datum, g.link, g.statusz, g.full_text,
       (SELECT MAX(score) FROM sightings WHERE gap_id = g.id) AS upvote,
       (SELECT MAX(comments) FROM sightings WHERE gap_id = g.id) AS hozzaszolas,
       b.celcsoport, b.kezdotoke, b.otlet, b.tanulsag, b.alap,
       s.iparag, s.lehetoseg, s.fajdalom, s.versenytars, s.idezet,
       (SELECT MIN(r.started_at) FROM sightings x JOIN runs r ON r.id = x.run_id
        WHERE x.gap_id = g.id) AS first_seen
FROM gaps g
LEFT JOIN analyses b ON b.id = (
    SELECT MAX(id) FROM analyses WHERE gap_id = g.id AND otlet IS NOT NULL)
LEFT JOIN analyses s ON s.id = (
    SELECT MAX(id) FROM analyses WHERE gap_id = g.id AND lehetoseg IS NOT NULL)
ORDER BY s.fajdalom DESC NULLS LAST, g.tipus = 'összefoglalt probléma' DESC, b.id IS NULL,
         hozzaszolas DESC NULLS LAST, g.id
"""


def utc_iso(timestamp=None):
    """ISO 8601 UTC idő; időbélyeg nélkül a mostani."""
    moment = datetime.now(timezone.utc) if timestamp is None else datetime.fromtimestamp(timestamp, timezone.utc)
    return moment.isoformat(timespec="seconds")


def connect(path=DB_FILE):
    """Megnyitja az adatbázist, és létrehozza a hiányzó táblákat és oszlopokat."""
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(SCHEMA)
        for table, column, definition in NEW_COLUMNS:
            existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            if column not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    except sqlite3.Error:
        conn.close()
        raise
    return conn


def backup(path=DB_FILE):
    """Naponta egy mentés a backups/ mappába, az aznapi első módosítás előtti állapotról."""
    target = path.parent / "backups" / f"{path.stem}-{datetime.now():%Y-%m-%d}.db"
    if not path.exists() or target.exists():
        return
    target.parent.mkdir(exist_ok=True)
    partial = target.with_suffix(".tmp")  # félbeszakadt mentés ne tűnjön késznek
    partial.unlink(missing_ok=True)
    with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(partial)) as copy:
        source.backup(copy)
    partial.replace(target)


def store_run(conn, topic, source_file, started_at, rows, error=None):
    """Egy futás mentése egy tranzakcióban; `rows` kulcsa a link_key.

    Ugyanaz a fájl újratöltve a meglévő futást frissíti, így az utólag hozzáírt
    összefoglalók is bekerülnek. Élő kutatásnál a `source_file` None, ez mindig új futás.
    Az `error` a részleges forráshiba. Visszaadja a futás azonosítóját és az új posztok számát.
    """
    with conn:
        before = conn.execute("SELECT COUNT(*) FROM gaps").fetchone()[0]
        run_id = conn.execute(
            """INSERT INTO runs (topic, source_file, started_at, status, error) VALUES (?, ?, ?, 'ok', ?)
               ON CONFLICT (source_file) DO UPDATE SET
                   topic = excluded.topic, status = 'ok', error = excluded.error
               RETURNING id""",
            (topic, source_file, started_at, error),
        ).fetchone()[0]
        for key, row in rows.items():
            gap_id = conn.execute(UPSERT_GAP, {**row, "link_key": key}).fetchone()[0]
            conn.execute(
                """INSERT INTO sightings (run_id, gap_id, score, comments) VALUES (?, ?, ?, ?)
                   ON CONFLICT (run_id, gap_id) DO UPDATE SET
                       score = COALESCE(excluded.score, score),
                       comments = COALESCE(excluded.comments, comments)""",
                (run_id, gap_id, row.get("score"), row.get("comments")),
            )
        return run_id, conn.execute("SELECT COUNT(*) FROM gaps").fetchone()[0] - before


def store_full_texts(conn, texts):
    """Teljes szövegek mentése már ismert posztokhoz; `texts` kulcsa a link_key.

    Csak a full_text oszlopot írja, így összefoglalót nem módosíthat, és hosszabb
    szöveget rövidebbre nem cserél. Visszaadja a frissített posztok számát.
    """
    with conn:
        return sum(
            conn.execute(
                "UPDATE gaps SET full_text = ? WHERE link_key = ? AND length(full_text) < length(?)",
                (text, key, text),
            ).rowcount
            for key, text in texts.items()
        )


def store_status(conn, gap_id, status):
    """A találat saját státuszának mentése."""
    with conn:
        conn.execute("UPDATE gaps SET statusz = ? WHERE id = ?", (status, gap_id))


def store_failure(conn, topic, source_file, started_at, error):
    """Sikertelen futás naplózása; a korábban sikeresen betöltött futást nem rontja el."""
    with conn:
        conn.execute(
            """INSERT INTO runs (topic, source_file, started_at, status, error)
               VALUES (?, ?, ?, 'failed', ?)
               ON CONFLICT (source_file) DO UPDATE SET error = excluded.error
               WHERE runs.status != 'ok'""",
            (topic, source_file, started_at, error),
        )
