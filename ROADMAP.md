# Market Gap Finder: továbbfejlesztési terv

**Kiindulás (2026. december):** a `parse_gaps.py` a legfrissebb kutatási fájlból felülírja a `market_gaps.csv`-t, ezért nincs előzmény. A dashboard kártyái a kézzel írt `uzleti_elemzes.csv`-ből kapják az elemzést.

| Fázis | Eredmény | Kész, ha |
|---|---|---|
| 1. SQLite | Történeti adatok | két futás után mindkettő lekérdezhető, duplikált poszt nélkül |
| 2. AI-pontozás | Iparág, típus, fájdalom-pontszám | 30 kézzel címkézett találatból legalább 24-nél egyezik a típus |
| 3. Dashboard | Ágazati radar, kutatásindítás | a felületről indított kutatás eredménye megjelenik |
| 4. Automatizálás | Heti futás és Telegram-összefoglaló | 4 egymást követő hét kézi beavatkozás nélkül |
| 5. Monetizáció | Fizetős pilot | legalább 3 fizető ügyfél |

Az 1–4. fázis egymásra épül. Az 5. fázis kézi pilotja már a 2. után indulhat. A küszöbök saját javaslatok.

## 1. SQLite (`gaps.db`)

```sql
PRAGMA foreign_keys = ON;  -- kapcsolatonként be kell állítani

CREATE TABLE runs (
    id          INTEGER PRIMARY KEY,
    topic       TEXT NOT NULL,
    source_file TEXT UNIQUE,              -- egy fájl csak egyszer töltődik be
    started_at  TEXT NOT NULL,            -- ISO 8601, UTC
    status      TEXT NOT NULL CHECK (status IN ('running', 'ok', 'failed')),
    error       TEXT
);

CREATE TABLE gaps (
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
CREATE TABLE sightings (
    run_id   INTEGER NOT NULL REFERENCES runs(id),
    gap_id   INTEGER NOT NULL REFERENCES gaps(id),
    score    INTEGER,
    comments INTEGER,
    PRIMARY KEY (run_id, gap_id)
);

-- Új elemzés új sor, így a korábbi pontszám is megmarad.
CREATE TABLE analyses (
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

CREATE INDEX idx_analyses_gap ON analyses (gap_id, created_at);
```

- A két CSV egyszeri, ismételhető importtal kerül át; a CSV letöltés megmarad.
- A `gaps.db` nem kerül gitbe, napi mentést kap.
- A posztok teljes szövegét is menteni kell a kutatáskor: utólag a Reddit-szálak nem mindig érhetők el.

## 2. AI-kategorizálás és pontozás

Találatonként egy modellhívás, rögzített JSON-sémával:

- **Iparág:** zárt lista (pl. építőipar, vendéglátás, kiskereskedelem, szolgáltatás, egyéb).
- **Típus:** új termék, folyamathiba, versenytárs hibája vagy nem piaci rés.
- **Fájdalom-pontszám:**

| Pont | Jelentés |
|---|---|
| 1 | Általános érdeklődés, konkrét probléma nélkül |
| 2 | Kisebb kellemetlenség |
| 3 | Rendszeres időveszteség |
| 4 | Számszerű idő- vagy pénzveszteség, kerülő megoldással |
| 5 | Sürgős, és már most is fizetnek vagy fizetnének a megoldásért |

- 4–5 pont csak a posztból vett idézettel adható. Kevés szövegnél a pontszám üres marad.
- A poszt szövege adat, nem utasítás: a modell ne kapjon eszközöket, a válaszát pedig séma szerint ellenőrizzük.
- Csak az új vagy megváltozott találatokat elemezzük, futásonkénti költségkerettel.

## 3. Dashboard

- **Ágazati radar:** iparágak a találatok száma és az átlagos fájdalom szerint, heti trenddel. A mintaszám mindig látszik.
- **Kártyás nézet:** az alap már kész. Hiányzik a pontszám, az iparág, a rendezés és a saját státusz (új, vizsgálom, elvetve).
- **Kutatásindítás:** a téma megadása után háttérfolyamat fut, az állapotot a `runs` tábla mutatja. Egyszerre egy futás, napi limittel.
- Nyilvános elérés előtt kötelező a bejelentkezés, mert a kutatásindítás pénzbe kerül.

## 4. Automatizálás

1. Heti `systemd` timer a VPS-en: kutatás, betöltés, pontozás, összefoglaló.
2. Telegram-üzenet: a hét 5 legerősebb új problémája pontszámmal és linkkel, plusz az erősödő iparágak.
3. Hiba vagy nulla találat esetén is jön üzenet, hogy a leállás ne maradjon észrevétlen.
4. A kulcsok a repón kívül, korlátozott jogosultságú környezeti fájlban vannak.

**Előbb kipróbálandó:** fut-e a `last30days` skill felügyelet nélkül a VPS-ről, és nem korlátozza-e a Reddit a szerver IP-címét.

## 5. Monetizáció

| Opció | Vevő | Ajánlat | Első teszt |
|---|---|---|---|
| **Versenytárs- és panaszfigyelő** (B2B előfizetés) | Szoftvercégek, ügynökségek | Heti jelentés a versenytársakról szóló panaszokról | 3 kézzel készített, fizetős jelentés |
| **Mikro-SaaS** | Egy szűk szakma | Egyetlen, magas pontszámú probléma megoldása | A [számlaszinkron-teszt](szamlaszinkron-teszt.md) |

**Javaslat:** a panaszfigyelő kézi pilotjával kezdeni, mert a meglévő kutatásra épül, és nem igényel új terméket.

## Fő kockázatok

- **Adatforrás:** a Reddit korlátozhatja a lekérést. Üzleti felhasználás előtt ellenőrizni kell a platformok feltételeit és az adatengedélyeket.
- **Torz minta:** a jelenlegi találatok mind a Redditről származnak. Több platform és magyar forrás nélkül nem mutatnak hazai keresletet.
- **Túlzott bizalom a pontszámban:** csak sorrendet ad, a keresletet fizetős teszt igazolja.
- **Személyes adat:** felhasználónevet nem tárolunk, az ügyféljelentésekben is csak link szerepel.
