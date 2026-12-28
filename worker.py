"""Cloudflare Worker: scheduled()-ajo hakee reittien lentohinnat ja tallentaa luonnokset D1:een.

Ajastus on wrangler.jsonc-tiedoston triggers.crons-kohdassa.
Kasin testaus paikallisesti:

    npx wrangler@4 d1 migrations apply lennot --local
    npx wrangler@4 dev --test-scheduled
    curl "http://127.0.0.1:8787/cdn-cgi/handler/scheduled?cron=0+6+*+*+*"
"""
import asyncio
import json
import traceback
from urllib.parse import urlencode

from workers import WorkerEntrypoint, fetch

import hae_lennot
from hae_lennot import (
    EstoVirhe,
    HakuVirhe,
    RakenneVirhe,
    RateLimitVirhe,
    SyoteVirhe,
    TyhjaKuoriVirhe,
    VarmistusVirhe,
)

GOOGLE_FLIGHTS = "https://www.google.com/travel/flights"
YRITYKSET = 3

# Tahdistus: tauko perakkainsten reittihaojen valiin (sekunteina).
TAHDISTUS_SEK = 12
# Pidemmat tauot uusintayritysten valiin, jos Google estaa tai rajoittaa.
TAUKO_ESTO_SEK = 30
TAUKO_RATE_LIMIT_SEK = 60

# Google nayttaa consent-sivun ilman evasteita; samat kuin hae_lennot.py:ssa.
COOKIE_OTSIKKO = "; ".join(f"{k}={v}" for k, v in hae_lennot.CONSENT_COOKIES.items())
HAKU_OTSIKOT = {
    "Cookie": COOKIE_OTSIKKO,
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "fi-FI,fi;q=0.9,en;q=0.8",
}

REITTI_SQL = (
    "SELECT id, origin, destination, depart_date, return_date, currency, language, "
    "max_stops, adults, cabin FROM routes WHERE active = 1 ORDER BY id"
)
TALLENNA_SQL = (
    "INSERT INTO drafts (route_id, status, origin, destination, depart_date, return_date, "
    "currency, cheapest_price, result_count, result_json) "
    "VALUES (?, ?, ?, ?, ?, NULLIF(?, ''), ?, NULLIF(?, ''), ?, ?)"
)
REITTI_KENTAT = (
    "id",
    "origin",
    "destination",
    "depart_date",
    "return_date",
    "currency",
    "language",
    "max_stops",
    "adults",
    "cabin",
)


def _to_py(arvo):
    """Muunna JavaScript-arvo Python-olioiksi (Pyodide JsProxy)."""
    if hasattr(arvo, "to_py"):
        return arvo.to_py()
    return arvo


def _arvo(arvo):
    """Muunna yksittainen D1-kentta: JS null/undefined -> None, luvut -> int."""
    if arvo is None:
        return None
    if hasattr(arvo, "to_py"):
        try:
            arvo = arvo.to_py()
        except Exception:  # noqa: BLE001
            pass
    if arvo is None or type(arvo).__name__ in ("JsNull", "JsUndefined"):
        return None
    if isinstance(arvo, bool):
        return int(arvo)
    if isinstance(arvo, float) and arvo.is_integer():
        return int(arvo)
    if isinstance(arvo, (str, int, float)):
        return arvo
    return str(arvo)


def _rivit(tulos) -> list[dict]:
    rivit = _to_py(tulos.results)
    sanat = []
    for rivi in rivit:
        rivi = _to_py(rivi)
        if not isinstance(rivi, dict):
            rivi = {k: _to_py(getattr(rivi, k, None)) for k in REITTI_KENTAT}
        sanat.append({k: _arvo(rivi.get(k)) for k in REITTI_KENTAT})
    return sanat


def _tauko(virhe: Exception, yritys: int) -> int:
    """Kuinka kauan odotetaan ennen seuraavaa yritysta (sekunteina)."""
    if isinstance(virhe, (VarmistusVirhe, TyhjaKuoriVirhe)):
        # FLI-repon tapaan varmistussivun tai tyhjan kuoren jalkeen tuoreilla
        # evasteilla pian uudelleen. Workerin fetch ei tallenna evasteita,
        # joten jokainen yritys lahtee vain consent-evasteilla.
        return 1 if yritys == 0 else 2
    if isinstance(virhe, RateLimitVirhe):
        return TAUKO_RATE_LIMIT_SEK
    if isinstance(virhe, EstoVirhe):
        return TAUKO_ESTO_SEK
    return 5 * (yritys + 1)


def _vaihe_virhe(lahde: str, virhe: Exception) -> dict:
    return {
        "lahde": lahde,
        "koodi": getattr(virhe, "koodi", "tuntematon"),
        "viesti": str(virhe),
    }


def _vaihe_tyhja(lahde: str) -> dict:
    return {"lahde": lahde, "tulos": 0}


async def hae_reitti(rivi: dict) -> list[dict]:
    """Hae yhden reitin hinnat Google Flightsista (async-fetch workerissa).

    Nostaa tyypitetyn virheen: RateLimitVirhe, EstoVirhe, RakenneVirhe tai
    tuntematon poikkeus verkkoyhteydesta.
    """
    params = hae_lennot.rakenna_params(
        lahto=rivi["origin"],
        kohde=rivi["destination"],
        pvm=rivi["depart_date"],
        paluu=rivi["return_date"],
        valuutta=rivi["currency"],
        kieli=rivi["language"],
        max_stops=rivi["max_stops"],
        aikuisia=rivi["adults"],
        luotto=rivi["cabin"],
    )
    url = GOOGLE_FLIGHTS + "?" + urlencode(params)
    nimi = f"{rivi['origin']}-{rivi['destination']}"

    viimeisin: Exception | None = None
    for yritys in range(YRITYKSET):
        try:
            vastaus = await fetch(url, headers=HAKU_OTSIKOT)
            html = await vastaus.text()
        except Exception as e:  # noqa: BLE001
            viimeisin = e
            print(f"Haku {nimi}: verkkoyhteysvirhe: {e}")
        else:
            if vastaus.status == 429:
                viimeisin = RateLimitVirhe("Google rajoitti pyyntoja (HTTP 429).")
            elif vastaus.status in (401, 403, 451):
                viimeisin = EstoVirhe(
                    f"Google esti pyynnon (HTTP {vastaus.status})."
                )
            elif vastaus.status != 200:
                viimeisin = RakenneVirhe(
                    f"Google palautti odottamattoman vastauksen (HTTP {vastaus.status})."
                )
            else:
                try:
                    tulos = hae_lennot.parsii(
                        html,
                        rivi["currency"],
                        rivi["language"],
                        not rivi["return_date"],
                        rivi["adults"],
                        rivi["cabin"],
                        lahto=rivi["origin"],
                        kohde=rivi["destination"],
                    )
                except HakuVirhe as e:
                    viimeisin = e
                except Exception as e:  # noqa: BLE001
                    viimeisin = RakenneVirhe(
                        f"Google-vastauksen jäsennys epäonnistui: {e}"
                    )
                else:
                    if tulos:
                        return tulos
                    viimeisin = RakenneVirhe("Google ei palauttanut hakutuloksia.")
            print(
                f"Haku {nimi} yritys {yritys + 1}/{YRITYKSET} epaonnistui "
                f"({getattr(viimeisin, 'koodi', 'tuntematon')}): {viimeisin}"
            )
            if isinstance(viimeisin, RakenneVirhe) and not isinstance(
                viimeisin, TyhjaKuoriVirhe
            ):
                break
        if yritys < YRITYKSET - 1:
            await asyncio.sleep(_tauko(viimeisin, yritys))

    vaiheet: list[dict] = []
    if viimeisin is not None:
        vaiheet.append(_vaihe_virhe("google", viimeisin))
        try:
            lennot = await hae_kiwi_worker(rivi)
        except Exception as kiwi_virhe:  # noqa: BLE001
            print(f"Haku {nimi}: Kiwi-varahaku epäonnistui: {kiwi_virhe}")
            vaiheet.append(_vaihe_virhe("kiwi", kiwi_virhe))
        else:
            if lennot:
                print(
                    f"Haku {nimi}: Google epäonnistui "
                    f"({getattr(viimeisin, 'koodi', 'tuntematon')}), "
                    f"Kiwi-varahaku palautti {len(lennot)} vaihtoehtoa"
                )
                return lennot
            print(f"Haku {nimi}: Kiwi-varahaku palautti 0 vaihtoehtoa")
            vaiheet.append(_vaihe_tyhja("kiwi"))
        try:
            lennot = await hae_ryanair_worker(rivi)
        except Exception as ryanair_virhe:  # noqa: BLE001
            print(f"Haku {nimi}: Ryanair-varahaku epäonnistui: {ryanair_virhe}")
            vaiheet.append(_vaihe_virhe("ryanair", ryanair_virhe))
        else:
            if lennot:
                print(
                    f"Haku {nimi}: Google ja Kiwi epäonnistuivat "
                    f"({getattr(viimeisin, 'koodi', 'tuntematon')}), "
                    f"Ryanair-varahaku palautti {len(lennot)} vaihtoehtoa"
                )
                return lennot
            print(f"Haku {nimi}: Ryanair-varahaku palautti 0 vaihtoehtoa")
            vaiheet.append(_vaihe_tyhja("ryanair"))

    if viimeisin is None:
        raise RakenneVirhe("Google ei palauttanut hakutuloksia.")
    try:
        viimeisin.vaiheet = vaiheet
    except AttributeError:
        pass
    raise viimeisin


async def hae_kiwi_worker(rivi: dict) -> list[dict]:
    """Hae yhden reitin hinnat Kiwi.comin julkisesta GraphQL-rajapinnasta."""
    if rivi["cabin"] != "economy":
        raise RakenneVirhe("Kiwi-varahaku tukee vain economy-luokkaa.")
    haku = hae_lennot.rakenna_kiwi_haku(
        lahto=rivi["origin"],
        kohde=rivi["destination"],
        pvm=rivi["depart_date"],
        paluu=rivi["return_date"],
        valuutta=rivi["currency"],
        max_stops=rivi["max_stops"],
        aikuisia=rivi["adults"],
    )
    url = f"{hae_lennot.KIWI_URL}?featureName={haku['feature']}"
    vastaus = await fetch(
        url,
        method="POST",
        headers=hae_lennot.KIWI_OTSIKOT,
        body=json.dumps({"query": haku["query"], "variables": haku["variables"]}),
    )
    teksti = await vastaus.text()
    if vastaus.status != 200:
        raise HakuVirhe(f"Kiwi-varahaku epäonnistui (HTTP {vastaus.status}).")
    return hae_lennot.parsii_kiwi(
        teksti,
        rivi["currency"],
        rivi["language"],
        not rivi["return_date"],
        rivi["adults"],
        rivi["cabin"],
    )


async def hae_ryanair_worker(rivi: dict) -> list[dict]:
    """Hae yhden reitin hinnat Ryanairin julkisesta farfnd-rajapinnasta."""
    if rivi["cabin"] != "economy":
        raise RakenneVirhe("Ryanair-varahaku tukee vain economy-luokkaa.")
    if rivi["return_date"]:
        raise RakenneVirhe("Ryanair-varahaku tukee vain yhdensuuntaisia lentoja.")
    if rivi["adults"] != 1:
        raise RakenneVirhe("Ryanair-varahaku tukee vain yhtä aikuista.")
    params = hae_lennot.rakenna_ryanair_haku(
        rivi["origin"], rivi["destination"], rivi["depart_date"], rivi["currency"]
    )
    url = hae_lennot.RYANAIR_URL + "?" + urlencode(params)
    vastaus = await fetch(url, headers=hae_lennot.RYANAIR_OTSIKOT)
    teksti = await vastaus.text()
    if vastaus.status == 429:
        raise RateLimitVirhe("Ryanair rajoitti pyyntoja (HTTP 429).")
    if vastaus.status != 200:
        raise HakuVirhe(f"Ryanair-varahaku epäonnistui (HTTP {vastaus.status}).")
    return hae_lennot.parsii_ryanair(teksti, rivi["currency"], rivi["language"], True)


def _julkaisukelpoiset(lennot: list[dict]) -> list[dict]:
    """Palauta vain julkaisukelpoiset tulokset."""
    return [
        x
        for x in lennot
        if isinstance(x, dict) and x.get("julkaisukelpoinen") is True
    ]


def _halvin_hinta(lennot: list[dict]):
    hinnat = [
        x["hinta"]
        for x in lennot
        if isinstance(x, dict)
        and isinstance(x.get("hinta"), (int, float))
        and not isinstance(x.get("hinta"), bool)
    ]
    return min(hinnat, default=None)


async def tallenna_luonnos(db, rivi: dict, lennot: list[dict]) -> None:
    """Tallenna hakutulos luonnoksena (status='draft') D1:een.

    cheapest_price ja result_count lasketaan vain julkaisukelpoisista
    tuloksista. Kaikki tulokset, myös julkaisukelvottomat, tallennetaan
    result_json-kenttaan.
    """
    kelvolliset = _julkaisukelpoiset(lennot)
    halvin = _halvin_hinta(kelvolliset)
    arvot = (
        rivi["id"],
        "draft",
        rivi["origin"],
        rivi["destination"],
        rivi["depart_date"],
        rivi["return_date"] or "",
        rivi["currency"],
        halvin if halvin is not None else "",
        len(kelvolliset),
        json.dumps(lennot, ensure_ascii=False),
    )
    await db.prepare(TALLENNA_SQL).bind(*arvot).run()


async def tallenna_virhe(db, rivi: dict, virhe: Exception) -> None:
    """Tallenna epaonnistunut haku D1:een: status on virheen koodi."""
    koodi = getattr(virhe, "koodi", "tuntematon")
    tiedot = {"virhe": koodi, "viesti": str(virhe)}
    vaiheet = getattr(virhe, "vaiheet", None)
    if vaiheet:
        tiedot["vaiheet"] = vaiheet
    arvot = (
        rivi["id"],
        koodi,
        rivi["origin"],
        rivi["destination"],
        rivi["depart_date"],
        rivi["return_date"] or "",
        rivi["currency"],
        "",
        0,
        json.dumps(tiedot, ensure_ascii=False),
    )
    await db.prepare(TALLENNA_SQL).bind(*arvot).run()


class Default(WorkerEntrypoint):
    async def scheduled(self, controller, env, ctx):
        # All four parameters (self, controller, env, ctx) are required.
        db = env.DB if env is not None else self.env.DB
        tulos = await db.prepare(REITTI_SQL).all()
        reitit = _rivit(tulos)
        print(f"Cron {getattr(controller, 'cron', '?')}: {len(reitit)} aktiivista reittia")

        for indeksi, rivi in enumerate(reitit):
            if indeksi > 0:
                await asyncio.sleep(TAHDISTUS_SEK)
            nimi = f"{rivi['origin']}-{rivi['destination']} {rivi['depart_date']}"
            try:
                lennot = await hae_reitti(rivi)
            except RateLimitVirhe as e:
                print(f"Reitti {nimi}: RATE LIMIT (Google rajoitti pyyntoja): {e}")
                await tallenna_virhe(db, rivi, e)
                continue
            except EstoVirhe as e:
                print(f"Reitti {nimi}: ESTO (Google esti pyynnon): {e}")
                await tallenna_virhe(db, rivi, e)
                continue
            except SyoteVirhe as e:
                print(f"Reitti {nimi}: virheellinen syote: {e}")
                await tallenna_virhe(db, rivi, e)
                continue
            except RakenneVirhe as e:
                print(f"Reitti {nimi}: RAKENNE (sivun rakenne muuttui tai ei tuloksia): {e}")
                await tallenna_virhe(db, rivi, e)
                continue
            except Exception as e:  # noqa: BLE001
                print(f"Reitti {nimi}: tuntematon virhe: {e}\n{traceback.format_exc()}")
                await tallenna_virhe(db, rivi, e)
                continue

            await tallenna_luonnos(db, rivi, lennot)
            kelvolliset = _julkaisukelpoiset(lennot)
            halvin = _halvin_hinta(kelvolliset)
            print(
                f"Reitti {nimi}: {len(lennot)} vaihtoehtoa "
                f"({len(kelvolliset)} julkaisukelpoista), halvin {halvin} "
                "-> luonnos D1:een"
            )
