#!/usr/bin/env python3
"""Hae lentojen hinnat Google Flightsista ilman API-avainta.

Kaytto:
    python hae_lennot.py HEL BCN 2027-02-10
    python hae_lennot.py HEL BCN 2027-02-10 --return 2027-02-17 --max 3 --json

Menetelma: Google Flightsin julkinen haku (tfs-protobuf-parametri) + HTML-vastauksen
parsinta. Ei API-avainta, ei selainta. Ei myoskaan mitaan virallista tukea: Google voi
muuttaa sivuansa tai estaa IP-osoitteen.

Jos Google ei palauta hakutuloksia (esim. uusi sovelluskuori 16.12.2026 alkaen),
haku palaa automaattisesti Kiwi.comin julkiseen GraphQL-rajapintaan. Jos myos Kiwi
epaonnistuu, haku kokeilee Ryanairin julkista farfnd-rajapintaa (vain suorat
Ryanair-lennot, yhdensuuntainen, economy ja yksi aikuinen). Komentorilla on
lisaksi valinnainen Playwright-varahaku (Skyscanner, Momondo, KAYAK) erillisessa
selain_haku.py-tiedostossa; Cloudflare-worker ei tarvitse sita.

Haku parametrien rakennus (rakenna_params, rakenna_kiwi_haku, rakenna_ryanair_haku)
ja tulosten parsinta (parsii, parsii_kiwi, parsii_ryanair) on puhdasta Pythonia,
joten samaa koodia voi kayttaa myos Cloudflare-workerissa (worker.py). Komentorivikaytto
tarvitsee primp-paketin HTTP-pyyntoihin.
"""
import argparse
import base64
import json
import re
import sys
import time
from urllib.parse import urlencode

# Google nayttaa EU/edustapalvelin-IP:ille consent-sivun ilman naita evasteita.
CONSENT_COOKIES = {
    "CONSENT": "YES+cb.20240101-00-p0.en+FX+000",
    "SOCS": (
        "CAISNQgQEitib3FfaWRlbnRpdHlmcm9udGVuZHVpc2VydmVyXzIwMjMwODEwLjA4X3Ax"
        "GgJlbiACGgYIgLC_pwY"
    ),
}

# Kiwi.comin julkinen GraphQL-rajapinta (ei API-avainta).
KIWI_URL = "https://api.skypicker.com/umbrella/v2/graphql"
KIWI_OTSIKOT = {
    "Content-Type": "application/json",
    "Accept": "application/json",
    "Origin": "https://www.kiwi.com",
    "Referer": "https://www.kiwi.com/",
}

# Ryanairin julkinen farfnd-hintarajapinta (ei API-avainta).
RYANAIR_URL = "https://www.ryanair.com/api/farfnd/v4/oneWayFares"
RYANAIR_OTSIKOT = {
    "Accept": "application/json",
    "Origin": "https://www.ryanair.com",
    "Referer": "https://www.ryanair.com/",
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
}
"""
    % (_KIWI_SEGMENTTI, _KIWI_SEGMENTTI)
)

class HakuVirhe(RuntimeError):
    """Haku epaonnistui. Alaluokat kertovat syyn."""

    koodi = "tuntematon"


class EstoVirhe(HakuVirhe):
    """Google esti pyynnon (esto-, captcha- tai consent-sivu, HTTP 403)."""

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

# 'Verifying...'-sivun merkit. FLI-repo selvitti, että sivun asettamat evästeet
# (esim. NID) pitävät varmistuksen päällä samassa istunnossa, joten evästeet
# tyhjennetään ja pyyntö yritetään uudelleen.
_VARMISTUKSEN_MERKIT = ("verifying...", "/sgsync")

SEAT_KOODIT = {
    "economy": 1,
    "premium-economy": 2,
    "business": 3,
    "first": 4,
}
TRIP_KOODIT = {
    "round-trip": 1,
    "one-way": 2,
    "multi-city": 3,
}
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
) -> None:
    """Tarkista hakutiedot ennen verkkopyyntoja."""
    from datetime import date

    for nimi, arvo in (("Lähtökenttä", lahto), ("Kohdekenttä", kohde)):
        if not isinstance(arvo, str) or not _IATA_KOODI.fullmatch(arvo.strip().upper()):
            raise SyoteVirhe(f"{nimi} pitää olla kolmen kirjaimen IATA-koodi.")
    for nimi, arvo in (("Lähtöpäivä", pvm), ("Paluupäivä", paluu)):
        if arvo is None:
            continue
        if not isinstance(arvo, str) or not _PAIVAMAARA_KAAVA.fullmatch(arvo):
            raise SyoteVirhe(f"{nimi} pitää olla muodossa YYYY-MM-DD.")
        try:
            date.fromisoformat(arvo)
        except ValueError:
            raise SyoteVirhe(f"{nimi} ei ole kelvollinen päivämäärä.") from None
    if paluu is not None and paluu < pvm:
        raise SyoteVirhe("Paluupäivä ei voi olla ennen lähtöpäivää.")
    if luotto not in SEAT_KOODIT:
        raise SyoteVirhe("Tuntematon matkustusluokka: " + str(luotto))
    if isinstance(aikuisia, bool) or not isinstance(aikuisia, int):
        raise SyoteVirhe("Aikuisten määrä pitää olla kokonaisluku.")
    if aikuisia < 1:
        raise SyoteVirhe("Aikuisia pitää olla vähintään 1.")
    if max_stops is not None:
        if isinstance(max_stops, bool) or not isinstance(max_stops, int):
            raise SyoteVirhe("Välilaskujen enimmäismäärä pitää olla kokonaisluku.")
        if max_stops < 0:
            raise SyoteVirhe("Välilaskujen enimmäismäärä ei voi olla negatiivinen.")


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
    _tarkista_haku(lahto, kohde, pvm, paluu, max_stops, aikuisia, luotto)
    lennot = [
        _flight_data(pvm, lahto.upper(), kohde.upper(), max_stops),
    ]
    if paluu:
        lennot.append(_flight_data(paluu, kohde.upper(), lahto.upper(), max_stops))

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
    """Rakenna Google Flightsin varaussivun suora linkki yhdelle lentoreititykselle.

    lennot on lista lennon jalkoja. Jokaisella jalalla pitaa olla avaimet:
    lahto (IATA), kohde (IATA), pvm (YYYY-MM-DD), lentoyhtio (IATA) ja lentonumero.
    Muoto on sama, jota Google Flights kayttaa omissa varauslinkeissaan (tfs).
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


def _parse_aika(arvo) -> tuple[int, int]:
    """Aika on [tunti, minuutti], jossa nolla voi puuttua kummasta kohdasta tahansa."""
    täyte = [*(arvo or []), None, None]
    return (täyte[0] or 0, täyte[1] or 0)


def _pvm_muoto(pvm) -> str | None:
    if not pvm or len(pvm) < 3 or any(x is None for x in pvm[:3]):
        return None
    return f"{pvm[0]:04d}-{pvm[1]:02d}-{pvm[2]:02d}"


def _syy_tyhjasta(html: str) -> HakuVirhe:
    """Paattele, miksi vastauksessa ei ole hakutuloksia (esto, rate limit tai rakenne)."""
    ala = html.lower()
    if any(m in ala for m in _VARMISTUKSEN_MERKIT):
        return VarmistusVirhe("Google palautti 'Verifying...'-varmistussivun.")
    if "too many requests" in ala or "quota exceeded" in ala:
        return RateLimitVirhe("Google rajoitti pyyntoja.")
    if _SCRIPT_HAKU.search(html) is not None:
        # Sivulla on ds:1-data, mutta ei lentorivejä: tyhjä sovelluskuori.
        # Sivu sisältää myös sana 'captcha' skripteissään, joten tämä tarkistetaan
        # ennen esto-merkkejä.
        return TyhjaKuoriVirhe("Google palautti tyhjän sovelluskuoren ilman lentorivejä.")
    if any(m in ala for m in _ESTON_MERKIT):
        return EstoVirhe("Google palautti esto- tai consent-sivun.")
    return RakenneVirhe(
        "Google palautti sivun ilman hakutuloksia. Uusi selainversio voi ladata "
        "tulokset vasta selaimessa, tai sivun rakenne muuttui."
    )


def parsii(
    html: str,
    valuutta: str = "EUR",
    kieli: str = "fi",
    yhdensuunta: bool = True,
    aikuisia: int = 1,
    luotto: str = "economy",
) -> list[dict]:
    """Poimi hinnat Google Flightsin HTML-vastauksen ds:1-scriptistä (JSON).

    Lisää jokaiseen vaihtoehtoon:
      - lennot: lentonumerot, esim. ["BT 123", "BT 456"]
      - varauslinkki: suora linkki varaussivulle (vain yhdensuuntaiselle haulle)

    Nostaa tyypitetyn virheen: EstoVirhe, RateLimitVirhe tai RakenneVirhe.
    """
    osuma = _SCRIPT_HAKU.search(html)
    if osuma is None:
        raise _syy_tyhjasta(html)

    body = osuma.group(1)
    if "errorHasStatus: true" in body:
        raise RakenneVirhe("Google palautti virhetilan (errorHasStatus: true).")

    data_osuma = _DATA_HAKU.search(body)
    if data_osuma is not None:
        data = data_osuma.group(1)
    else:
        data = body.split("data:", 1)[1].rsplit(",", 1)[0]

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
        raise RakenneVirhe(
            "Google palautti sivun ilman hakutuloksia. Uusi selainversio voi ladata "
            "tulokset vasta selaimessa, tai sivun rakenne muuttui."
        ) from None
    if rivit is None:
        return []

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
                lentotiedot = single_flight[22] if len(single_flight) > 22 else None
                lentotiedot = lentotiedot or []
                koodi = lentotiedot[0] if len(lentotiedot) > 0 and lentotiedot[0] else ""
                numero = (
                    lentotiedot[1]
                    if len(lentotiedot) > 1 and lentotiedot[1] is not None
                    else ""
                )
                kesto = single_flight[11]
                osat.append(
                    {
                        "lahto_aika": _parse_aika(single_flight[8]),
                        "lahto_pvm": tuple(single_flight[20]),
                        "saapuminen_aika": _parse_aika(single_flight[10]),
                        "kesto": kesto if isinstance(kesto, (int, float)) else 0,
                        "lahto_koodi": single_flight[3] or "",
                        "kohde_koodi": single_flight[6] or "",
                        "lentoyhtio": str(koodi),
                        "lentonumero": str(numero),
                    }
                )
            if not osat:
                continue

            extras = flight[22] if len(flight) > 22 else None
            if isinstance(extras, list) and len(extras) > 7:
                carbon = extras[7]
            else:
                carbon = None

            eka = osat[0]
            vika = osat[-1]
            aika = eka["lahto_aika"]
            tulo_aika = vika["saapuminen_aika"]
            pvm_teksti = _pvm_muoto(eka["lahto_pvm"]) or ""
            lennot = [
                f"{o['lentoyhtio']} {o['lentonumero']}".strip()
                for o in osat
                if o["lentoyhtio"] or o["lentonumero"]
            ]

            varauslinkki = None
            if yhdensuunta:
                jalat = [
                    {
                        "lahto": o["lahto_koodi"],
                        "kohde": o["kohde_koodi"],
                        "pvm": _pvm_muoto(o["lahto_pvm"]),
                        "lentoyhtio": o["lentoyhtio"],
                        "lentonumero": o["lentonumero"],
                    }
                    for o in osat
                ]
                if all(
                    j["lahto"] and j["kohde"] and j["pvm"] and j["lentoyhtio"] and j["lentonumero"]
                    for j in jalat
                ):
                    varauslinkki = rakenna_varauslinkki(
                        jalat,
                        valuutta=valuutta,
                        kieli=kieli,
                        aikuisia=aikuisia,
                        luotto=luotto,
                    )

            tulos.append(
                {
                    "hinta": price,
                    "valuutta": valuutta,
                    "lennot_yht": "/".join(str(a) for a in airlines if a),
                    "lahto": f"{pvm_teksti} {aika[0]:02d}:{aika[1]:02d}".strip(),
                    "saapuminen": f"{tulo_aika[0]:02d}:{tulo_aika[1]:02d}",
                    "kesto_min": eka["kesto"],
                    "vaihdot": len(osat) - 1,
                    "co2_g": carbon,
                    "lennot": lennot,
                    "varauslinkki": varauslinkki,
                }
            )
        except (IndexError, KeyError, TypeError, ValueError):
            continue
    if rivit and not tulos:
        raise RakenneVirhe("Google-tulosten rakenne ei vastannut odotettua muotoa.")
    return tulos


def _kiwi_segmentit(sector) -> list[dict]:
    if not isinstance(sector, dict):
        return []
    return [
        x.get("segment") or {}
        for x in (sector.get("sectorSegments") or [])
        if isinstance(x, dict)
    ]


def _kiwi_hinta(it: dict):
    try:
        amount = float(it["price"]["amount"])
    except (KeyError, TypeError, ValueError):
        return None
    return int(amount) if amount.is_integer() else amount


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

    _tarkista_haku(lahto, kohde, pvm, paluu, max_stops, aikuisia)
    maks = 2 if max_stops is None else max(0, min(max_stops, 4))
    itinerary = {
        "source": {"ids": [f"Station:{lahto.upper()}"]},
        "destination": {"ids": [f"Station:{kohde.upper()}"]},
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


def parsii_kiwi(
    vastaus,
    valuutta: str = "EUR",
    kieli: str = "fi",
    yhdensuunta: bool = True,
    aikuisia: int = 1,
    luotto: str = "economy",
) -> list[dict]:
    """Muunna Kiwi.comin GraphQL-vastaus samaan muotoon kuin Google-tulokset."""
    if isinstance(vastaus, str):
        try:
            vastaus = json.loads(vastaus)
        except ValueError:
            raise RakenneVirhe("Kiwi-varahaku palautti virheellisen vastauksen.") from None
    if not isinstance(vastaus, dict):
        raise RakenneVirhe("Kiwi-varahaku palautti virheellisen vastauksen.")

    virheet = vastaus.get("errors")
    if virheet:
        eka = virheet[0]
        viesti = eka.get("message") if isinstance(eka, dict) else eka
        raise RakenneVirhe(f"Kiwi-varahaku palautti virheen: {viesti}")

    avain = "onewayItineraries" if yhdensuunta else "returnItineraries"
    osio = (vastaus.get("data") or {}).get(avain) or {}
    if osio.get("__typename") != "Itineraries":
        viesti = osio.get("error") or "tuntematon virhe"
        raise RakenneVirhe(f"Kiwi-varahaku epäonnistui: {viesti}")

    tulos = []
    for it in osio.get("itineraries") or []:
        if not isinstance(it, dict):
            continue
        hinta = _kiwi_hinta(it)
        if hinta is None:
            continue

        if yhdensuunta:
            osat = _kiwi_segmentit(it.get("sector"))
            if not osat:
                continue
            tulo_osa = osat[-1]
        else:
            ulos = _kiwi_segmentit(it.get("outbound"))
            paluu_osat = _kiwi_segmentit(it.get("inbound"))
            if not ulos or not paluu_osat:
                continue
            osat = ulos + paluu_osat
            tulo_osa = paluu_osat[-1]

        alku_lähde = osat[0].get("source") or {}
        loppu_kohde = tulo_osa.get("destination") or {}
        alku_aika = str(alku_lähde.get("localTime") or "")
        tulo_aika = str(loppu_kohde.get("localTime") or "")
        if len(alku_aika) < 16 or len(tulo_aika) < 16:
            continue

        nimet: list[str] = []
        numerot: list[str] = []
        jalat: list[dict] = []
        for s in osat:
            carrier = s.get("carrier") or {}
            yhtiö = str(carrier.get("code") or "")
            nimi = str(carrier.get("name") or yhtiö)
            numero = str(s.get("code") or "")
            if nimi:
                nimet.append(nimi)
            if yhtiö or numero:
                numerot.append(f"{yhtiö} {numero}".strip())
            src = s.get("source") or {}
            dst = s.get("destination") or {}
            src_st = src.get("station") or {}
            dst_st = dst.get("station") or {}
            aika = str(src.get("localTime") or "")
            jalat.append(
                {
                    "lahto": src_st.get("code") or "",
                    "kohde": dst_st.get("code") or "",
                    "pvm": aika[:10],
                    "lentoyhtio": yhtiö,
                    "lentonumero": numero,
                }
            )

        varauslinkki = None
        if yhdensuunta and all(
            j["lahto"] and j["kohde"] and j["pvm"] and j["lentoyhtio"] and j["lentonumero"]
            for j in jalat
        ):
            try:
                varauslinkki = rakenna_varauslinkki(
                    jalat,
                    valuutta=valuutta,
                    kieli=kieli,
                    aikuisia=aikuisia,
                    luotto=luotto,
                )
            except ValueError:
                varauslinkki = None

        try:
            kesto_min = int(round(float(it.get("duration") or 0) / 60))
        except (TypeError, ValueError):
            kesto_min = 0
        if yhdensuunta:
            vaihdot = len(osat) - 1
        else:
            vaihdot = max(len(ulos) - 1, len(paluu_osat) - 1)

        tulos.append(
            {
                "hinta": hinta,
                "valuutta": valuutta,
                "lennot_yht": "/".join(dict.fromkeys(nimet)),
                "lahto": f"{alku_aika[:10]} {alku_aika[11:16]}",
                "saapuminen": tulo_aika[11:16],
                "kesto_min": kesto_min,
                "vaihdot": vaihdot,
                "co2_g": None,
                "lennot": numerot,
                "varauslinkki": varauslinkki,
            }
        )
    return tulos


def rakenna_ryanair_haku(
    lahto: str,
    kohde: str,
    pvm: str,
    valuutta: str = "EUR",
) -> dict[str, str]:
    """Rakenna Ryanairin farfnd-hinnanhaun GET-parametrit."""
    _tarkista_haku(lahto, kohde, pvm)
    return {
        "departureAirportIataCode": lahto.upper(),
        "arrivalAirportIataCode": kohde.upper(),
        "outboundDepartureDateFrom": pvm,
        "outboundDepartureDateTo": pvm,
        "currency": valuutta.upper(),
        "limit": "50",
    }


def parsii_ryanair(
    vastaus,
    valuutta: str = "EUR",
    kieli: str = "fi",
    yhdensuunta: bool = True,
) -> list[dict]:
    """Muunna Ryanairin farfnd-vastaus samaan muotoon kuin Google-tulokset."""
    from datetime import datetime

    if isinstance(vastaus, str):
        try:
            vastaus = json.loads(vastaus)
        except ValueError:
            raise RakenneVirhe("Ryanair palautti virheellisen vastauksen.") from None
    if not isinstance(vastaus, dict):
        raise RakenneVirhe("Ryanair palautti virheellisen vastauksen.")

    tulos = []
    for rivi in vastaus.get("fares") or []:
        if not isinstance(rivi, dict):
            continue
        out = rivi.get("outbound")
        if not isinstance(out, dict):
            continue
        hinta_raaka = (out.get("price") or {}).get("value")
        try:
            hinta = float(hinta_raaka)
        except (TypeError, ValueError):
            continue
        if hinta.is_integer():
            hinta = int(hinta)
        lahtoaika = str(out.get("departureDate") or "")
        saapumisaika = str(out.get("arrivalDate") or "")
        if len(lahtoaika) < 16 or len(saapumisaika) < 16:
            continue
        try:
            kesto_min = int(
                round(
                    (
                        datetime.fromisoformat(saapumisaika)
                        - datetime.fromisoformat(lahtoaika)
                    ).total_seconds()
                    / 60
                )
            )
        except ValueError:
            kesto_min = 0

        lento_nro = str(out.get("flightNumber") or "")
        numerot = []
        if lento_nro:
            numerot.append(f"{lento_nro[:2]} {lento_nro[2:]}".strip())

        tulos.append(
            {
                "hinta": hinta,
                "valuutta": valuutta,
                "lennot_yht": "Ryanair",
                "lahto": f"{lahtoaika[:10]} {lahtoaika[11:16]}",
                "saapuminen": saapumisaika[11:16],
                "kesto_min": kesto_min,
                "vaihdot": 0,
                "co2_g": None,
                "lennot": numerot,
                "varauslinkki": None,
            }
        )
    return tulos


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
    return len(osuma.group(1)) > 1000 and "errorHasStatus: true" not in osuma.group(1)


def _hae_html_sync(params: dict[str, str]) -> str:
    """Hae HTML Google Flightsista primp-paketilla (komentorivikaytto)."""
    import primp

    # Google estää nopeat peräkkäiset haut: yritä muutama kerta tuoreella istunnolla.
    # Uusi primp.Client tyhjentää evästeet, joten jäljelle jäävät vain consent-evästeet.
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
                viimeisin = RakenneVirhe(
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
            # FLI-repon tapaan varmistussivun tai tyhjän kuoren jälkeen yritetään
            # pian uudelleen tuoreilla evästeillä.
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
            html, valuutta, kieli, paluu is None, aikuisia, luotto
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
    print(
        f"{len(lennot)} vaihtoehtoa, halvin {jarjestetyt[0]['hinta']} "
        f"{jarjestetyt[0]['valuutta']}\n"
    )
    for x in jarjestetyt:
        numerot = ", ".join(x.get("lennot") or [])
        rivi = (
            f"{x['hinta']:>7} {x['valuutta']}  {x['lahto']}  {x['kesto_min']:>4} min  "
            f"{x['vaihdot']} vaihtoa  {x['lennot_yht']}"
        )
        if numerot:
            rivi += f"  {numerot}"
        print(rivi)
    halvin_linkki = jarjestetyt[0].get("varauslinkki")
    if halvin_linkki:
        print(f"\nVarauslinkki (halvin): {halvin_linkki}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
