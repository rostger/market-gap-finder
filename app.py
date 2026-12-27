"""Streamlit dashboard a gaps.db böngészéséhez."""

import re
import sqlite3
from contextlib import closing
from datetime import datetime

import pandas as pd
import streamlit as st

from gaps_db import DB_FILE, connect
from parse_gaps import clean

BUSINESS_COLUMNS = ["celcsoport", "kezdotoke", "otlet", "tanulsag", "alap"]
SUMMARY_TYPE = "összefoglalt probléma"
RAW_TYPE = "nyers találat"


# A kézi üzleti elemzés és az AI-pontozás külön sor az analyses táblában,
# ezért mindkettőből külön a legfrissebbet vesszük.
GAPS_QUERY = """
SELECT g.id, g.problema, COALESCE(NULLIF(g.leiras, ''), g.full_text) AS leiras, g.tipus,
       g.platform, g.forras, COALESCE(g.published_at, '') AS datum, g.link,
       b.celcsoport, b.kezdotoke, b.otlet, b.tanulsag, b.alap,
       s.iparag, s.lehetoseg, s.fajdalom, s.versenytars, s.idezet
FROM gaps g
LEFT JOIN analyses b ON b.id = (
    SELECT MAX(id) FROM analyses WHERE gap_id = g.id AND otlet IS NOT NULL)
LEFT JOIN analyses s ON s.id = (
    SELECT MAX(id) FROM analyses WHERE gap_id = g.id AND lehetoseg IS NOT NULL)
ORDER BY s.fajdalom DESC NULLS LAST, b.id IS NULL, g.id
"""
RUNS_QUERY = """
SELECT r.id, r.topic, r.started_at, COUNT(s.gap_id) AS talalat
FROM runs r LEFT JOIN sightings s ON s.run_id = r.id
WHERE r.status = 'ok' GROUP BY r.id ORDER BY r.started_at DESC, r.id DESC
"""


def load_data() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Találatok, futások és előfordulások; hiba esetén üzenetet mutat és leáll."""
    # Ellenőrzés nélkül a connect() üres adatbázist hozna létre.
    if not DB_FILE.exists():
        st.error("Nincs `gaps.db`. Futtasd előbb: `python3 parse_gaps.py`")
        st.stop()
    try:
        with closing(connect()) as conn:
            gaps = pd.read_sql_query(GAPS_QUERY, conn)
            runs = pd.read_sql_query(RUNS_QUERY, conn)
            sightings = pd.read_sql_query("SELECT run_id, gap_id FROM sightings", conn)
    except (sqlite3.Error, pd.errors.DatabaseError) as error:
        st.error(f"A `gaps.db` nem olvasható: {error}")
        st.stop()
    gaps["fajdalom"] = pd.to_numeric(gaps["fajdalom"]).astype("Int64")
    text_columns = gaps.columns.difference(["id", "fajdalom"])
    gaps[text_columns] = gaps[text_columns].astype(object).fillna("").astype(str)
    return gaps, runs, sightings


def local_time(timestamp: str) -> str:
    """Az adatbázis UTC ideje helyi idő szerint."""
    return datetime.fromisoformat(timestamp).astimezone().strftime("%Y-%m-%d %H:%M")


def filter_data(
    data: pd.DataFrame, types: list[str], platforms: list[str], query: str
) -> pd.DataFrame:
    """Szűr; az üres választás azt jelenti, hogy nincs szűrés."""
    if types:
        data = data[data["tipus"].isin(types)]
    if platforms:
        data = data[data["platform"].isin(platforms)]
    # Minden beírt szónak szerepelnie kell a sorban, bármelyik szöveges oszlopban.
    text = data["problema"]
    for column in ["leiras", "forras", "celcsoport", "otlet", "tanulsag", "iparag", "lehetoseg"]:
        text = text + " " + data[column]
    text = text.str.casefold()
    for word in query.casefold().split():
        mask = text.str.contains(word, regex=False)
        data, text = data[mask], text[mask]
    return data


def options(column: pd.Series) -> list[str]:
    return sorted(value for value in column.unique() if value)


def escape_markdown(text: str) -> str:
    """A posztok szövege sima szövegként jelenjen meg, ne formázásként."""
    return re.sub(r"([\\`*_{}\[\]()#+\-.!$~|<>:&])", r"\\\1", text)


def to_csv(data: pd.DataFrame) -> bytes:
    """Letölthető CSV; a képletnek látszó cellákat az Excel nem futtatja le."""
    data = data.drop(columns="id")
    text_columns = data.columns.drop("fajdalom")
    data[text_columns] = data[text_columns].map(clean)
    return data.to_csv(index=False).encode("utf-8-sig")


def show_distribution(data: pd.DataFrame) -> None:
    """Iparág és típus szerinti eloszlás a már pontozott találatokból."""
    st.header("Iparágak és lehetőségek")
    scored = data[data["lehetoseg"] != ""]
    if scored.empty:
        st.info(
            "A szűrésnek megfelelő találatok között még nincs AI-pontozott. "
            "Pontozás indítása: `.venv/bin/python score_gaps.py --limit 10`"
        )
        return
    st.caption(f"{len(scored)} pontozott találat a szűrésnek megfelelő {len(data)} közül")
    for area, column, title in zip(st.columns(2), ["iparag", "lehetoseg"], ["Iparág", "Lehetőség típusa"]):
        counts = scored[column].value_counts().rename_axis(title).reset_index(name="Találat")
        area.subheader(title)
        area.bar_chart(
            counts, x=title, y="Találat", x_label="", y_label="Találatok száma",
            horizontal=True, sort="-Találat", color="#257de0", height=80 + 40 * len(counts),
            alt=f"Pontozott találatok száma {title.lower()} szerint",
        )


def show_score(row: dict) -> None:
    """AI-pontozás a kártyán; csak akkor hívjuk, ha van."""
    with st.container(horizontal=True):
        st.badge(escape_markdown(row["lehetoseg"]), color="blue")
        if pd.isna(row["fajdalom"]):
            st.badge("Fájdalom: nincs pont, kevés a szöveg", color="gray")
        else:
            st.badge(f"Fájdalom: {row['fajdalom']}/5", color="orange")
        st.badge(escape_markdown(row["iparag"]), color="gray")
    if row["versenytars"]:
        st.markdown(f"**Érintett versenytárs:** {escape_markdown(row['versenytars'])}")
    if row["idezet"]:
        st.markdown(f"> „{escape_markdown(' '.join(row['idezet'].split()))}”")


def show_card(row: dict) -> None:
    """Egy összefoglalt probléma kártyája."""
    with st.container(border=True):
        st.markdown(f"#### {escape_markdown(row['problema'])}")
        details = [row["platform"], row["forras"], row["datum"]]
        st.caption(escape_markdown(" · ".join(value for value in details if value)))
        if row["lehetoseg"]:
            show_score(row)
        if row["otlet"]:
            audience, capital = st.columns(2)
            audience.markdown(f"**Célcsoport**  \n{escape_markdown(row['celcsoport'])}")
            capital.markdown(f"**Kezdőtőke-igény (becslés)**  \n{escape_markdown(row['kezdotoke'])}")
            st.markdown(f"**Ötlet:** {escape_markdown(row['otlet'])}")
            st.markdown(f"**Üzleti tanulság (feltevés):** {escape_markdown(row['tanulsag'])}")
            st.caption(f"Saját becslés, nem piaci adat. {escape_markdown(row['alap'])}")
        if row["leiras"]:
            st.markdown(f"**Kivonat a posztból:** {escape_markdown(' '.join(row['leiras'].split())[:500])} …")
        else:
            st.markdown("*Nincs mentett kivonat, a részletek az eredeti posztban olvashatók.*")
        st.link_button("Eredeti poszt megnyitása", row["link"])


st.set_page_config(page_title="Market Gap Finder", page_icon="🔎", layout="wide")
# Fix felső margó és nagyobb sormagasság, hogy a cím ne vágódjon le a fejlécnél.
st.html(
    """<style>
    [data-testid="stMainBlockContainer"] { padding-top: 6rem !important; }
    h1 { line-height: 1.4 !important; overflow: visible !important; }
    </style>"""
)
st.title("Market Gap Finder")

df, runs, sightings = load_data()
if df.empty:
    st.info("A `gaps.db` még nem tartalmaz találatot. Futtasd előbb: `python3 parse_gaps.py`")
    st.stop()

# A mutatók a teljes adatbázisra vonatkoznak, a szűrők csak a lenti listákra.
total, summarized, run_count, updated = st.columns(4)
total.metric("Összes egyedi találat", len(df))
summarized.metric("Összefoglalt problémák", int((df["tipus"] == SUMMARY_TYPE).sum()))
run_count.metric("Kutatások (futások)", len(runs))
updated.metric("Legutóbbi frissítés", local_time(runs["started_at"].max())[:10] if len(runs) else "–")

with st.sidebar:
    st.header("Szűrők")
    run_labels = {
        run["id"]: f"{local_time(run['started_at'])} · {run['topic']} ({run['talalat']} találat)"
        for run in runs.to_dict("records")
    }
    selected_run = st.selectbox(
        "Kutatás / Futás", [None, *run_labels], format_func=lambda run: run_labels.get(run, "Mind")
    )
    types = options(df["tipus"])
    selected_types = st.multiselect(
        "Találat típusa",
        types,
        default=[SUMMARY_TYPE] if SUMMARY_TYPE in types else [],
        placeholder="Mind",
    )
    selected_platforms = st.multiselect(
        "Platform", options(df["platform"]), placeholder="Mind"
    )
    search = st.text_input("Keresés", placeholder="pl. számla, admin, scheduling")

# A nyers szekció a típusszűrőtől függetlenül mindig elérhető marad az oldal alján.
in_run = df
if selected_run is not None:
    in_run = df[df["id"].isin(sightings.loc[sightings["run_id"] == selected_run, "gap_id"])]
matching = filter_data(in_run, [], selected_platforms, search)
filtered = filter_data(matching, selected_types, [], "")
summaries = matching[matching["tipus"] == SUMMARY_TYPE]
raw = matching[matching["tipus"] == RAW_TYPE]

show_distribution(matching)

if not selected_types or SUMMARY_TYPE in selected_types:
    st.header("Top fájdalompontok és üzleti tanulságok")
    if summaries.empty:
        st.info("Nincs a szűrésnek megfelelő összefoglalt probléma.")
    for card in summaries.to_dict("records"):
        show_card(card)

st.download_button(
    f"Szűrt lista letöltése ({len(filtered)} sor, CSV)",
    data=to_csv(filtered),
    file_name="market_gaps_szurt.csv",
    mime="text/csv",
    disabled=filtered.empty,
)

with st.expander(
    "Nyers adatforrások (Reddit / HN / GitHub)", expanded=RAW_TYPE in selected_types
):
    st.caption(f"{len(raw)} nyers, még nem ellenőrzött találat")
    if raw.empty:
        st.info("Nincs a szűrésnek megfelelő nyers találat.")
    else:
        st.dataframe(
            raw.drop(columns=["id", "tipus", *BUSINESS_COLUMNS, "versenytars"]),
            hide_index=True,
            column_config={
                "problema": st.column_config.TextColumn("Poszt címe", width="large"),
                "leiras": st.column_config.TextColumn("Leírás", width="medium"),
                "platform": "Platform",
                "forras": "Forrás",
                "datum": "Dátum",
                "iparag": "Iparág",
                "lehetoseg": "Lehetőség típusa",
                "fajdalom": st.column_config.NumberColumn("Fájdalom (1–5)"),
                "idezet": "Idézet",
                "link": st.column_config.LinkColumn("Link", display_text="Megnyitás"),
            },
        )
