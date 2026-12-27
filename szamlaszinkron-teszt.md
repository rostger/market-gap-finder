# Számlaszinkron: kéthetes piaci teszt (2027. január 4–15.)

**Ígéret:** „Minden reggel projektenként látod, mennyit számláztál és mennyit költöttél. Nem kell másolnod semmit.”

**Eldöntendő kérdés:** fizet-e legalább 3 magyar cég azért, hogy a számlái kézi másolás nélkül a meglévő projekttáblázatába kerüljenek?

## Kinek
3–15 fős, projektben dolgozó cég: belsőépítész, kivitelező, ügynökség, rendezvényszervező.
**Szűrő:** havi 20+ számla (ki + be), Excel vagy Google Táblázat, és valaki ma kézzel másol. Akinél nincs ilyen táblázat, az kiesik.

## Ajánlat
| | Ár (nettó) | Tartalom |
|---|---|---|
| Pilot | 29 000 Ft egyszeri, előre | 1 lezárt hónap feldolgozása + 2 hét napi frissítés. Pénzvisszafizetés, ha nem spórol időt. |
| Utána | 9 900 Ft/hó | Napi frissítés + hibalista a be nem sorolt számlákról |

Viszonyítás: a QlickCRM számlázós csomagja [11 900 Ft/fő/hó](https://appforge.hu/blog/legjobb-magyar-crm-rendszerek-2026).

## Hogyan működik a pilot (kód nélkül)
1. Az ügyfél havi exportot küld a számlázójából és a bejövő számláiról. Jelszót, API-kulcsot nem kérünk.
2. Minden projekt rövid kódot kap (pl. `KOVACS-KONYHA`), ez kerül a számla tételszövegébe vagy megjegyzésébe.
3. Mi soroljuk be és töltjük a táblázatot. Ami nem egyértelmű, hibalistára megy, nem találgatunk.
4. Mérjük: percek előtte/utána, automatikusan besorolható arány, hibás sorok.

## Ütemezés
| Nap | Feladat | Cél |
|---|---|---|
| 1–2. | 40 cég listája, mintatáblázat kitalált adatokkal | 40 név |
| 3–6. | Megkeresés: ismerősök, könyvelők, telefon, LinkedIn | 10 beszélgetés |
| 4–8. | 20 perces beszélgetés, a végén ajánlat | 3 kifizetett pilot |
| 6–10. | Pilotok kézi futtatása, mérés, döntés | 3 mért eredmény |

**Beszélgetés 5 kérdése:** Mutasd meg, hol látod egy projekt eredményét! · Ki viszi be a számlákat, mikor csinálta utoljára, meddig tartott? · Mi csúszott el emiatt legutóbb? · Mit próbáltál már rá? · Ha jövő héttől magától menne 29 000 Ft-ért, elindítanád?

**Megkereső szöveg:** „Szia [név]! Projektes cégeknek segítek, hogy a ki- és bejövő számlák maguktól a projekttáblázatba kerüljenek. Nálatok ezt most kézzel viszi valaki? Ha igen, 20 percben megmutatnám egy mintán.”

## Döntés január 15-én
| Eredmény | Lépés |
|---|---|
| 3+ fizetett pilot, **és** legalább 2 kéri a havidíjast, **és** 80%+ automatikusan besorolható | Automatizálás megépítése |
| 1–2 fizetett pilot, vagy 80% alatti besorolás | Még egy kör egyetlen szakmára szűkítve |
| 0 fizetett pilot 10 beszélgetésből | Leállítás |

„Érdekes, szólj, ha kész” = nem.

**Keret:** kb. 30–60 ezer Ft és 40–50 munkaóra.

## Amit a technikáról már tudunk
- **Számlázz.hu:** a Számla Agent [külön díjas és nem küld webhookot](https://lorz.hu/integraciok/szamlazz-hu-integracio); havi [2 690 Ft-tól, 51 bizonylattól 9 990 Ft + áfa](https://www.kidologic.hu/szamlazz-hu-api).
- **Billingo:** az API külön előfizetés, [2 390 Ft-tól, 51 bizonylattól 5 990 Ft + áfa/hó](https://www.billingo.hu/rest-api-3-0).
- **NAV Online Számla:** [a ki- és bejövő számlák is lekérdezhetők](https://www.goldenleaftech.hu/blog/nav-online-szamla-adatok-elemzese-cash-flow-elorejelzes), számlázótól függetlenül. **Automatizáláskor ezzel kezdenénk**, mert az ügyfélnek nem kell API-csomagot vennie.
- **Még ellenőrizendő:** átmegy-e a projektkód a NAV-adatba; a kifizetettség várhatóan nem, azt a számlázóból vagy a bankból kell pótolni.

## Kockázatok
- **Van versenytárs:** a [CégemOne](https://cegemone.hu) projektből állít ki számlát. A mi különbségünk: marad a saját táblázat, és a bejövő költség is látszik.
- **A bejövő számlán nincs projektkód**, mert azt a szállító írja. Valószínűleg ez a legnehezebb rész, ezért a pilotban külön mérjük.
- **Jog:** a számlákon személyes adat is lehet, ezért pilot előtt adatfeldolgozói megállapodás kell. Hideg e-mailt egyéni vállalkozónak előzetes hozzájárulás nélkül ne küldj; ezt jogásszal érdemes egyeztetni.

---
*Az árak, küszöbök és a keret saját becslések. A kiinduló igény egyetlen külföldi [Reddit-poszt](https://www.reddit.com/r/AiAutomations/comments/1y6uxtr/which_tasks_are_worth_automating_for_a_5_person/); magyar keresletre még nincs bizonyíték, ezt méri a teszt. Forrásárak: 2026. október–december.*
