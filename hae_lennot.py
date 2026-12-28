#!/usr/bin/env python3
"""Hae lentojen hinnat Google Flightsista ilman API-avainta.

Kaytto:
    python hae_lennot.py HEL BCN 2027-02-10 [--return PVM] [--json]

Google-haku on julkisen sivun parsintaa. Jos Google ei palauta tuloksia, haku
kokeilee Kiwi-, Ryanair- ja (komentorivilla) Playwright-varahakua.
"""
import argparse
import base64
import importlib.util
import json
import re
import sys
import time
from urllib.parse import urlencode

from tulokset import (
    _aika_pvm_sta,
    _jalkojen_kesto,
    _haettuaika,
    _kiwi_jalka,
    _lentojalka,
    _menopaluun_jako,
    _pvm_muoto,
    hinnan_ika_min,
    merkitse_julkaisukelpoisuus,
    parsii_kiwi,
    parsii_ryanair,
    utc_aikaleima,
)

# Google nayttaa consent-sivun ilman evasteita.
CONSENT_COOKIES = {
    "CONSENT": "YES+cb.20240101-00-p0.en+FX+000",
    "SOCS": "CAISNQgQEitib3FfaWRlbnRpdHlmcm9udGVuZHVpc2VydmVyXzIwMjMwODEwLjA4X3AxGgJlbiACGgYIgLC_pwY",
}

# Kiwi.comin julkinen GraphQL-rajapinta (ei API-avainta).
KIWI_URL = "https://api.skypicker.com/umbrella/v2/graphql"
KIWI_OTSIKOT = {
    "Content-Type": "application/json", "Accept": "application/json",
    "Origin": "https://www.kiwi.com", "Referer": "https://www.kiwi.com/",
}

# Ryanairin julkinen farfnd-hintarajapinta (ei API-avainta).
RYANAIR_URL = "https://www.ryanair.com/api/farfnd/v4/oneWayFares"
RYANAIR_OTSIKOT = {
    "Accept": "application/json",
    "Origin": "https://www.ryanair.com", "Referer": "https://www.ryanair.com/",
}

_KIWI_SEGMENTTI = """
code
duration
carrier { code name }
source { localTime station { code name } }
destination { localTime station { code name } }
"""

KIWI_HAKU_YHDEN = (
    """
query($search: SearchOnewayInput!, $filter: ItinerariesFilterInput,
$options: ItinerariesOptionsInput) {
onewayItineraries(search: $search, filter: $filter, options: $options) {
__typename
... on AppError { error: message }
... on Itineraries {
itineraries {
__typename
id
duration
price { amount }
... on ItineraryOneWay {
sector { sectorSegments { segment { %s } } }
}
}
}
}
"""
    % _KIWI_SEGMENTTI
)

KIWI_HAKU_MENOPALUU = (
    """
query($search: SearchReturnInput!, $filter: ItinerariesFilterInput,
$options: ItinerariesOptionsInput) {
returnItineraries(search: $search, filter: $filter, options: $options) {
__typename
... on AppError { error: message }
... on Itineraries {
itineraries {
__typename
id
duration
price { amount }
... on ItineraryReturn {
outbound { sectorSegments { segment { %s } } }
inbound { sectorSegments { segment { %s } } }
}
}
}
}
"""
    % (_KIWI_SEGMENTTI, _KIWI_SEGMENTTI)
)

class HakuVirhe(RuntimeError):
    """Haku epaonnistui. Alaluokat kertovat syyn."""

    koodi = "tuntematon"


class EstoVirhe(HakuVirhe):
    """Google esti pyynnon (esto-, captcha- tai consent-sivu, HTTP 401, 403 tai 451)."""

    koodi = "esto"


class RateLimitVirhe(HakuVirhe):
    """Google rajoitti pyyntoja (HTTP 429 tai liian monta hakua)."""

    koodi = "rate_limit"


class RakenneVirhe(HakuVirhe):
    """Google palautti sivun, jonka rakennetta ei tunnisteta (tai ei tuloksia)."""

    koodi = "rakenne"


class VarmistusVirhe(EstoVirhe):
    """Google palautti 'Verifying...'-varmistussivun (/sgsync)."""


class TyhjaKuoriVirhe(RakenneVirhe):
    """Google palautti tyhjän sovelluskuoren ilman lentorivejä."""


class SyoteVirhe(HakuVirhe):
    """Hakusyote on virheellinen (esim. vaara IATA-koodi tai paivamaara)."""

    koodi = "syote"


# Merkit, joista esto- tai consent-sivun tunnistaa.
_ESTON_MERKIT = (
    "unusual traffic",
    "systems have detected",
    "captcha",
    "/sorry/index",
    "consent.google",
    "before you continue to google",
)

# 'Verifying...'-sivun merkit. Evästeet tyhjennetään ja pyyntö yritetään uudelleen.
_VARMISTUKSEN_MERKIT = ("verifying...", "/sgsync")

SEAT_KOODIT = {"economy": 1, "premium-economy": 2, "business": 3, "first": 4}
TRIP_KOODIT = {"round-trip": 1, "one-way": 2, "multi-city": 3}
ADULT = 1
_MAKSIMI_UINT64 = (1 << 64) - 1

# Sama protobuf-muotoilu, jonka fast-flights 3.1.0 tuottaa (flights.proto).
_SCRIPT_HAKU = re.compile(
    r'<script\b[^>]*\bclass="[^"]*\bds:1\b[^"]*"[^>]*>(.*?)</script>',
    re.DOTALL,
)
_DATA_HAKU = re.compile(r"data:(.*?),\s*sideChannel", re.DOTALL)


def _varint(arvo: int) -> bytes:
    tulos = bytearray()
    while True:
        bitti = arvo & 0x7F
        arvo >>= 7
        if arvo:
            tulos.append(bitti | 0x80)
        else:
            tulos.append(bitti)
            return bytes(tulos)


def _pituus_kentta(numero: int, data: bytes) -> bytes:
    return _varint((numero << 3) | 2) + _varint(len(data)) + data


def _varint_kentta(numero: int, arvo: int) -> bytes:
    return _varint(numero << 3) + _varint(arvo)


def _flight_data(pvm: str, lahto: str, kohde: str, max_stops: int | None) -> bytes:
    data = _pituus_kentta(2, pvm.encode())
    if max_stops is not None:
        data += _varint_kentta(5, max_stops)
    data += _pituus_kentta(13, _pituus_kentta(2, lahto.encode()))
    data += _pituus_kentta(14, _pituus_kentta(2, kohde.encode()))
    return data


_IATA_KOODI = re.compile(r"^[A-Z]{3}$")
_PAIVAMAARA_KAAVA = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _tarkista_haku(
    lahto: str,
    kohde: str,
    pvm: str,
    paluu: str | None = None,
    max_stops: int | None = None,
    aikuisia: int = 1,
    luotto: str = "economy",
) -> tuple[str, str]:
    """Tarkista hakutiedot ennen verkkopyyntoja ja palauta siistityt kenttakoodit."""
    from datetime import date

    for nimi, arvo in (("Lähtökenttä", lahto), ("Kohdekenttä", kohde)):
        if not isinstance(arvo, str) or not _IATA_KOODI.fullmatch(arvo.strip().upper()):
            raise SyoteVirhe(f"{nimi} pitää olla kolmen kirjaimen IATA-koodi.")
    if pvm is None:
        raise SyoteVirhe("Lähtöpäivä pitää olla muodossa YYYY-MM-DD.")
    for nimi, arvo in (("Lähtöpäivä", pvm), ("Paluupäivä", paluu)):
        if arvo is None:
            continue
        if not isinstance(arvo, str) or not _PAIVAMAARA_KAAVA.fullmatch(arvo):
            raise SyoteVirhe(f"{nimi} pitää olla muodossa YYYY-MM-DD.")
        try:
            date.fromisoformat(arvo)
        except ValueError:
            raise SyoteVirhe(f"{nimi} ei ole kelvollinen päivämäärä.") from None
    if date.fromisoformat(pvm) < date.today():
        raise SyoteVirhe("Lähtöpäivä ei voi olla menneisyydessä.")
    if paluu is not None and paluu < pvm:
        raise SyoteVirhe("Paluupäivä ei voi olla ennen lähtöpäivää.")
    if not isinstance(luotto, str) or luotto not in SEAT_KOODIT:
        raise SyoteVirhe("Tuntematon matkustusluokka: " + str(luotto))
    if isinstance(aikuisia, bool) or not isinstance(aikuisia, int):
        raise SyoteVirhe("Aikuisten määrä pitää olla kokonaisluku.")
    if aikuisia < 1:
        raise SyoteVirhe("Aikuisia pitää olla vähintään 1.")
    if aikuisia > 9:
        raise SyoteVirhe("Aikuisia voi olla enintään 9.")
    if max_stops is not None:
        if isinstance(max_stops, bool) or not isinstance(max_stops, int):
            raise SyoteVirhe("Välilaskujen enimmäismäärä pitää olla kokonaisluku.")
        if max_stops < 0:
            raise SyoteVirhe("Välilaskujen enimmäismäärä ei voi olla negatiivinen.")
    lahto = lahto.strip().upper()
    kohde = kohde.strip().upper()
    if lahto == kohde:
        raise SyoteVirhe("Lähtö- ja kohdekenttä eivät voi olla samat.")
    return lahto, kohde


def rakenna_params(
    lahto: str,
    kohde: str,
    pvm: str,
    paluu: str | None = None,
    valuutta: str = "EUR",
    kieli: str = "fi",
    max_stops: int | None = None,
    aikuisia: int = 1,
    luotto: str = "economy",
) -> dict[str, str]:
    """Rakenna Google Flightsin hakuparametrit (tfs, hl, curr) ilman kirjastoja."""
    lahto, kohde = _tarkista_haku(
        lahto, kohde, pvm, paluu, max_stops, aikuisia, luotto
    )
    lennot = [
        _flight_data(pvm, lahto, kohde, max_stops),
    ]
    if paluu:
        lennot.append(_flight_data(paluu, kohde, lahto, max_stops))

    data = b"".join(_pituus_kentta(3, l) for l in lennot)
    # passengers (kentta 8) on pakattu toistuva enum; ADULT = 1.
    data += _pituus_kentta(8, _varint(ADULT) * aikuisia)
    data += _varint_kentta(9, SEAT_KOODIT[luotto])
    data += _varint_kentta(19, TRIP_KOODIT["round-trip" if paluu else "one-way"])

    return {
        "tfs": base64.b64encode(data).decode("utf-8"),
        "hl": kieli,
        "curr": valuutta,
    }


def _urlsafe_b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def rakenna_varauslinkki(
    lennot: list[dict],
    valuutta: str = "EUR",
    kieli: str = "fi",
    aikuisia: int = 1,
    luotto: str = "economy",
) -> str:
    """Rakenna Google Flightsin varauslinkki (tfs) yhdelle reititykselle.

    lennot: lista jalkoja, joilla on lahto, kohde, pvm, lentoyhtio ja lentonumero.
    """
    if not lennot:
        raise ValueError("lennot ei saa olla tyhja")

    jalat = b""
    for jalka in lennot:
        sisempi = (
            _pituus_kentta(1, str(jalka["lahto"]).encode())
            + _pituus_kentta(2, str(jalka["pvm"]).encode())
            + _pituus_kentta(3, str(jalka["kohde"]).encode())
            + _pituus_kentta(5, str(jalka["lentoyhtio"]).encode())
            + _pituus_kentta(6, str(jalka["lentonumero"]).encode())
        )
        jalat += _pituus_kentta(4, sisempi)

    eka = lennot[0]
    vika = lennot[-1]
    segmentti = (
        _pituus_kentta(2, str(eka["pvm"]).encode())
        + jalat
        + _pituus_kentta(
            13, _varint_kentta(1, 1) + _pituus_kentta(2, str(eka["lahto"]).encode())
        )
        + _pituus_kentta(
            14, _varint_kentta(1, 1) + _pituus_kentta(2, str(vika["kohde"]).encode())
        )
    )

    data = (
        _varint_kentta(1, 28)
        + _varint_kentta(2, 2)
        + _pituus_kentta(3, segmentti)
        + b"".join(_varint_kentta(8, ADULT) for _ in range(aikuisia))
        + _varint_kentta(9, SEAT_KOODIT[luotto])
        + _varint_kentta(14, 1)
        + _pituus_kentta(16, _varint_kentta(1, _MAKSIMI_UINT64))
        + _varint_kentta(19, 2)
    )
    query = urlencode({"tfs": _urlsafe_b64(data), "hl": kieli, "curr": valuutta})
    return "https://www.google.com/travel/flights/booking?" + query


def _parse_aika(arvo) -> tuple[int, int] | None:
    """Aika on [tunti, minuutti], jossa nolla voi puuttua kummasta kohdasta tahansa."""
    if not isinstance(arvo, (list, tuple)):
        return None
    täyte = [*arvo, None, None]
    tunti = 0 if täyte[0] is None else täyte[0]
    minuutti = 0 if täyte[1] is None else täyte[1]
    if (
        isinstance(tunti, bool)
        or isinstance(minuutti, bool)
        or not isinstance(tunti, int)
        or not isinstance(minuutti, int)
        or not (0 <= tunti <= 23 and 0 <= minuutti <= 59)
    ):
        return None
    return (tunti, minuutti)


def _syy_tyhjasta(html: str) -> HakuVirhe:
    """Paattele, miksi vastauksessa ei ole hakutuloksia (esto, rate limit tai rakenne)."""
    ala = html.lower()
    if any(m in ala for m in _VARMISTUKSEN_MERKIT):
        return VarmistusVirhe("Google palautti 'Verifying...'-varmistussivun.")
    if "too many requests" in ala or "quota exceeded" in ala:
        return RateLimitVirhe("Google rajoitti pyyntoja.")
    if "errorhasstatus: true" in ala:
        return RakenneVirhe("Google palautti virhetilan (errorHasStatus: true).")
    if _SCRIPT_HAKU.search(html) is not None:
        # Tyhjä sovelluskuori: tarkistetaan ennen esto-merkkejä.
        return TyhjaKuoriVirhe("Google palautti tyhjän sovelluskuoren ilman lentorivejä.")
    if any(m in ala for m in _ESTON_MERKIT):
        return EstoVirhe("Google palautti esto- tai consent-sivun.")
    return RakenneVirhe("Google palautti sivun ilman hakutuloksia. Uusi selainversio voi ladata tulokset vasta selaimessa, tai sivun rakenne muuttui.")


def parsii(
    html: str,
    valuutta: str = "EUR",
    kieli: str = "fi",
    yhdensuunta: bool = True,
    aikuisia: int = 1,
    luotto: str = "economy",
    *,
    lahto: str | None = None,
    kohde: str | None = None,
    haettu: str | None = None,
) -> list[dict]:
    """Poimi hinnat Google Flightsin HTML-vastauksen ds:1-scriptistä (JSON).

    Lisää jokaiseen vaihtoehtoon:
      - lennot: lentonumerot, esim. ["BT 123", "BT 456"]
      - varauslinkki: suora linkki varaussivulle (vain yhdensuuntaiselle haulle)
      - lahde, haettu, hinnan_ika_min, omatoimivaihto
      - osat: jokaisen jalan kentät ja ajat erikseen
      - menopaluu: meno- ja paluuosat erikseen (vain menopaluulle)
      - julkaisukelpoinen ja puutteet

    Nostaa tyypitetyn virheen: EstoVirhe, RateLimitVirhe tai RakenneVirhe.
    """
    haettu_iso = _haettuaika(haettu)
    ika_min = hinnan_ika_min(haettu_iso)
    osuma = _SCRIPT_HAKU.search(html)
    if osuma is None:
        raise _syy_tyhjasta(html)

    body = osuma.group(1)
    if "errorHasStatus: true" in body:
        raise RakenneVirhe("Google palautti virhetilan (errorHasStatus: true).")

    data_osuma = _DATA_HAKU.search(body)
    if data_osuma is not None:
        data = data_osuma.group(1)
    elif "data:" in body:
        data = body.split("data:", 1)[1].rsplit(",", 1)[0]
    else:
        raise RakenneVirhe("Google-sivun ds:1-skriptistä puuttui data.")

    payload = None
    try:
        payload = json.loads(data)
        rivit = payload[3][0]
    except (IndexError, TypeError, KeyError, ValueError):
        if isinstance(payload, list) and len(payload) <= 2:
            # Uusi sovelluskuori: ds:1 sisältää vain asetukset, ei lentorivejä.
            raise TyhjaKuoriVirhe(
                "Google palautti tyhjän sovelluskuoren ilman lentorivejä."
            ) from None
        raise RakenneVirhe("Google palautti sivun ilman hakutuloksia. Uusi selainversio voi ladata tulokset vasta selaimessa, tai sivun rakenne muuttui.") from None
    if rivit is None:
        return []
    if not isinstance(rivit, list):
        raise RakenneVirhe("Google-tulosten rakenne ei vastannut odotettua muotoa.")

    tulos = []
    for k in rivit:
        try:
            flight = k[0]
            price = k[1][0][1]
            if not isinstance(price, (int, float)) or isinstance(price, bool):
                continue
            airlines = flight[1]
            if not isinstance(airlines, list):
                airlines = [airlines] if airlines else []

            osat = []
            for single_flight in flight[2]:
                if not isinstance(single_flight, (list, tuple)):
                    continue
                lentotiedot = single_flight[22] if len(single_flight) > 22 else None
                if not isinstance(lentotiedot, (list, tuple)):
                    lentotiedot = []
                koodi = lentotiedot[0] if len(lentotiedot) > 0 and lentotiedot[0] else ""
                numero = (
                    lentotiedot[1]
                    if len(lentotiedot) > 1 and lentotiedot[1] is not None
                    else ""
                )
                kesto = single_flight[11] if len(single_flight) > 11 else None
                if isinstance(kesto, bool) or not isinstance(kesto, (int, float)):
                    kesto = 0
                lahto_pvm = single_flight[20] if len(single_flight) > 20 else None
                saapumis_pvm = single_flight[21] if len(single_flight) > 21 else None
                lahto_koodi = single_flight[3] if len(single_flight) > 3 else ""
                kohde_koodi = single_flight[6] if len(single_flight) > 6 else ""
                osat.append(
                    {
                        "lahto_aika": _parse_aika(
                            single_flight[8] if len(single_flight) > 8 else None
                        ),
                        "lahto_pvm": (
                            tuple(lahto_pvm)
                            if isinstance(lahto_pvm, (list, tuple))
                            else ()
                        ),
                        "saapumis_pvm": (
                            tuple(saapumis_pvm)
                            if isinstance(saapumis_pvm, (list, tuple))
                            else ()
                        ),
                        "saapuminen_aika": _parse_aika(
                            single_flight[10] if len(single_flight) > 10 else None
                        ),
                        "kesto": kesto,
                        "lahto_koodi": lahto_koodi or "",
                        "kohde_koodi": kohde_koodi or "",
                        "lentoyhtio": str(koodi),
                        "lentonumero": str(numero),
                    }
                )
            if not osat:
                continue
            jalat = [
                _lentojalka(
                    o["lahto_koodi"],
                    o["kohde_koodi"],
                    _aika_pvm_sta(o["lahto_pvm"], o["lahto_aika"]),
                    _aika_pvm_sta(o["saapumis_pvm"], o["saapuminen_aika"]),
                    o["kesto"],
                    o["lentoyhtio"],
                    o["lentonumero"],
                )
                for o in osat
            ]

            extras = flight[22] if len(flight) > 22 else None
            if isinstance(extras, list) and len(extras) > 7:
                carbon = extras[7]
            else:
                carbon = None

            eka = osat[0]
            vika = osat[-1]
            lahto_teksti = _aika_pvm_sta(eka["lahto_pvm"], eka["lahto_aika"])
            saapumis_teksti = _aika_pvm_sta(
                vika["saapumis_pvm"], vika["saapuminen_aika"]
            )
            lennot = [
                f"{o['lentoyhtio']} {o['lentonumero']}".strip()
                for o in osat
                if o["lentoyhtio"] or o["lentonumero"]
            ]

            varauslinkki = None
            if yhdensuunta:
                varaus_jalat = [
                    {"lahto": o["lahto_koodi"], "kohde": o["kohde_koodi"], "pvm": _pvm_muoto(o["lahto_pvm"]),
                     "lentoyhtio": o["lentoyhtio"], "lentonumero": o["lentonumero"]}
                    for o in osat
                ]
                if all(j["lahto"] and j["kohde"] and j["pvm"] and j["lentoyhtio"] and j["lentonumero"] for j in varaus_jalat):
                    varauslinkki = rakenna_varauslinkki(
                        varaus_jalat,
                        valuutta=valuutta,
                        kieli=kieli,
                        aikuisia=aikuisia,
                        luotto=luotto,
                    )

            menopaluu = None
            vaihdot = len(jalat) - 1
            kesto_min = _jalkojen_kesto(jalat) if yhdensuunta else 0
            if not yhdensuunta:
                jako = _menopaluun_jako(jalat, kohde)
                if jako is not None:
                    meno = jalat[:jako]
                    paluu_jalat = jalat[jako:]
                    menopaluu = {"meno": meno, "paluu": paluu_jalat}
                    vaihdot = max(len(meno) - 1, len(paluu_jalat) - 1)
                    kesto_min = _jalkojen_kesto(meno) + _jalkojen_kesto(paluu_jalat)
            if kesto_min <= 0:
                google_kesto = flight[9] if len(flight) > 9 else None
                if (
                    isinstance(google_kesto, (int, float))
                    and not isinstance(google_kesto, bool)
                    and google_kesto > 0
                ):
                    kesto_min = google_kesto
            if yhdensuunta:
                omatoimivaihto = False if len(jalat) == 1 else None
            elif menopaluu is not None:
                omatoimivaihto = (
                    False
                    if len(menopaluu["meno"]) == 1 and len(menopaluu["paluu"]) == 1
                    else None
                )
            else:
                omatoimivaihto = None
            lahto_koodi = jalat[0]["lahto_koodi"] if jalat else ""
            if menopaluu is not None:
                kohde_koodi = menopaluu["meno"][-1]["kohde_koodi"]
            else:
                kohde_koodi = jalat[-1]["kohde_koodi"] if jalat else ""

            tulos.append(
                merkitse_julkaisukelpoisuus(
                    {
                        "hinta": price,
                        "valuutta": valuutta,
                        "lennot_yht": "/".join(str(a) for a in airlines if a),
                        "lahto": lahto_teksti,
                        "saapuminen": saapumis_teksti,
                        "kesto_min": kesto_min,
                        "vaihdot": vaihdot,
                        "co2_g": carbon,
                        "lennot": lennot,
                        "varauslinkki": varauslinkki,
                        "lahde": "google",
                        "haettu": haettu_iso,
                        "hinnan_ika_min": ika_min,
                        "omatoimivaihto": omatoimivaihto,
                        "lahto_koodi": lahto_koodi,
                        "kohde_koodi": kohde_koodi,
                        "osat": jalat,
                        "menopaluu": menopaluu,
                    },
                    vaadi_paluu=not yhdensuunta,
                )
            )
        except (IndexError, KeyError, TypeError, ValueError):
            continue
    if rivit and not tulos:
        raise RakenneVirhe("Google-tulosten rakenne ei vastannut odotettua muotoa.")
    return tulos


def rakenna_kiwi_haku(
    lahto: str,
    kohde: str,
    pvm: str,
    paluu: str | None = None,
    valuutta: str = "EUR",
    max_stops: int | None = None,
    aikuisia: int = 1,
) -> dict:
    """Rakenna Kiwi.comin GraphQL-haku (query, variables, feature)."""
    from datetime import date

    lahto, kohde = _tarkista_haku(lahto, kohde, pvm, paluu, max_stops, aikuisia)
    maks = 2 if max_stops is None else max(0, min(max_stops, 4))
    itinerary = {
        "source": {"ids": [f"Station:{lahto}"]},
        "destination": {"ids": [f"Station:{kohde}"]},
        "outboundDepartureDate": {
            "start": f"{pvm}T00:00:00",
            "end": f"{pvm}T23:59:59",
        },
    }
    if paluu:
        nights = max(0, (date.fromisoformat(paluu) - date.fromisoformat(pvm)).days)
        itinerary["inboundDepartureDate"] = {
            "start": f"{paluu}T00:00:00",
            "end": f"{paluu}T23:59:59",
        }
        itinerary["nightsCount"] = {"start": nights, "end": nights}

    variables = {
        "search": {
            "itinerary": itinerary,
            "passengers": {"adults": max(1, int(aikuisia))},
        },
        "filter": {"maxStopsCount": maks, "limit": 30},
        "options": {
            "currency": valuutta.lower(),
            "locale": "en",
            "partner": "skypicker",
            "partnerMarket": "fi",
            "sortBy": "PRICE",
        },
    }
    return {
        "query": KIWI_HAKU_MENOPALUU if paluu else KIWI_HAKU_YHDEN,
        "variables": variables,
        "feature": (
            "SearchReturnItinerariesQuery" if paluu else "SearchOneWayItinerariesQuery"
        ),
    }


def rakenna_ryanair_haku(
    lahto: str,
    kohde: str,
    pvm: str,
    valuutta: str = "EUR",
) -> dict[str, str]:
    """Rakenna Ryanairin farfnd-hinnanhaun GET-parametrit."""
    lahto, kohde = _tarkista_haku(lahto, kohde, pvm)
    return {
        "departureAirportIataCode": lahto,
        "arrivalAirportIataCode": kohde,
        "outboundDepartureDateFrom": pvm,
        "outboundDepartureDateTo": pvm,
        "currency": valuutta.upper(),
        "limit": "50",
    }


def hae_ryanair(
    lahto: str,
    kohde: str,
    pvm: str,
    paluu: str | None = None,
    valuutta: str = "EUR",
    kieli: str = "fi",
    max_stops: int | None = None,
    aikuisia: int = 1,
    luotto: str = "economy",
) -> list[dict]:
    """Hae hinnat Ryanairin julkisesta farfnd-rajapinnasta (kolmas varahaku).

    Tukee vain suoria yhdensuuntaisia lentoja economy-luokassa yhdelle aikuiselle.
    """
    import primp

    if luotto != "economy":
        raise RakenneVirhe("Ryanair-varahaku tukee vain economy-luokkaa.")
    if paluu:
        raise RakenneVirhe("Ryanair-varahaku tukee vain yhdensuuntaisia lentoja.")
    if aikuisia != 1:
        raise RakenneVirhe("Ryanair-varahaku tukee vain yhtä aikuista.")
    params = rakenna_ryanair_haku(lahto, kohde, pvm, valuutta)
    client = primp.Client(
        impersonate="chrome_145",
        impersonate_os="macos",
        referer=True,
        timeout=30,
    )
    vastaus = client.get(RYANAIR_URL, params=params, headers=RYANAIR_OTSIKOT)
    status = getattr(vastaus, "status_code", 200)
    if status == 429:
        raise RateLimitVirhe("Ryanair rajoitti pyyntoja (HTTP 429).")
    if status >= 400:
        raise HakuVirhe(f"Ryanair-varahaku epäonnistui (HTTP {status}).")
    return parsii_ryanair(vastaus.text, valuutta, kieli, True)


def hae_kiwi(
    lahto: str,
    kohde: str,
    pvm: str,
    paluu: str | None = None,
    valuutta: str = "EUR",
    kieli: str = "fi",
    max_stops: int | None = None,
    aikuisia: int = 1,
    luotto: str = "economy",
) -> list[dict]:
    """Hae hinnat Kiwi.comin julkisesta GraphQL-rajapinnasta (varahaku)."""
    import primp

    if luotto != "economy":
        raise RakenneVirhe("Kiwi-varahaku tukee vain economy-luokkaa.")
    haku = rakenna_kiwi_haku(
        lahto, kohde, pvm, paluu, valuutta, max_stops, aikuisia
    )
    client = primp.Client(
        impersonate="chrome_145",
        impersonate_os="macos",
        referer=True,
        timeout=30,
    )
    vastaus = client.post(
        f"{KIWI_URL}?featureName={haku['feature']}",
        data=json.dumps({"query": haku["query"], "variables": haku["variables"]}),
        headers=KIWI_OTSIKOT,
    )
    status = getattr(vastaus, "status_code", 200)
    if status == 429:
        raise RateLimitVirhe("Kiwi rajoitti pyyntoja (HTTP 429).")
    if status >= 400:
        raise HakuVirhe(f"Kiwi-varahaku epäonnistui (HTTP {status}).")
    return parsii_kiwi(
        vastaus.text, valuutta, kieli, paluu is None, aikuisia, luotto
    )


def _on_hakutulos(html: str) -> bool:
    """Onko sivun ds:1-data oikeaa hakutulosta (ei pelkkä tyhjä sovelluskuori)?"""
    osuma = _SCRIPT_HAKU.search(html)
    if osuma is None:
        return False
    body = osuma.group(1)
    if "errorHasStatus: true" in body:
        return False
    data_osuma = _DATA_HAKU.search(body)
    if data_osuma is not None:
        data = data_osuma.group(1)
    elif "data:" in body:
        data = body.split("data:", 1)[1].rsplit(",", 1)[0]
    else:
        return False
    try:
        payload = json.loads(data)
        rivit = payload[3][0]
    except (IndexError, TypeError, KeyError, ValueError):
        return False
    return isinstance(rivit, list)


def _hae_html_sync(params: dict[str, str]) -> str:
    """Hae HTML Google Flightsista primp-paketilla (komentorivikaytto)."""
    import primp

    # Uusi primp.Client tyhjentää evästeet; uusi yritys tuoreella istunnolla.
    viimeisin: HakuVirhe | None = None
    for yritys in range(3):
        try:
            client = primp.Client(
                impersonate="chrome_145",
                impersonate_os="macos",
                referer=True,
                cookie_store=True,
                timeout=30,
            )
            vastaus = client.get(
                "https://www.google.com/travel/flights",
                params=params,
                cookies=CONSENT_COOKIES,
            )
        except Exception as e:  # noqa: BLE001
            viimeisin = HakuVirhe(f"Google-haku epäonnistui: {e}")
        else:
            status = getattr(vastaus, "status_code", 200)
            if status == 429:
                viimeisin = RateLimitVirhe("Google rajoitti pyyntoja (HTTP 429). Odota hetki.")
            elif status in (401, 403, 451):
                viimeisin = EstoVirhe(f"Google esti pyynnön (HTTP {status}).")
            elif status >= 400:
                raise RakenneVirhe(
                    f"Google palautti odottamattoman vastauksen (HTTP {status})."
                )
            elif _on_hakutulos(vastaus.text):
                return vastaus.text
            else:
                viimeisin = _syy_tyhjasta(vastaus.text)
                if isinstance(viimeisin, RakenneVirhe) and not isinstance(
                    viimeisin, TyhjaKuoriVirhe
                ):
                    break
        if yritys < 2:
            # Varmistussivun tai tyhjän kuoren jälkeen uusi yritys pian.
            if isinstance(viimeisin, (VarmistusVirhe, TyhjaKuoriVirhe)):
                time.sleep(1 if yritys == 0 else 2)
            else:
                time.sleep(5 * (yritys + 1))

    raise viimeisin or RakenneVirhe("Google ei palauttanut hakutuloksia.")


def _hae_selain(
    lahto: str,
    kohde: str,
    pvm: str,
    paluu: str | None = None,
    valuutta: str = "EUR",
    kieli: str = "fi",
    max_stops: int | None = None,
    aikuisia: int = 1,
    luotto: str = "economy",
) -> list[dict]:
    """Kokeile valinnaista Playwright-varahakua (Skyscanner, Momondo, KAYAK).

    Moduuli selain_haku on erillinen lisays. Jos se puuttuu tai Playwrightia ei
    ole asennettu, palautetaan tyhja lista eika Cloudflare-worker tarvitse sita.
    """
    try:
        from selain_haku import hae_selain
    except Exception:  # noqa: BLE001
        return []
    if importlib.util.find_spec("playwright") is None:
        return []
    return hae_selain(
        lahto, kohde, pvm, paluu, valuutta, kieli, max_stops, aikuisia, luotto
    )


def hae(
    lahto: str,
    kohde: str,
    pvm: str,
    paluu: str | None = None,
    valuutta: str = "EUR",
    kieli: str = "fi",
    max_stops: int | None = None,
    aikuisia: int = 1,
    luotto: str = "economy",
    kayta_selain: bool = True,
) -> list[dict]:
    params = rakenna_params(
        lahto=lahto,
        kohde=kohde,
        pvm=pvm,
        paluu=paluu,
        valuutta=valuutta,
        kieli=kieli,
        max_stops=max_stops,
        aikuisia=aikuisia,
        luotto=luotto,
    )
    google_tulos: list[dict] | None = None
    google_virhe: HakuVirhe | None = None
    try:
        html = _hae_html_sync(params)
        google_tulos = parsii(
            html,
            valuutta,
            kieli,
            paluu is None,
            aikuisia,
            luotto,
            lahto=lahto,
            kohde=kohde,
        )
        if google_tulos:
            return google_tulos
    except HakuVirhe as e:
        google_virhe = e
    except Exception as e:  # noqa: BLE001
        google_virhe = HakuVirhe(f"Google-haku epäonnistui: {e}")

    if luotto == "economy":
        try:
            tulos = hae_kiwi(
                lahto, kohde, pvm, paluu, valuutta, kieli, max_stops, aikuisia, luotto
            )
            if tulos:
                return tulos
        except Exception:  # noqa: BLE001
            pass
        try:
            tulos = hae_ryanair(
                lahto, kohde, pvm, paluu, valuutta, kieli, max_stops, aikuisia, luotto
            )
            if tulos:
                return tulos
        except Exception:  # noqa: BLE001
            pass
        if kayta_selain:
            try:
                tulos = _hae_selain(
                    lahto, kohde, pvm, paluu, valuutta, kieli, max_stops, aikuisia, luotto
                )
                if tulos:
                    return tulos
            except Exception:  # noqa: BLE001
                pass

    if google_tulos is not None:
        return google_tulos
    raise google_virhe or HakuVirhe("Google ei palauttanut hakutuloksia.")


def main() -> int:
    ap = argparse.ArgumentParser(description="Hae lentojen hinnat Google Flightsista.")
    ap.add_argument("lahto", help="Lahtokentan koodi, esim. HEL")
    ap.add_argument("kohde", help="Kohdekentan koodi, esim. BCN")
    ap.add_argument("pvm", help="Lahtopaiva, esim. 2027-02-10")
    ap.add_argument("--return", dest="paluu", help="Paluupaiva")
    ap.add_argument("--currency", default="EUR", dest="valuutta")
    ap.add_argument("--lang", default="fi", dest="kieli")
    ap.add_argument("--max-stops", type=int, dest="max_stops")
    ap.add_argument("--adults", type=int, default=1, dest="aikuisia")
    ap.add_argument(
        "--cabin",
        default="economy",
        choices=["economy", "premium-economy", "business", "first"],
    )
    ap.add_argument("--json", action="store_true", help="Tulosta JSON")
    ap.add_argument(
        "--no-playwright",
        action="store_true",
        dest="ei_playwright",
        help="Ohita valinnainen Playwright-varahaku (Skyscanner, Momondo, KAYAK)",
    )
    a = ap.parse_args()

    try:
        lennot = hae(
            a.lahto,
            a.kohde,
            a.pvm,
            a.paluu,
            a.valuutta,
            a.kieli,
            a.max_stops,
            a.aikuisia,
            a.cabin,
            kayta_selain=not a.ei_playwright,
        )
    except Exception as e:  # noqa: BLE001
        print("Virhe:", e, file=sys.stderr)
        return 1

    if a.json:
        print(json.dumps(lennot, ensure_ascii=False, indent=2))
        return 0

    if not lennot:
        print("Ei tuloksia.")
        return 0

    jarjestetyt = sorted(lennot, key=lambda y: y["hinta"])
    julkaisukelpoiset = [
        x for x in jarjestetyt if x.get("julkaisukelpoinen") is True
    ]
    if julkaisukelpoiset:
        halvin = julkaisukelpoiset[0]
        print(
            f"{len(lennot)} vaihtoehtoa, halvin {halvin['hinta']} "
            f"{halvin['valuutta']}\n"
        )
    else:
        print(f"{len(lennot)} vaihtoehtoa, ei julkaisukelpoisia tuloksia\n")
    for x in jarjestetyt:
        numerot = ", ".join(x.get("lennot") or [])
        vaihdot_arvo = x.get("vaihdot")
        if vaihdot_arvo is None:
            vaihdot = "vaihdot tuntematon"
        elif vaihdot_arvo == 1:
            vaihdot = "1 vaihto"
        else:
            vaihdot = f"{vaihdot_arvo} vaihtoa"
        rivi = (
            f"{x['hinta']:>7} {x['valuutta']}  {x['lahto']}  {x['kesto_min']:>4} min  "
            f"{vaihdot}  {x['lennot_yht']}"
        )
        if numerot:
            rivi += f"  {numerot}"
        if x.get("julkaisukelpoinen") is not True:
            puutteet = x.get("puutteet") or []
            lisays = ", ".join(str(p) for p in puutteet)
            rivi += "  (julkaisukelvoton" + (f": {lisays}" if lisays else "") + ")"
        print(rivi)
    halvin_linkki = next(
        (
            x.get("varauslinkki")
            for x in julkaisukelpoiset
            if x.get("varauslinkki")
        ),
        None,
    )
    if halvin_linkki:
        print(f"\nVarauslinkki (halvin): {halvin_linkki}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
