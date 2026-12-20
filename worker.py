"""Cloudflare Worker: scheduled()-ajo hakee reittien lentohinnat ja tallentaa luonnokset D1:een.

Ajastus on wrangler.jsonc-tiedoston triggers.crons-kohdassa.
Kasin testaus paikallisesti:

    npx wrangler d1 migrations apply lennot --local
    npx wrangler dev --test-scheduled
    curl "http://localhost:8787/cdn-cgi/handler/scheduled"
"""
import asyncio
import json
import traceback
from urllib.parse import urlencode

from workers import WorkerEntrypoint, fetch

import hae_lennot

GOOGLE_FLIGHTS = "https://www.google.com/travel/flights"
YRITYKSET = 3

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
LUONNOS_SQL = (
    "INSERT INTO drafts (route_id, status, origin, destination, depart_date, return_date, "
    "currency, cheapest_price, result_count, result_json) "
    "VALUES (?, 'draft', ?, ?, ?, NULLIF(?, ''), ?, NULLIF(?, ''), ?, ?)"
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


async def hae_reitti(rivi: dict) -> list[dict]:
    """Hae yhden reitin hinnat Google Flightsista (async-fetch workerissa)."""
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

    for yritys in range(YRITYKSET):
        vastaus = await fetch(url, headers=HAKU_OTSIKOT)
        html = await vastaus.text()
        if vastaus.status == 200:
            try:
                return hae_lennot.parsii(
                    html,
                    rivi["currency"],
                    rivi["language"],
                    not rivi["return_date"],
                )
            except RuntimeError as e:
                print(f"Haku {rivi['origin']}-{rivi['destination']} epaonnistui: {e}")
        if yritys < YRITYKSET - 1:
            await asyncio.sleep(5 * (yritys + 1))

    raise RuntimeError(
        "Google ei palauttanut hakutuloksia (consent-sivu, esto tai sivun rakenne muuttui)."
    )


async def tallenna_luonnos(db, rivi: dict, lennot: list[dict]) -> None:
    """Tallenna hakutulos luonnoksena (status='draft') D1:een."""
    halvin = min((x["hinta"] for x in lennot), default=None)
    arvot = (
        rivi["id"],
        rivi["origin"],
        rivi["destination"],
        rivi["depart_date"],
        rivi["return_date"] or "",
        rivi["currency"],
        halvin if halvin is not None else "",
        len(lennot),
        json.dumps(lennot, ensure_ascii=False),
    )
    await db.prepare(LUONNOS_SQL).bind(*arvot).run()


class Default(WorkerEntrypoint):
    async def scheduled(self, controller, env, ctx):
        # All four parameters (self, controller, env, ctx) are required.
        db = env.DB if env is not None else self.env.DB
        tulos = await db.prepare(REITTI_SQL).all()
        reitit = _rivit(tulos)
        print(f"Cron {getattr(controller, 'cron', '?')}: {len(reitit)} aktiivista reittia")

        for rivi in reitit:
            nimi = f"{rivi['origin']}-{rivi['destination']} {rivi['depart_date']}"
            try:
                lennot = await hae_reitti(rivi)
            except Exception as e:  # noqa: BLE001
                print(f"Reitti {nimi} epaonnistui: {e}\n{traceback.format_exc()}")
                continue

            await tallenna_luonnos(db, rivi, lennot)
            halvin = min((x["hinta"] for x in lennot), default=None)
            print(f"Reitti {nimi}: {len(lennot)} vaihtoehtoa, halvin {halvin} -> luonnos D1:een")
