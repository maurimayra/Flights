#!/usr/bin/env python3
"""Hae lentojen hinnat Google Flightsista ilman API-avainta.

Kaytto:
    python hae_lennot.py HEL BCN 2027-02-10
    python hae_lennot.py HEL BCN 2027-02-10 --return 2027-02-17 --max 3 --json

Menetelma: Google Flightsin julkinen haku (tfs-protobuf-parametri) + HTML-vastauksen
parsinta. Ei API-avainta, ei selainta. Ei myoskaan mitaan virallista tukea: Google voi
muuttaa sivuansa tai estaa IP-osoitteen.

Haku parametrien rakennus (rakenna_params) ja tulosten parsinta (parsii) on puhdasta
Pythonia, joten samaa koodia voi kayttaa myos Cloudflare-workerissa (worker.py).
Komentorivikaytto tarvitsee primp-paketin HTTP-pyyntoihin.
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


# Merkit, joista esto- tai consent-sivun tunnistaa.
_ESTON_MERKIT = (
    "unusual traffic",
    "systems have detected",
    "captcha",
    "/sorry/index",
    "consent.google",
    "before you continue to google",
)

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
    if any(m in ala for m in _ESTON_MERKIT):
        return EstoVirhe("Google palautti esto- tai consent-sivun.")
    if "too many requests" in ala or "quota exceeded" in ala:
        return RateLimitVirhe("Google rajoitti pyyntoja.")
    return RakenneVirhe(
        "Google palautti sivun ilman hakutuloksia. Uusi selainversio voi ladata "
        "tulokset vasta selaimessa, tai sivun rakenne muuttui."
    )


def parsii(
    html: str,
    valuutta: str = "EUR",
    kieli: str = "fi",
    yhdensuunta: bool = True,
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

    try:
        payload = json.loads(data)
        rivit = payload[3][0]
    except (IndexError, TypeError, KeyError, ValueError):
        raise RakenneVirhe(
            "Google palautti sivun ilman hakutuloksia. Uusi selainversio voi ladata "
            "tulokset vasta selaimessa, tai sivun rakenne muuttui."
        ) from None
    if rivit is None:
        return []

    tulos = []
    for k in rivit:
        flight = k[0]
        price = k[1][0][1]
        airlines = flight[1]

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
            osat.append(
                {
                    "lahto_aika": _parse_aika(single_flight[8]),
                    "lahto_pvm": tuple(single_flight[20]),
                    "saapuminen_aika": _parse_aika(single_flight[10]),
                    "kesto": single_flight[11],
                    "lahto_koodi": single_flight[3] or "",
                    "kohde_koodi": single_flight[6] or "",
                    "lentoyhtio": str(koodi),
                    "lentonumero": str(numero),
                }
            )

        extras = flight[22]
        carbon = extras[7]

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
                    jalat, valuutta=valuutta, kieli=kieli
                )

        tulos.append(
            {
                "hinta": price,
                "valuutta": valuutta,
                "lennot_yht": "/".join(airlines),
                "lahto": f"{pvm_teksti} {aika[0]:02d}:{aika[1]:02d}".strip(),
                "saapuminen": f"{tulo_aika[0]:02d}:{tulo_aika[1]:02d}",
                "kesto_min": eka["kesto"],
                "vaihdot": len(osat) - 1,
                "co2_g": carbon,
                "lennot": lennot,
                "varauslinkki": varauslinkki,
            }
        )
    return tulos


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
    viimeisin: HakuVirhe | None = None
    for yritys in range(3):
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
        status = getattr(vastaus, "status_code", 200)
        if status == 429:
            viimeisin = RateLimitVirhe("Google rajoitti pyyntoja (HTTP 429). Odota hetki.")
        elif status >= 400:
            viimeisin = EstoVirhe(f"Google esti pyynnon (HTTP {status}).")
        elif _on_hakutulos(vastaus.text):
            return vastaus.text
        else:
            viimeisin = _syy_tyhjasta(vastaus.text)
        if yritys < 2:
            time.sleep(5 * (yritys + 1))

    raise viimeisin or RakenneVirhe("Google ei palauttanut hakutuloksia.")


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
    html = _hae_html_sync(params)
    return parsii(html, valuutta, kieli, paluu is None)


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
        f"{len(lennot)} vaihtoehtoa, halvin {jarjestetyt[0]['hinta']} {a.valuutta}\n"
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
