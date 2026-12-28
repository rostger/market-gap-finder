"""Az adatbázis: séma, megnyitás, napi mentés és deduplikált betöltés.

Ha a DATABASE_URL postgres:// vagy postgresql:// címmel kezdődik, PostgreSQL-t használ,
különben a helyi gaps.db SQLite-fájlt. A hívó mindkét esetben ugyanazt kapja: `?` és `:név`
helyőrzők, tuple sorok, tranzakciót kezelő `with conn:` és sqlite3.Error kivételek.
"""

import os
import re
import sqlite3
import sys
import time
import warnings
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

DB_FILE = Path(__file__).resolve().parent / "gaps.db"
ENV_FILE = DB_FILE.with_name(".env")
POSTGRES_PREFIXES = ("postgres://", "postgresql://")
DEFAULT_DAILY_SEARCH_LIMIT = 3  # keresés felhasználónként és UTC-naponként
MAX_QUERY_LENGTH = 120
CONNECT_RETRY_PAUSE = 1.0  # másodperc; az alvó Neon-adatbázis ébredésére várunk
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

-- A bejelentkezett felhasználók keresései, a napi kvótához.
CREATE TABLE IF NOT EXISTS search_usage (
    id         INTEGER PRIMARY KEY,
    user_email TEXT NOT NULL,             -- kisbetűsítve
    query_text TEXT NOT NULL,
    query_date TEXT NOT NULL,             -- ÉÉÉÉ-HH-NN, UTC
    created_at TEXT NOT NULL              -- ISO 8601, UTC
);

CREATE INDEX IF NOT EXISTS idx_search_usage_day ON search_usage (user_email, query_date);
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


def load_env():
    """A .env betöltése; a már beállított környezeti változó az erősebb."""
    if ENV_FILE.exists():
        from dotenv import load_dotenv  # .env nélkül a csomag sem kell

        load_dotenv(ENV_FILE)


# Importáláskor, hogy minden script és a dashboard ugyanazt az adatbázist használja.
load_env()


def setting(name):
    """Beállítás a környezetből, ennek hiányában a Streamlit secretsből; None, ha egyikben sincs.

    A secretset csak futó dashboardban nézi, így a többi scriptnek nem kell a Streamlit.
    """
    if value := os.environ.get(name, "").strip():
        return value
    streamlit = sys.modules.get("streamlit")
    if streamlit is None:
        return None
    try:
        return streamlit.secrets[name]
    except (KeyError, FileNotFoundError, AttributeError):  # nincs ilyen kulcs vagy secrets.toml
        return None


def database_url():
    """A Postgres címe, vagy None, ha a helyi SQLite az aktív."""
    url = str(setting("DATABASE_URL") or "").strip()
    if url.startswith(POSTGRES_PREFIXES):
        return url
    if url:  # az értéket nem írjuk ki, mert jelszó lehet benne
        print("Figyelem: a DATABASE_URL nem postgres:// vagy postgresql:// címmel kezdődik, "
              "ezért a helyi gaps.db az aktív.", file=sys.stderr)
    return None


# Szövegkonstans, megjegyzés és típuskonverzió változatlan marad, a többi helyőrző átíródik.
PLACEHOLDER = re.compile(r"'(?:[^']|'')*'|--[^\n]*|::|\?|:([a-z_]\w*)|%", re.I)


def to_postgres_sql(sql):
    """SQLite-helyőrzők átírása: `?` -> `%s`, `:név` -> `%(név)s`."""
    def replace(match):
        if match.group(1):
            return f"%({match.group(1)})s"
        return "%s" if match.group() == "?" else match.group().replace("%", "%%")

    return PLACEHOLDER.sub(replace, sql)


@contextmanager
def postgres_errors():
    """A psycopg hibái sqlite3-hibaként, hogy a hívóknak ne kelljen kétfélét kezelni."""
    import psycopg

    try:
        yield
    except psycopg.IntegrityError as error:
        raise sqlite3.IntegrityError(str(error).strip()) from error
    except psycopg.OperationalError as error:
        raise sqlite3.OperationalError(str(error).strip()) from error
    except psycopg.Error as error:
        raise sqlite3.DatabaseError(str(error).strip()) from error


def safe_error(error):
    """Naplózható hibaszöveg. A psycopg üzenetében hoszt, felhasználó vagy a teljes cím is lehet,
    ezért Postgres-hibánál csak a hibatípusok szerepelnek."""
    chain, current = [], error
    while current is not None:
        chain.append(type(current))
        current = current.__cause__
    if any(kind.__module__.split(".")[0] == "psycopg" for kind in chain):
        return "adatbázishiba (" + " <- ".join(kind.__name__ for kind in chain) + ")"
    return f"{type(error).__name__}: {error}"


class PostgresCursor:
    """A sqlite3.Cursor itt használt része psycopg-kurzorral."""

    def __init__(self, cursor):
        self._cursor = cursor

    def execute(self, sql, params=None):
        with postgres_errors():
            # Paraméter nélkül a psycopg a % jelet sem értelmezi, ezért nincs mit átírni.
            self._cursor.execute(sql if params is None else to_postgres_sql(sql), params)
        return self

    def fetchone(self):
        with postgres_errors():
            return self._cursor.fetchone()

    def fetchall(self):
        with postgres_errors():
            return self._cursor.fetchall()

    def __iter__(self):
        return iter(self.fetchall())

    @property
    def description(self):
        return self._cursor.description

    @property
    def rowcount(self):
        return self._cursor.rowcount

    def close(self):
        self._cursor.close()


class PostgresConnection:
    """A sqlite3.Connection itt használt része.

    Tranzakció csak a `with conn:` blokkban van nyitva, így lassú AI-hívás közben sem marad
    függőben. A psycopg saját `with` blokkja a kapcsolatot is lezárná, ezért kell ez az osztály.
    """

    def __init__(self, url):
        try:
            import psycopg
        except ImportError as error:
            raise sqlite3.OperationalError(
                "a Postgreshez hiányzik a psycopg csomag: pip install -r requirements.txt") from error
        # A pandas az SQLAlchemy nélküli kapcsolatra figyelmeztet, de a lekérdezés működik.
        warnings.filterwarnings("ignore", message="pandas only supports SQLAlchemy", category=UserWarning)
        # Előkészített utasítások nélkül a Neon kapcsolatmegosztójával (-pooler) is működik.
        options = {"autocommit": True, "prepare_threshold": None, "connect_timeout": 15}
        with postgres_errors():
            try:
                self._conn = psycopg.connect(url, **options)
            except psycopg.OperationalError:
                # Az üresjárat miatt leállt Neon az első kapcsolódást megszakíthatja.
                time.sleep(CONNECT_RETRY_PAUSE)
                self._conn = psycopg.connect(url, **options)
        self._transactions = []

    def cursor(self):
        with postgres_errors():
            return PostgresCursor(self._conn.cursor())

    def execute(self, sql, params=None):
        return self.cursor().execute(sql, params)

    def __enter__(self):
        transaction = self._conn.transaction()
        with postgres_errors():
            transaction.__enter__()
        self._transactions.append(transaction)
        return self

    def __exit__(self, *error):
        with postgres_errors():
            return self._transactions.pop().__exit__(*error)

    def commit(self):
        with postgres_errors():
            self._conn.commit()

    def rollback(self):
        with postgres_errors():
            self._conn.rollback()

    def close(self):
        self._conn.close()


_initialized_urls = set()  # a sémát folyamatonként elég egyszer ellenőrizni


def init_postgres(conn):
    """A hiányzó táblák és oszlopok létrehozása; ismételhető, meglévő adathoz nem nyúl."""
    schema = SCHEMA.replace("INTEGER PRIMARY KEY", "INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY")
    columns = "".join(
        f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {definition};\n"
        for table, column, definition in NEW_COLUMNS
    )
    with conn:
        # Két egyszerre induló folyamat ne ütközzön a táblák létrehozásakor.
        conn.execute("SELECT pg_advisory_xact_lock(20261228)")
        conn.execute(schema + columns)


def connect(target=None):
    """Megnyitja az adatbázist, és létrehozza a hiányzó táblákat és oszlopokat.

    Paraméter nélkül a DATABASE_URL dönt. A `target` lehet Postgres-cím vagy SQLite-fájl is.
    Mindig új kapcsolatot ad, amelyet a hívó zár le. Ne tedd cache-be: a Neon az üresjárati
    kapcsolatokat megszakítja, és a cache-ben halott kapcsolat maradna.
    """
    target = target or database_url()
    if not target and os.environ.get("CI", "").lower() in ("true", "1"):
        # Az automata futás gépe eldobható, a helyi fájlba írt eredmény észrevétlenül elveszne.
        raise sqlite3.OperationalError("CI-futtatásnál kötelező a DATABASE_URL (postgresql://…), "
                                       "a helyi gaps.db itt nem használható")
    target = target or DB_FILE
    if not str(target).startswith(POSTGRES_PREFIXES):
        return connect_sqlite(target)
    conn = PostgresConnection(target)
    if target not in _initialized_urls:
        try:
            init_postgres(conn)
        except sqlite3.Error:
            conn.close()
            raise
        _initialized_urls.add(target)
    return conn


def connect_sqlite(path):
    """A helyi SQLite-fájl megnyitása."""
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
    """Naponta egy mentés a backups/ mappába, az aznapi első módosítás előtti állapotról.

    Postgresnél nem csinál semmit, ott a szolgáltató mentése számít.
    """
    if database_url():
        return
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
                       score = COALESCE(excluded.score, sightings.score),
                       comments = COALESCE(excluded.comments, sightings.comments)""",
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


def clean_query(text):
    """A keresett téma egységes alakban; ValueError, ha üres, túl rövid vagy túl hosszú."""
    query = " ".join(text.split())
    if not query:
        raise ValueError("adj meg egy témát")
    if not 2 <= len(query) <= MAX_QUERY_LENGTH:
        raise ValueError(f"a téma 2–{MAX_QUERY_LENGTH} karakter hosszú legyen")
    return query


def normalize_email(email):
    return email.strip().lower()


def daily_search_limit():
    """A DAILY_SEARCH_LIMIT értéke; hiányzó vagy hibás értéknél az alapértelmezés. A 0 letiltja a keresést."""
    value = setting("DAILY_SEARCH_LIMIT")
    if value is None:
        return DEFAULT_DAILY_SEARCH_LIMIT
    try:
        limit = int(str(value))
        if limit >= 0:
            return limit
    except ValueError:
        pass
    print(f"Figyelem: a DAILY_SEARCH_LIMIT nem nemnegatív egész szám, ezért {DEFAULT_DAILY_SEARCH_LIMIT} "
          "az érvényes.", file=sys.stderr)
    return DEFAULT_DAILY_SEARCH_LIMIT


def search_allowed(email):
    """Kereshet-e a cím az ALLOWED_SEARCH_EMAILS szerint; üres listánál minden belépett felhasználó."""
    value = setting("ALLOWED_SEARCH_EMAILS") or ""
    items = value.split(",") if isinstance(value, str) else value  # a TOML-ban lista is lehet
    allowed = {normalize_email(str(item)) for item in items} - {""}
    email = normalize_email(email)
    return bool(email) and (not allowed or email in allowed)


def searches_used(conn, user_email):
    """A felhasználó mai (UTC) kereséseinek száma."""
    return conn.execute(
        "SELECT COUNT(*) FROM search_usage WHERE user_email = ? AND query_date = ?",
        (normalize_email(user_email), utc_iso()[:10]),
    ).fetchone()[0]


def use_search_quota(conn, user_email, query_text, daily_limit=None):
    """Naplózza a keresést, ha a felhasználó napi kerete engedi.

    True: a keresés indulhat, és már bele is számít a keretbe. False: a keret elfogyott,
    ilyenkor nem készül bejegyzés. A nap UTC szerint vált. Limit nélkül a beállított érvényes.
    """
    email, query, now = normalize_email(user_email), clean_query(query_text), utc_iso()
    if not email:
        raise ValueError("a kvótához e-mail-cím kell")
    if daily_limit is None:
        daily_limit = daily_search_limit()
    with conn:
        if isinstance(conn, PostgresConnection):
            # Két egyidejű kérés se léphesse túl a keretet; SQLite-ban egyszerre csak egy író lehet.
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(?))", (email,))
        return conn.execute(
            """INSERT INTO search_usage (user_email, query_text, query_date, created_at)
               SELECT ?, ?, ?, ?
               WHERE (SELECT COUNT(*) FROM search_usage WHERE user_email = ? AND query_date = ?) < ?""",
            (email, query, now[:10], now, email, now[:10], daily_limit),
        ).rowcount == 1
