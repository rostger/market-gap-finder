"""Streamlit dashboard a market_gaps.csv böngészéséhez."""

import re
from pathlib import Path

import pandas as pd
import streamlit as st

from parse_gaps import link_key

CSV_FILE = Path(__file__).resolve().parent / "market_gaps.csv"
ANALYSIS_FILE = CSV_FILE.with_name("uzleti_elemzes.csv")
COLUMNS = ["problema", "leiras", "tipus", "platform", "forras", "datum", "link"]
ANALYSIS_COLUMNS = ["celcsoport", "kezdotoke", "otlet", "tanulsag", "alap"]
SUMMARY_TYPE = "összefoglalt probléma"
RAW_TYPE = "nyers találat"


def load_data() -> pd.DataFrame:
    """Beolvassa a CSV-t; hiba esetén üzenetet mutat és leállítja az oldalt."""
    try:
        data = pd.read_csv(
            CSV_FILE, encoding="utf-8-sig", dtype=str, keep_default_na=False
        )
    except FileNotFoundError:
        st.error("Nincs `market_gaps.csv`. Futtasd előbb: `python3 parse_gaps.py`")
        st.stop()
    except (OSError, UnicodeError, pd.errors.EmptyDataError, pd.errors.ParserError) as error:
        st.error(f"A `market_gaps.csv` nem olvasható: {error}")
        st.stop()

    missing = [column for column in COLUMNS if column not in data.columns]
    if missing:
        st.error(f"Hiányzó oszlopok a CSV-ben: {', '.join(missing)}")
        st.stop()
    return data[COLUMNS]


def add_analysis(data: pd.DataFrame) -> pd.DataFrame:
    """Link alapján hozzáfűzi a kézzel karbantartott üzleti elemzést, ha van."""
    try:
        analysis = pd.read_csv(
            ANALYSIS_FILE, encoding="utf-8-sig", dtype=str, keep_default_na=False
        )
        analysis = analysis[["link", *ANALYSIS_COLUMNS]]
    except FileNotFoundError:
        analysis = pd.DataFrame(columns=["link", *ANALYSIS_COLUMNS], dtype=str)
    except (OSError, ValueError, KeyError) as error:
        st.warning(f"Az `{ANALYSIS_FILE.name}` nem olvasható, elemzés nélkül folytatom: {error}")
        analysis = pd.DataFrame(columns=["link", *ANALYSIS_COLUMNS], dtype=str)
    # A Reddit-link rövid és hosszú alakja ugyanarra a szálra mutat.
    analysis = analysis.assign(key=analysis["link"].map(link_key)).drop(columns="link")
    analysis = analysis.drop_duplicates("key")
    merged = data.assign(key=data["link"].map(link_key)).merge(analysis, on="key", how="left")
    return merged.drop(columns="key").fillna("")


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
    for column in ["leiras", "forras", "celcsoport", "otlet", "tanulsag"]:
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


def show_card(row: dict[str, str]) -> None:
    """Egy összefoglalt probléma kártyája."""
    with st.container(border=True):
        st.markdown(f"#### {escape_markdown(row['problema'])}")
        details = [row["platform"], row["forras"], row["datum"]]
        st.caption(escape_markdown(" · ".join(value for value in details if value)))
        if row["otlet"]:
            audience, capital = st.columns(2)
            audience.markdown(f"**Célcsoport**  \n{escape_markdown(row['celcsoport'])}")
            capital.markdown(f"**Kezdőtőke-igény (becslés)**  \n{escape_markdown(row['kezdotoke'])}")
            st.markdown(f"**Ötlet:** {escape_markdown(row['otlet'])}")
            st.markdown(f"**Üzleti tanulság (feltevés):** {escape_markdown(row['tanulsag'])}")
            st.caption(f"Saját becslés, nem piaci adat. {escape_markdown(row['alap'])}")
        if row["leiras"]:
            st.markdown(f"**Kivonat a posztból:** {escape_markdown(row['leiras'])} …")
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

df = add_analysis(load_data())
if df.empty:
    st.info("A `market_gaps.csv` nem tartalmaz találatot.")
    st.stop()

total, summarized, platform_count = st.columns(3)
total.metric("Összes találat", len(df))
summarized.metric("Összefoglalt problémák", int((df["tipus"] == SUMMARY_TYPE).sum()))
platform_count.metric("Platformok száma", len(options(df["platform"])))

with st.sidebar:
    st.header("Szűrők")
    types = options(df["tipus"])
    selected_types = st.multiselect(
        "Típus",
        types,
        default=[SUMMARY_TYPE] if SUMMARY_TYPE in types else [],
        placeholder="Mind",
    )
    selected_platforms = st.multiselect(
        "Platform", options(df["platform"]), placeholder="Mind"
    )
    search = st.text_input("Keresés", placeholder="pl. számla, admin, scheduling")

# A nyers szekció a típusszűrőtől függetlenül mindig elérhető marad az oldal alján.
matching = filter_data(df, [], selected_platforms, search)
filtered = filter_data(matching, selected_types, [], "")
summaries = matching[matching["tipus"] == SUMMARY_TYPE]
raw = matching[matching["tipus"] == RAW_TYPE]

if not selected_types or SUMMARY_TYPE in selected_types:
    st.header("Top fájdalompontok és üzleti tanulságok")
    if summaries.empty:
        st.info("Nincs a szűrésnek megfelelő összefoglalt probléma.")
    for card in summaries.to_dict("records"):
        show_card(card)

st.download_button(
    f"Szűrt lista letöltése ({len(filtered)} sor, CSV)",
    data=filtered.to_csv(index=False).encode("utf-8-sig"),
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
            raw.drop(columns=["tipus", *ANALYSIS_COLUMNS]),
            hide_index=True,
            column_config={
                "problema": st.column_config.TextColumn("Poszt címe", width="large"),
                "leiras": st.column_config.TextColumn("Leírás", width="medium"),
                "platform": "Platform",
                "forras": "Forrás",
                "datum": "Dátum",
                "link": st.column_config.LinkColumn("Link", display_text="Megnyitás"),
            },
        )
