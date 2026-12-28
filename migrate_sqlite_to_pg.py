#!/usr/bin/env python3
"""A helyi gaps.db átmásolása a DATABASE_URL szerinti Postgres-adatbázisba.

python3 migrate_sqlite_to_pg.py --dry-run   # csak megmutatja, mi hiányzik a célból
python3 migrate_sqlite_to_pg.py             # a hiányzó sorok beszúrása, egy tranzakcióban

Ismételhető: csak a célból hiányzó sorokat szúrja be, a meglévőket nem módosítja és nem törli.
A gaps.db-t csak olvasásra nyitja meg. A search_usage (napi kvóta) nem költözik.
"""

import argparse
import sqlite3
import sys
from contextlib import closing

# A gaps_db importáláskor a .env fájlt is betölti (python-dotenv).
from gaps_db import DB_FILE, PostgresConnection, connect, database_url

TABLES = ["runs", "gaps", "sightings", "analyses"]  # a hivatkozott tábla van előbb


def read_table(conn, table):
    """A tábla sorai szótárként, az eredeti sorrendben."""
    cursor = conn.execute(f"SELECT * FROM {table} ORDER BY {'run_id, gap_id' if table == 'sightings' else 'id'}")
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor]


def run_key(run):
    """Fájlból töltött futásnál a fájlnév, élő kutatásnál a téma és az időpont azonosít."""
    if run["source_file"]:
        return ("fájl", run["source_file"])
    return ("élő", run["topic"], run["started_at"], run["status"])


def index_rows(rows):
    """Táblánként kulcs -> sor. A kulcsban nincs id, mert az a két adatbázisban eltérhet."""
    runs = {run["id"]: run_key(run) for run in rows["runs"]}
    gaps = {gap["id"]: gap["link_key"] for gap in rows["gaps"]}

    def analysis_key(row):
        # Az üres oszlop kimarad, így egy régebbi, kevesebb oszlopú adatbázis is összevethető.
        values = {name: value for name, value in row.items() if name not in ("id", "gap_id") and value is not None}
        return (gaps[row["gap_id"]], frozenset(values.items()))

    return {
        "runs": {run_key(row): row for row in rows["runs"]},
        "gaps": {row["link_key"]: row for row in rows["gaps"]},
        "sightings": {(runs[row["run_id"]], gaps[row["gap_id"]]): row for row in rows["sightings"]},
        "analyses": {analysis_key(row): row for row in rows["analyses"]},
    }


def read_source():
    """A gaps.db sorai, csak olvasásra megnyitva."""
    if not DB_FILE.exists():
        raise FileNotFoundError(f"nincs ilyen fájl: {DB_FILE}")
    with closing(sqlite3.connect(f"{DB_FILE.as_uri()}?mode=ro", uri=True)) as conn:
        return {table: read_table(conn, table) for table in TABLES}


def read_target(conn):
    """A cél sorai; a még nem létező tábla üresnek számít."""
    return {
        table: read_table(conn, table) if conn.execute("SELECT to_regclass(?)", (table,)).fetchone()[0] else []
        for table in TABLES
    }


def find_missing(source, target):
    """Táblánként a célból hiányzó sorok, kulcs szerint."""
    source, target = index_rows(source), index_rows(target)
    return {table: {key: row for key, row in source[table].items() if key not in target[table]} for table in TABLES}


def insert(conn, table, row):
    """Egy sor beszúrása; az id-t a cél osztja ki. Visszaadja az új id-t (sightings: run_id)."""
    row = {name: value for name, value in row.items() if name != "id"}
    return conn.execute(
        f"""INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})
            RETURNING {'run_id' if table == 'sightings' else 'id'}""",
        tuple(row.values()),
    ).fetchone()[0]


def copy_missing(conn, target, missing):
    """A hiányzó sorok beszúrása, a hivatkozásokat a cél azonosítóira cserélve."""
    existing = index_rows(target)
    run_ids = {key: row["id"] for key, row in existing["runs"].items()}
    gap_ids = {key: row["id"] for key, row in existing["gaps"].items()}
    for key, row in missing["runs"].items():
        run_ids[key] = insert(conn, "runs", row)
    for key, row in missing["gaps"].items():
        gap_ids[key] = insert(conn, "gaps", row)
    for (run, gap), row in missing["sightings"].items():
        insert(conn, "sightings", {**row, "run_id": run_ids[run], "gap_id": gap_ids[gap]})
    for (gap, _), row in missing["analyses"].items():
        insert(conn, "analyses", {**row, "gap_id": gap_ids[gap]})


def print_table(header, rows):
    print(f"{'tábla':<10}" + "".join(f"{name:>14}" for name in header))
    for table, *values in rows:
        print(f"{table:<10}" + "".join(f"{value:>14}" for value in values))


def migrate(url, dry_run):
    """Visszaadja, hogy a végén minden forrássor megvan-e a célban."""
    source = read_source()
    if not url:  # ide csak próbafutás jut el
        print("Nincs DATABASE_URL, ezért csak a forrás látszik; a cél ellenőrzése kimaradt.\n")
        print_table(["forrás"], [(table, len(source[table])) for table in TABLES])
        return True
    # A connect() a sémát is létrehozná, próbafutáskor ezért csak sima kapcsolat kell.
    with closing(PostgresConnection(url) if dry_run else connect(url)) as conn:
        before = read_target(conn)
        missing = find_missing(source, before)
        if dry_run:
            print("Próbafutás, a cél nem változott.\n")
            print_table(["forrás", "cél", "beszúrandó"],
                        [(table, len(source[table]), len(before[table]), len(missing[table])) for table in TABLES])
            return True
        with conn:
            copy_missing(conn, before, missing)
        after = read_target(conn)
    print_table(["forrás", "cél előtte", "beszúrva", "cél utána"],
                [(table, len(source[table]), len(before[table]), len(missing[table]), len(after[table]))
                 for table in TABLES])
    return not any(find_missing(source, after).values())


def main():
    parser = argparse.ArgumentParser(description="A helyi gaps.db átmásolása Postgresbe (DATABASE_URL).")
    parser.add_argument("--dry-run", action="store_true", help="csak összevet, a célba nem ír")
    args = parser.parse_args()
    try:
        url = database_url()
        if not url and not args.dry_run:
            raise ValueError("nincs beállítva a DATABASE_URL. Add meg a .env fájlban: DATABASE_URL=postgresql://…")
        complete = migrate(url, args.dry_run)
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f"Hiba: {error}", file=sys.stderr)
        return 1
    if not complete:
        print("Hiba: a célból a másolás után is hiányzik sor.", file=sys.stderr)
        return 1
    print("\nKész." if args.dry_run else "\nKész, a forrás minden sora megvan a célban.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
