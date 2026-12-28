"""Streamlit dashboard a gaps.db böngészéséhez."""

import os
import re
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Mapping
from contextlib import closing
from datetime import datetime
from importlib.util import find_spec

import pandas as pd
import streamlit as st

from fetch_gaps import MODES, prefilter, research
from gaps_db import (
    DB_FILE, GAPS_QUERY, MAX_QUERY_LENGTH, STATUSES, backup, clean_query, connect, daily_search_limit,
    database_url, normalize_email, safe_error, search_allowed, searches_used, store_status,
    use_search_quota, utc_iso,
)
from parse_gaps import INPUT_DIR, clean

BUSINESS_COLUMNS = ["celcsoport", "kezdotoke", "otlet", "tanulsag", "alap"]
SUMMARY_TYPE = "összefoglalt probléma"
RAW_TYPE = "nyers találat"
SORT_NEWEST, SORT_PAIN, SORT_STATUS = "Legfrissebb", "Legmagasabb fájdalom", "Státusz"
SORT_PROMISING = "Legígéretesebb"
PERIODS = {"30 nap": 30, "90 nap": 90, "1 év": 365}
HIDDEN_COLUMNS = ["id", "first_seen", "full_text"]
RAW_CARDS = 10
CHART_COLOR = "#257de0"
# Kezdő perjel nélkül: a Streamlit Cloud az appot a /~/+/ útvonalon futtatja, a /app/static/ ott nem az appé.
PRIVACY_URL = "app/static/privacy.html"
AUTH_KEYS = ["redirect_uri", "cookie_secret", "client_id", "client_secret", "server_metadata_url"]


RUNS_QUERY = """
SELECT r.id, r.topic, r.started_at, COUNT(s.gap_id) AS talalat
FROM runs r LEFT JOIN sightings s ON s.run_id = r.id
WHERE r.status = 'ok' GROUP BY r.id ORDER BY r.started_at DESC, r.id DESC
"""


def log_error(action: str, error: Exception) -> None:
    """A részletek csak a szerver naplójába kerülnek, az adatbázis címe és a jelszó oda sem."""
    print(f"{action}: {safe_error(error)}", file=sys.stderr)


def load_data() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Találatok, futások és előfordulások; hiba esetén üzenetet mutat és leáll."""
    # Ellenőrzés nélkül a connect() üres helyi adatbázist hozna létre. Postgreshez nem kell fájl.
    if not database_url() and not DB_FILE.exists():
        st.error("Nincs adatbázis. Állítsd be a `DATABASE_URL` értékét, vagy futtasd: `python3 parse_gaps.py`")
        st.stop()
    try:
        with closing(connect()) as conn:
            gaps = pd.read_sql_query(GAPS_QUERY, conn)
            runs = pd.read_sql_query(RUNS_QUERY, conn)
            sightings = pd.read_sql_query("SELECT run_id, gap_id FROM sightings", conn)
    except (sqlite3.Error, pd.errors.DatabaseError) as error:
        log_error("Az adatbázis nem olvasható", error)
        st.error("Az adatbázis most nem olvasható. Próbáld újra később; a részletek a szerver naplójában vannak.")
        st.stop()
    numbers = ["fajdalom", "upvote", "hozzaszolas"]
    gaps[numbers] = gaps[numbers].apply(pd.to_numeric).astype("Int64")
    text_columns = gaps.columns.difference(["id", *numbers])
    gaps[text_columns] = gaps[text_columns].astype(object).fillna("").astype(str)
    # Menet közben számoljuk, így a régi találatokra is érvényes, és nem keveredik az AI-pontszámmal.
    scores = [
        prefilter(f"{row.problema} {row.full_text or row.leiras}",
                  None if pd.isna(row.upvote) else row.upvote,
                  None if pd.isna(row.hozzaszolas) else row.hozzaszolas)
        for row in gaps.itertuples()
    ]
    gaps["igeretesseg"] = pd.Series([points for points, _ in scores], index=gaps.index, dtype="int64")
    gaps["jelek"] = pd.Series([", ".join(signals) for _, signals in scores], index=gaps.index, dtype=object)
    return gaps, runs, sightings


def refresh_data() -> None:
    """Az új helyi kutatási fájlok betöltése; AI-hívás nincs benne.

    Kutatási mappa nélkül (pl. Streamlit Cloudon) nincs mit betölteni. Ott a kattintás utáni
    újrafutás a frissítés, mert a load_data() cache nélkül olvas az adatbázisból.
    """
    if not can_write():
        return
    if database_url() and not INPUT_DIR.is_dir():
        st.session_state["refresh_result"] = (True, "")
        return
    script = DB_FILE.with_name("parse_gaps.py")
    try:
        result = subprocess.run(
            [sys.executable, str(script)], capture_output=True, text=True, encoding="utf-8",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=60,
        )
        success, output = result.returncode == 0, f"{result.stdout}\n{result.stderr}".strip()
    except (OSError, subprocess.TimeoutExpired) as error:
        success, output = False, str(error)
    if not success:
        # A parse_gaps.py az utolsó sorba írja a hibát, kapcsolati adatok nélkül.
        reason = output.splitlines()[-1] if output else "nincs hibaüzenet"
        print(f"A frissítés nem sikerült: {reason}", file=sys.stderr)
    st.session_state["refresh_result"] = (success, output)


def auth_configured() -> bool:
    """Teljes-e az [auth] szekció; secrets.toml nélkül sem dob hibát."""
    try:
        auth = st.secrets["auth"]
    except (KeyError, FileNotFoundError):
        return False
    complete = isinstance(auth, Mapping) and all(str(auth.get(key, "")).strip() for key in AUTH_KEYS)
    return complete and find_spec("authlib") is not None


def signed_in_email() -> str:
    """A belépett felhasználó normalizált címe; üres, ha nincs belépve.

    Mindig az st.user aktuális értékéből, cache nélkül, hogy ne keveredjenek a felhasználók.
    """
    if not auth_configured() or not st.user.get("is_logged_in", False):
        return ""
    if st.user.get("email_verified") is False:
        return ""
    return normalize_email(str(st.user.get("email") or ""))


def can_write() -> bool:
    """Kereshet és módosíthat-e a mostani felhasználó."""
    return search_allowed(signed_in_email())


def remaining_searches(email: str, refresh: bool) -> int | None:
    """A mai maradék keret, vagy None, ha nem olvasható.

    A felhasznált darabszám a munkamenetben marad, hogy ne kelljen minden kattintásnál
    lekérdezni. Ez csak kijelzés: induláskor a use_search_quota() az adatbázisban dönt.
    """
    key = (email, utc_iso()[:10])
    known = st.session_state.get("quota_used")
    if refresh or known is None or known[0] != key:
        used = 0
        if database_url() or DB_FILE.exists():
            try:
                with closing(connect()) as conn:
                    used = searches_used(conn, email)
            except sqlite3.Error as error:
                log_error("A keresési keret nem olvasható", error)
                return None
        known = st.session_state["quota_used"] = (key, used)
    return max(0, daily_search_limit() - known[1])


def show_account(refresh_quota: bool) -> bool:
    """Belépés, fiók és napi keret; True, ha a felhasználó most indíthat keresést."""
    if not auth_configured():
        st.info("A Google-belépés még nincs konfigurálva, ezért új keresés nem indítható.")
        return False
    if not st.user.get("is_logged_in", False):
        st.caption("Új keresés indításához jelentkezz be. A dashboard belépés nélkül is böngészhető.")
        st.button("Bejelentkezés Google-fiókkal", icon=":material/login:", width="stretch", on_click=st.login)
        return False

    email, name = signed_in_email(), str(st.user.get("name") or "")
    if name:
        st.markdown(f"**{escape_markdown(name)}**")
    st.caption(escape_markdown(email) or "A fiókhoz nem tartozik megerősített e-mail-cím.")
    allowed = False
    if not search_allowed(email):
        st.warning("Ezzel a fiókkal nem indítható új keresés. A dashboard ettől még böngészhető.")
    elif (remaining := remaining_searches(email, refresh_quota)) is None:
        st.warning("A napi keresési keret most nem olvasható. Próbáld újra később.")
    else:
        st.markdown(f"**{remaining} / {daily_search_limit()}** keresés maradt ma")
        allowed = remaining > 0
        if not allowed:
            st.caption("A keret UTC szerint éjfélkor újraindul.")
    st.button("Kijelentkezés", icon=":material/logout:", width="stretch", on_click=st.logout)
    return allowed


def start_search() -> None:
    """A keresés gombjának callbackje: zárol, majd az adatbázisban lefoglalja a keretet.

    Amíg a `search_job` eredménye meg nem jelent, a további kattintás hatástalan. Újabb kattintáskor
    a Streamlit párhuzamos futást indít, a régit pedig a következő st-műveleténél állítja le. Ezért
    a job saját zárat kap, és a zárolás után már csak magát a szótárat módosítjuk.
    """
    if "search_job" in st.session_state:
        return
    email = signed_in_email()
    query, mode, period = (st.session_state[f"research_{name}"] for name in ("query", "mode", "period"))
    job = {"lock": threading.Lock(), "status": "checking", "run_id": None, "messages": []}
    with job["lock"]:
        st.session_state["search_job"] = job
        if not search_allowed(email):
            job.update(status="done", messages=[("warning", "Új kereséshez jogosult Google-fiókkal jelentkezz be.")])
            return
        try:
            query = clean_query(query)
            backup()
            with closing(connect()) as conn:
                granted = use_search_quota(conn, email, query)
        except ValueError as error:
            job.update(status="done", messages=[("warning", f"A keresés nem indult el: {error}.")])
        except (OSError, sqlite3.Error) as error:
            log_error("A keresési keret nem ellenőrizhető", error)
            job.update(status="done", messages=[
                ("error", "A keresés nem indult el, mert a napi keret most nem ellenőrizhető.")])
        else:
            if granted:
                job.update(status="queued", query=query, mode=mode, days=PERIODS[period])
            else:
                job.update(status="done", messages=[
                    ("warning", "A mai keresési kereted elfogyott. UTC szerint éjfélkor újraindul.")])


def run_search(job: dict) -> None:
    """A lefoglalt keresés futtatása, vagy a már futó megvárása; az eredmény a job szótárba kerül."""
    with st.spinner("Keresés a Hacker Newsban és a Redditen…"), job["lock"]:
        if job["status"] == "done":  # közben egy párhuzamos futás elvégezte
            return
        if job["status"] != "queued":  # a zár szabad, de nincs eredmény: váratlan hiba történt
            job.update(status="done", messages=[("error", "A keresés megszakadt. Próbáld újra.")])
            return
        job["status"] = "running"
        try:
            result = research(job["query"], job["mode"], days=job["days"])
        except ValueError as error:
            messages = [("warning", f"A keresés nem indult el: {error}.")]
        except (OSError, sqlite3.Error) as error:
            log_error("A keresés eredménye nem menthető", error)
            messages = [("error", "A keresés eredménye nem menthető. A részletek a szerver naplójában vannak.")]
        else:
            if result.run_id is None:
                messages = [("info", "Nincs találat. Próbálj általánosabb témát vagy hosszabb időtávot.")]
            else:
                job["run_id"] = result.run_id
                messages = [("success", f"{result.new} új egyedi találat érkezett (összesen {result.found}).")]
            messages += [("warning", f"Forráshiba – {error}") for error in result.errors]
        job.update(status="done", messages=messages)


def show_research() -> None:
    """Új kutatás űrlapja. A szűrők még nem jöttek létre, ezért itt átállíthatók."""
    st.header("Új kutatás indítása")
    job = st.session_state.get("search_job")
    pending = job is not None and job["status"] != "done"
    allowed = show_account(refresh_quota=job is not None)
    with st.form("research"):
        st.selectbox("Mód", list(MODES), format_func=MODES.get, key="research_mode")
        st.text_input("Téma / Iparág", placeholder="pl. invoice automation", max_chars=MAX_QUERY_LENGTH,
                      key="research_query",
                      help="A források főleg angol nyelvűek, ezért angol kifejezéssel van több találat.")
        st.selectbox("Időtáv", list(PERIODS), index=1, key="research_period")
        st.form_submit_button("Keresés indítása", type="primary", width="stretch", key="research_submit",
                              disabled=pending or not allowed, on_click=start_search)
    if job is None:
        return
    if pending:
        run_search(job)
        st.rerun()  # a gomb újra elérhető lesz, és megjelenik az eredmény
    for level, text in job["messages"]:
        getattr(st, level)(text)
    if job["run_id"] is not None:
        st.session_state.update(run_filter=job["run_id"], type_filter=[], platform_filter=[],
                                status_filter=[], sort_order=SORT_PROMISING, search="")
    del st.session_state["search_job"]


def show_refresh(writable: bool) -> None:
    """Frissítőgomb és a legutóbbi frissítés eredménye."""
    # A callback az oldal újrafutása előtt lefut, így az már az új adatokat olvassa.
    st.button("Adatok frissítése", icon=":material/refresh:", width="stretch", on_click=refresh_data,
              disabled=not writable,
              help="Újraolvassa az adatbázist, és betölti a helyi mappa új kutatási fájljait, ha van ilyen. "
                   "Nem indít kutatást és AI-pontozást. "
                   "Jogosult Google-fiókkal használható.")
    if result := st.session_state.pop("refresh_result", None):
        success, output = result
        if success and not output:
            st.info("Az adatok újraolvasva az adatbázisból. Itt nincs betölthető helyi kutatási fájl.")
            return
        if success:
            st.success("Az adatok frissültek.")
        else:
            st.error("A frissítés nem sikerült.")
        with st.expander("Részletek", expanded=not success):
            st.code(output, language=None, wrap_lines=True)


def save_status(gap_id: int) -> None:
    """A kártyán választott státusz mentése."""
    if not can_write():
        return
    try:
        backup()
        with closing(connect()) as conn:
            store_status(conn, gap_id, st.session_state[f"status_{gap_id}"])
    except (OSError, sqlite3.Error) as error:
        log_error("A státusz mentése nem sikerült", error)
        st.session_state["status_error"] = True


def local_time(timestamp: str) -> str:
    """Az adatbázis UTC ideje helyi idő szerint."""
    return datetime.fromisoformat(timestamp).astimezone().strftime("%Y-%m-%d %H:%M")


def filter_data(
    data: pd.DataFrame, types: list[str], platforms: list[str], statuses: list[str], query: str
) -> pd.DataFrame:
    """Szűr; az üres választás azt jelenti, hogy nincs szűrés."""
    if types:
        data = data[data["tipus"].isin(types)]
    if platforms:
        data = data[data["platform"].isin(platforms)]
    if statuses:
        data = data[data["statusz"].isin(statuses)]
    # Minden beírt szónak szerepelnie kell a sorban, bármelyik szöveges oszlopban.
    text = data["problema"]
    for column in ["leiras", "forras", "celcsoport", "otlet", "tanulsag", "iparag", "lehetoseg"]:
        text = text + " " + data[column]
    text = text.str.casefold()
    for word in query.casefold().split():
        mask = text.str.contains(word, regex=False)
        data, text = data[mask], text[mask]
    return data


def sort_data(data: pd.DataFrame, order: str) -> pd.DataFrame:
    """Rendezés; egyezésnél az adatbázis fontossági sorrendje marad."""
    if order == SORT_PROMISING:
        return data.sort_values("igeretesseg", ascending=False, kind="stable")
    if order == SORT_PAIN:
        return data.sort_values("fajdalom", ascending=False, na_position="last", kind="stable")
    if order == SORT_STATUS:
        rank = {"vizsgálom": 0, "új": 1, "elvetve": 2}
        return data.sort_values("statusz", key=lambda column: column.map(rank), kind="stable")
    # Dátum nélküli posztnál az első felbukkanás napja számít.
    date = data["datum"].where(data["datum"] != "", data["first_seen"].str[:10])
    return data.loc[date.sort_values(ascending=False, kind="stable").index]


def options(column: pd.Series) -> list[str]:
    return sorted(value for value in column.unique() if value)


def escape_markdown(text: str) -> str:
    """A posztok szövege sima szövegként jelenjen meg, ne formázásként."""
    return re.sub(r"([\\`*_{}\[\]()#+\-.!$~|<>:&])", r"\\\1", text)


def to_csv(data: pd.DataFrame) -> bytes:
    """Letölthető CSV; a képletnek látszó cellákat az Excel nem futtatja le."""
    data = data.drop(columns=HIDDEN_COLUMNS)
    text_columns = data.columns.drop(["fajdalom", "upvote", "hozzaszolas", "igeretesseg"])
    data[text_columns] = data[text_columns].map(clean)
    return data.to_csv(index=False).encode("utf-8-sig")


def show_activity(data: pd.DataFrame) -> None:
    """AI nélküli áttekintés minden szűrt találatról: fájdalomjelek és a posztok heti száma."""
    st.header("Fájdalomjelek és aktivitás (minden szűrt találat)")
    if data.empty:
        st.info("Nincs a szűrésnek megfelelő találat.")
        return
    st.caption(f"{len(data)} találat alapján, AI nélkül. A „Találat típusa” szűrő itt nem számít.")
    signals = data.loc[data["jelek"] != "", "jelek"].str.split(", ").explode().value_counts()
    dates = pd.to_datetime(data["datum"], format="%Y-%m-%d", errors="coerce").dropna()
    left, right = st.columns(2)
    left.subheader("Fájdalomjelek a szövegben")
    if signals.empty:
        left.caption("A találatok szövegében nincs ismert fájdalomjel.")
    else:
        counts = signals.rename_axis("Jel").reset_index(name="Találat")
        left.bar_chart(
            counts, x="Jel", y="Találat", x_label="", y_label="Találatok száma", horizontal=True,
            sort="-Találat", color=CHART_COLOR, height=80 + 40 * len(counts),
            alt="Találatok száma fájdalomjelenként",
        )
    right.subheader("Posztok hetente")
    if dates.empty:
        right.caption("A találatoknak nincs ismert dátuma.")
    else:
        # A hét hétfővel kezdődik; a kimaradt hetek nullával szerepelnek.
        weeks = (dates - pd.to_timedelta(dates.dt.day_of_week, unit="D")).value_counts()
        weeks = weeks.reindex(pd.date_range(weeks.index.min(), weeks.index.max(), freq="7D"), fill_value=0)
        right.bar_chart(
            pd.DataFrame({"Hét": weeks.index.strftime("%Y-%m-%d"), "Poszt": weeks.to_numpy()}),
            x="Hét", y="Poszt", x_label="A hét kezdete", y_label="Posztok száma",
            color=CHART_COLOR, height=300, alt="Posztok száma hetente",
        )
        if missing := len(data) - len(dates):
            right.caption(f"{missing} találatnak nincs dátuma, ezek itt nem szerepelnek.")


def show_distribution(data: pd.DataFrame, any_scored: bool) -> None:
    """Az AI-pontozott találatok iparág és típus szerinti eloszlása."""
    scored = data[data["lehetoseg"] != ""]
    st.header("Iparágak és lehetőségek")
    if scored.empty:
        if any_scored:
            st.info("A szűrésnek megfelelő találatok között nincs AI-pontozott.")
        else:
            manual = int((data["otlet"] != "").sum())
            st.info(
                "Még nincs AI-pontozás, ezért csak a lenti, kulcsszavas áttekintés látható. "
                f"Kézi elemzés a szűrt találatok közül {manual} darabhoz van."
            )
        return
    st.caption(f"{len(scored)} pontozott találat a szűrésnek megfelelő {len(data)} közül")
    for area, column, title in zip(st.columns(2), ["iparag", "lehetoseg"], ["Iparág", "Lehetőség típusa"]):
        counts = scored[column].value_counts().rename_axis(title).reset_index(name="Találat")
        area.subheader(title)
        area.bar_chart(
            counts, x=title, y="Találat", x_label="", y_label="Találatok száma",
            horizontal=True, sort="-Találat", color=CHART_COLOR, height=80 + 40 * len(counts),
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


def show_card(row: dict, writable: bool) -> None:
    """Egy találat kártyája; a státusz csak írási joggal módosítható."""
    with st.container(border=True):
        st.markdown(f"#### {escape_markdown(row['problema'])}")
        details = [row["platform"], row["forras"], row["datum"]]
        st.caption(escape_markdown(" · ".join(value for value in details if value)))
        if row["lehetoseg"]:
            show_score(row)
        elif row["tipus"] == RAW_TYPE:
            with st.container(horizontal=True):
                st.badge(f"Ígéretesség: {row['igeretesseg']}/100", color="blue")
                for signal in filter(None, row["jelek"].split(", ")):
                    st.badge(signal, color="gray")
            activity = [(row["upvote"], "pont"), (row["hozzaszolas"], "hozzászólás")]
            st.caption(" · ".join(f"{count} {label}" for count, label in activity if not pd.isna(count)))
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
        # Mindig az adatbázis értéke látszik, sikertelen mentés után is.
        key = f"status_{row['id']}"
        st.session_state[key] = row["statusz"]
        st.radio("Státusz", STATUSES, key=key, horizontal=True, on_change=save_status, args=(row["id"],),
                 disabled=not writable)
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

# Az adatok betöltése előtt, hogy hiányzó vagy üres adatbázisnál is elérhető legyen.
writable = can_write()
with st.sidebar:
    show_research()
    show_refresh(writable)
    filters = st.container()  # a szűrők helye, hogy a link adatbázis nélkül is az oldalsáv végén legyen
    st.caption(f"[Privacy Policy]({PRIVACY_URL})")
if st.session_state.pop("status_error", None):
    st.error("A státusz mentése nem sikerült. A részletek a szerver naplójában vannak.")

df, runs, sightings = load_data()
if df.empty:
    st.info("Az adatbázis még nem tartalmaz találatot. Futtasd előbb: `python3 parse_gaps.py`")
    st.stop()

# A mutatók a teljes adatbázisra vonatkoznak, a szűrők csak a lenti listákra.
total, summarized, run_count, updated = st.columns(4)
total.metric("Összes egyedi találat", len(df))
summarized.metric("Összefoglalt problémák", int((df["tipus"] == SUMMARY_TYPE).sum()))
run_count.metric("Kutatások (futások)", len(runs))
updated.metric("Legutóbbi frissítés", local_time(runs["started_at"].max())[:10] if len(runs) else "–")

with filters:
    st.header("Szűrők")
    run_labels = {
        run["id"]: f"{local_time(run['started_at'])} · {run['topic']} ({run['talalat']} találat)"
        for run in runs.to_dict("records")
    }
    selected_run = st.selectbox(
        "Kutatás / Futás", [None, *run_labels], format_func=lambda run: run_labels.get(run, "Mind"),
        key="run_filter",
    )
    types = options(df["tipus"])
    st.session_state.setdefault("type_filter", [SUMMARY_TYPE] if SUMMARY_TYPE in types else [])
    selected_types = st.multiselect(
        "Találat típusa",
        types,
        placeholder="Mind",
        key="type_filter",
    )
    selected_platforms = st.multiselect(
        "Platform", options(df["platform"]), placeholder="Mind", key="platform_filter"
    )
    selected_statuses = st.multiselect("Státusz", STATUSES, placeholder="Mind", key="status_filter")
    sort_order = st.selectbox(
        "Rendezés", [SORT_NEWEST, SORT_PROMISING, SORT_PAIN, SORT_STATUS], key="sort_order",
        help="Legfrissebb: a poszt dátuma, ennek hiányában az első felbukkanás napja szerint. "
             "Legígéretesebb: fájdalomjelek és aktivitás alapján, AI nélkül.",
    )
    search = st.text_input("Keresés", placeholder="pl. számla, admin, scheduling", key="search")

# A nyers szekció a típusszűrőtől függetlenül mindig elérhető marad az oldal alján.
in_run = df
if selected_run is not None:
    in_run = df[df["id"].isin(sightings.loc[sightings["run_id"] == selected_run, "gap_id"])]
matching = filter_data(in_run, [], selected_platforms, selected_statuses, search)
matching = sort_data(matching, sort_order)
filtered = filter_data(matching, selected_types, [], [], "")
summaries = matching[matching["tipus"] == SUMMARY_TYPE]
raw = matching[matching["tipus"] == RAW_TYPE]

show_distribution(matching, any_scored=bool((df["lehetoseg"] != "").any()))
show_activity(matching)

# Az élő kutatás csak nyers találatot ad, ilyenkor az üres összefoglaló szekció kimarad.
if (not selected_types and not (summaries.empty and len(raw))) or SUMMARY_TYPE in selected_types:
    st.header("Top fájdalompontok és üzleti tanulságok")
    if summaries.empty:
        st.info("Nincs a szűrésnek megfelelő összefoglalt probléma.")
    for card in summaries.to_dict("records"):
        show_card(card, writable)

if (not selected_types or RAW_TYPE in selected_types) and len(raw):
    st.header("Legígéretesebb nyers találatok")
    # Az elvetettek csak akkor látszanak, ha a státuszszűrő kifejezetten kéri őket.
    kept = raw if selected_statuses else raw[raw["statusz"] != "elvetve"]
    promising = sort_data(kept, SORT_PROMISING).head(RAW_CARDS)
    st.caption(
        f"{len(promising)} a szűrésnek megfelelő {len(raw)} nyers találatból"
        f"{'' if selected_statuses else ', az elvetettek nélkül'}. "
        "A sorrend kulcsszavak és aktivitás alapján készült, AI nélkül, ezért csak kiindulópont."
    )
    for card in promising.to_dict("records"):
        show_card(card, writable)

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
            raw.drop(columns=[*HIDDEN_COLUMNS, "tipus", *BUSINESS_COLUMNS, "versenytars"]),
            hide_index=True,
            column_config={
                "problema": st.column_config.TextColumn("Poszt címe", width="large"),
                "leiras": st.column_config.TextColumn("Leírás", width="medium"),
                "platform": "Platform",
                "forras": "Forrás",
                "datum": "Dátum",
                "statusz": "Státusz",
                "upvote": "Pont",
                "hozzaszolas": "Hozzászólás",
                "igeretesseg": st.column_config.NumberColumn("Ígéretesség (0–100)"),
                "jelek": "Fájdalomjelek",
                "iparag": "Iparág",
                "lehetoseg": "Lehetőség típusa",
                "fajdalom": st.column_config.NumberColumn("Fájdalom (1–5)"),
                "idezet": "Idézet",
                "link": st.column_config.LinkColumn("Link", display_text="Megnyitás"),
            },
        )
