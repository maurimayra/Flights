"""Valinnainen Playwright-varahaku komentoriville.

Hakee lentohinnat oikealla selaimella (Chromium) Skyscannerista, Momondosta ja
KAYAKista, kun Google, Kiwi ja Ryanair eivat palauta tuloksia. Moduuli on
erillinen lisays: Cloudflare-worker ei tarvitse sita eika se importoi tata
tiedostoa, ellei komentorivin hae() kokeile varahakua.

Asennus:
    pip install -r requirements-selain.txt
    playwright install chromium

Tukee vain yhdensuuntaisia lentoja, economy-luokkaa ja yhta aikuista, kuten
Ryanair-varahakukin.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from urllib.parse import quote

from hae_lennot import HakuVirhe, RakenneVirhe
from tulokset import hinnan_ika_min, merkitse_julkaisukelpoisuus, utc_aikaleima

# Sivujen osoitteet.
SKYSCANNER_URL = "https://www.skyscanner.fi/transport/flights/{lahto}/{kohde}/{pvm}/"
MOMONDO_URL = "https://www.momondo.fi/flight-search/{lahto}-{kohde}/{pvm}?sort=price_a"
KAYAK_URL = "https://www.kayak.com/flights/{lahto}-{kohde}/{pvm}?sort=price_a&curr={valuutta}"

# Sivujen tulosteiden valitsimet (Skyscanner ja KAYAK/Momondo).
SKYSCANNER_KORTTI = '[data-testid="ticket"]'
KAYAK_KORTTI = ".Fxw9-result-item-container"

# Sanat, joita ei pida tulkita lentoyhtion nimeksi KAYAK/Momondo-kortista.
_EI_LENTOYHTIO = {
    "ad", "details", "direct", "direct flight", "mainos", "nonstop",
    "omatoiminen vaihto", "self-transfer hack", "suora", "suora lento",
    # Yleisnimitykset omatoimivaihtokorteissa (usea lentoyhtio).
    "useita", "useita lentoyhtiöitä", "multiple airlines", "multiple carriers",
}

# Sivun valikkotekstien alut, joita ei pida tulkita lentoyhtioksi.
_EI_ALKU = re.compile(
    r"^(?:siirry|go to|vertaa|compare|track prices|seuraa hintoja|view deal|"
    r"view details|select|valitse|book|save|members)\b",
    re.IGNORECASE,
)

# Hintaluokkien nimet (esim. "Economy Superlight + Basic" tai "Standard")
# eivat ole lentoyhtioita.
_FAARALUOKKA = re.compile(
    r"^(?:economy|basic|premium|business|first|comfort|flex|light|superlight|plus|"
    r"standard)"
    r"(?:[\s+\-–]|$)",
    re.IGNORECASE,
)


def _pvm_tunnit(pvm: str) -> str:
    """Muunna 2027-02-10 muotoon 270210 (Skyscannerin URL)."""
    osat = pvm.split("-")
    if len(osat) == 3 and all(x.isdigit() for x in osat):
        return f"{osat[0][2:4]}{osat[1]}{osat[2]}"
    return pvm


def rakenna_skyscanner_url(lahto: str, kohde: str, pvm: str) -> str:
    return SKYSCANNER_URL.format(
        lahto=quote(lahto.lower()), kohde=quote(kohde.lower()), pvm=_pvm_tunnit(pvm)
    )


def rakenna_momondo_url(lahto: str, kohde: str, pvm: str) -> str:
    return MOMONDO_URL.format(
        lahto=quote(lahto.upper()), kohde=quote(kohde.upper()), pvm=quote(pvm)
    )


def rakenna_kayak_url(lahto: str, kohde: str, pvm: str, valuutta: str = "EUR") -> str:
    return KAYAK_URL.format(
        lahto=quote(lahto.upper()),
        kohde=quote(kohde.upper()),
        pvm=quote(pvm),
        valuutta=quote(valuutta.upper()),
    )


def _hinta_tekstista(teksti: str, valuutta: str = "EUR") -> tuple[float | int | None, str]:
    """Poimi viimeinen hinta ja paattele valuutta merkin perusteella."""
    eurot = re.findall(r"(\d[\d \u00a0.,]*?)[ \u00a0]*€", teksti)
    dollarit = re.findall(r"\$[ \u00a0]*(\d[\d.,]*)", teksti)
    if eurot:
        raaka = eurot[-1]
        loytyi = "EUR"
    elif dollarit:
        raaka = dollarit[-1]
        loytyi = "USD"
    else:
        return None, valuutta.upper()
    puhdas = raaka.replace("\u00a0", "").replace(" ", "")
    # Tuhaterottimet (esim. "1,027" tai "1.234") pois, desimaalipilkku pisteeksi.
    puhdas = re.sub(r"(?<=\d)[.,](?=\d{3}(?:[.,]|$))", "", puhdas).replace(",", ".")
    try:
        arvo = float(puhdas)
    except ValueError:
        return None, loytyi
    return (int(arvo) if arvo.is_integer() else arvo), loytyi


def _aika(hh: str, mm: str, ampm: str | None) -> tuple[int, int]:
    tunti = int(hh)
    if ampm:
        if ampm.lower() == "pm" and tunti < 12:
            tunti += 12
        elif ampm.lower() == "am" and tunti == 12:
            tunti = 0
    return tunti, int(mm)


def _kellonaika(tunti: int, minuutti: int) -> str:
    return f"{tunti:02d}:{minuutti:02d}"


def _saapumispaiva(pvm: str, paivia: int) -> str:
    try:
        return (date.fromisoformat(pvm) + timedelta(days=paivia)).isoformat()
    except ValueError:
        return pvm


def _paivasiirtyma(
    lahto_t: int, lahto_m: int, tulo_t: int, tulo_m: int, ilmoitettu: int | None
) -> int:
    """Laske saapumispäivän siirtymä: kortin +N tai kellonaikojen perusteella."""
    if ilmoitettu is not None:
        return ilmoitettu
    return 1 if tulo_t * 60 + tulo_m < lahto_t * 60 + lahto_m else 0


def _omatoimivaihto(teksti: str) -> bool:
    ala = teksti.lower()
    return "omatoiminen vaihto" in ala or "self-transfer" in ala


def _lentoyhtio_norm(arvo: str) -> str:
    arvo = arvo.strip(" \t\n–-")
    arvo = re.sub(r"\s+", " ", arvo)
    arvo = arvo.replace(" ja ", "/").replace(", ", "/").replace(" / ", "/")
    return arvo.strip("/")


def _skyscanner_yhtio(rivit: list[str]) -> str:
    """Poimi Skyscanner-kortin lentoyhtio."""
    for rivi in rivit:
        if "Lentovaihtoehto" in rivi:
            break
        if rivi.startswith("Lentoyhtiön"):
            continue
        if (
            rivi.lower() in _EI_LENTOYHTIO
            or _EI_ALKU.match(rivi)
            or _FAARALUOKKA.match(rivi)
        ):
            continue
        yhtiö = _lentoyhtio_norm(rivi.split("•")[0])
        if yhtiö:
            return yhtiö
    for rivi in rivit:
        if rivi.startswith("Lentoyhtiön"):
            return _lentoyhtio_norm(
                rivi.replace("Lentoyhtiön", "").replace("lento.", "")
            )
    return ""


def parsii_skyscanner(
    tekstit: list[str],
    pvm: str,
    valuutta: str = "EUR",
    *,
    lahto: str = "",
    kohde: str = "",
    haettu: str | None = None,
) -> list[dict]:
    """Muunna Skyscannerin tuloskorttien tekstit samaan muotoon kuin Google-tulokset."""
    haettu_iso = haettu or utc_aikaleima()
    ika_min = hinnan_ika_min(haettu_iso)
    tulos: list[dict] = []
    for teksti in tekstit:
        if not isinstance(teksti, str) or not teksti.strip():
            continue
        hinta, loytynyt_valuutta = _hinta_tekstista(teksti, valuutta)
        if hinta is None:
            continue

        ajat = re.findall(r"klo\s*(\d{1,2})[.:](\d{2})(?:\s*\+(\d+))?", teksti)
        if len(ajat) < 2:
            continue
        lahto_t, lahto_m = _aika(ajat[0][0], ajat[0][1], None)
        tulo_t, tulo_m = _aika(ajat[1][0], ajat[1][1], None)
        tulo_paivia = int(ajat[1][2]) if ajat[1][2] else None
        paivasiirtyma = _paivasiirtyma(
            lahto_t, lahto_m, tulo_t, tulo_m, tulo_paivia
        )

        kesto_min = 0
        kesto = re.search(
            r"kestää\s+(?:(\d+)\s*tunti(?:a)?(?:\s+(?:ja\s+)?(\d+)\s*min(?:uuttia)?)?"
            r"|(\d+)\s*min(?:uuttia)?)",
            teksti,
        )
        if kesto:
            if kesto.group(3) is not None:
                kesto_min = int(kesto.group(3))
            else:
                kesto_min = int(kesto.group(1)) * 60 + int(kesto.group(2) or 0)
        else:
            for rivi in teksti.splitlines():
                osuma = re.match(r"^\s*(\d+)\s*t(?:\s+(\d+)\s*min)?\s*$", rivi)
                if osuma:
                    kesto_min = int(osuma.group(1)) * 60 + int(osuma.group(2) or 0)
                    break

        vaihdot = None
        for rivi in teksti.splitlines():
            rivi = rivi.strip()
            osuma = re.match(r"^(\d+)\s+vaihto[ao]?$", rivi)
            if osuma:
                vaihdot = int(osuma.group(1))
                break
            if rivi in ("Suora", "suora"):
                vaihdot = 0
                break
        if vaihdot is None:
            if "Suora lento" in teksti:
                vaihdot = 0
            elif re.search(r"\byksi\s+pysähdys", teksti):
                vaihdot = 1
            else:
                osuma = re.search(r"(\d+)\s+pysähd", teksti)
                vaihdot = int(osuma.group(1)) if osuma else None

        rivit = [r.strip() for r in teksti.splitlines() if r.strip()]
        yhtiö = _skyscanner_yhtio(rivit)

        tulos.append(
            merkitse_julkaisukelpoisuus(
                {
                    "hinta": hinta,
                    "valuutta": loytynyt_valuutta,
                    "lennot_yht": yhtiö,
                    "lahto": f"{pvm} {_kellonaika(lahto_t, lahto_m)}",
                    "saapuminen": (
                        f"{_saapumispaiva(pvm, paivasiirtyma)} "
                        f"{_kellonaika(tulo_t, tulo_m)}"
                    ),
                    "kesto_min": kesto_min,
                    "vaihdot": vaihdot,
                    "co2_g": None,
                    "lennot": [],
                    "varauslinkki": None,
                    "lahde": "skyscanner",
                    "haettu": haettu_iso,
                    "hinnan_ika_min": ika_min,
                    "omatoimivaihto": _omatoimivaihto(teksti),
                    "lahto_koodi": str(lahto or "").strip().upper(),
                    "kohde_koodi": str(kohde or "").strip().upper(),
                    "osat": [],
                    "menopaluu": None,
                }
            )
        )
    return tulos


def _lentoyhtio_kortista(rivit: list[str]) -> str:
    """Poimi lentoyhtio KAYAK/Momondo-kortin riveista.

    Hylkaa sivun valikkotekstit ja erottaa pelkat lentokenttakoodit (HEL, BCN,
    AMS) lentoyhtioista, myos kun lentoyhtion nimi on pelkkia isoja kirjaimia
    (esim. KLM tai SAS).
    """
    kentat: set[str] = set()
    for i, rivi in enumerate(rivit):
        if re.search(r"lentoasema|airport", rivi, re.IGNORECASE):
            osuma = re.match(r"([A-Z]{3})(?=[A-ZÅÄÖ])", rivi)
            if osuma:
                kentat.add(osuma.group(1))
        osuma = re.fullmatch(r"([A-Z]{3})-([A-Z]{3})", rivi)
        if osuma:
            kentat.update(osuma.groups())
        if rivi == "-":
            if i > 0 and re.fullmatch(r"[A-Z]{3}", rivit[i - 1]):
                kentat.add(rivit[i - 1])
            if i + 1 < len(rivit) and re.fullmatch(r"[A-Z]{3}", rivit[i + 1]):
                kentat.add(rivit[i + 1])
        if re.fullmatch(r"[A-Z]{3}", rivi):
            edell = rivit[i - 1] if i > 0 else ""
            seuraava = rivit[i + 1] if i + 1 < len(rivit) else ""
            # Välilaskukenttä on vaihtoa edeltävän rivin yhteydessä tai ennen
            # välilaskun kuvausta. Lentoyhtiö (esim. KLM) on ennen "1 stop" -riviä.
            if re.search(
                r"\b(?:välilasku\w*|stop\w*|pysähdy\w*|layover)\b",
                edell,
                re.IGNORECASE,
            ) or re.search(r"layover|välilasku", seuraava, re.IGNORECASE):
                kentat.add(rivi)

    kirjavat: list[str] = []
    isot: list[str] = []
    for rivi in rivit:
        if (
            rivi.lower() in _EI_LENTOYHTIO
            or _EI_ALKU.match(rivi)
            or _FAARALUOKKA.match(rivi)
        ):
            continue
        if len(rivi) > 60 or any(ch.isdigit() for ch in rivi):
            continue
        if "€" in rivi or "$" in rivi or ":" in rivi:
            continue
        if re.search(
            r"lentoasema|airport|terminal|terminaali|vaihto|layover|self-transfer|"
            r"transfer",
            rivi,
            re.IGNORECASE,
        ):
            continue
        if re.fullmatch(r"[A-ZÅÄÖ]{2,4}", rivi):
            if rivi not in kentat:
                isot.append(rivi)
            continue
        if re.fullmatch(r"[A-Z]{3}-[A-Z]{3}", rivi):
            continue
        if re.fullmatch(r"[A-Za-zÅÄÖåäö][\w .,&'’()\-/]+", rivi):
            if not re.search(r"[a-zäöüåé]", rivi):
                continue
            kirjavat.append(_lentoyhtio_norm(rivi))
    if kirjavat:
        for yhtiö in kirjavat:
            if "/" in yhtiö:
                return yhtiö
        return kirjavat[-1]
    if isot:
        return isot[0]
    return ""


def parsii_kayak_perhe(
    tekstit: list[str],
    pvm: str,
    valuutta: str = "EUR",
    lahde: str = "kayak",
    *,
    lahto: str = "",
    kohde: str = "",
    haettu: str | None = None,
) -> list[dict]:
    """Muunna KAYAKin tai Momondon tuloskorttien tekstit samaan muotoon."""
    haettu_iso = haettu or utc_aikaleima()
    ika_min = hinnan_ika_min(haettu_iso)
    tulos: list[dict] = []
    for teksti in tekstit:
        if not isinstance(teksti, str) or not teksti.strip():
            continue
        ala = teksti.lower()
        # Mainoskortit pois.
        if (
            "paid placement" in ala
            or "mainos" in ala
            or "| ad" in ala
            or "view deal" in ala
        ):
            continue
        hinta, loytynyt_valuutta = _hinta_tekstista(teksti, valuutta)
        if hinta is None:
            continue

        aika_osuma = re.search(
            r"(\d{1,2})[:.](\d{2})\s*(am|pm)?\s*[–\-—]\s*"
            r"(\d{1,2})[:.](\d{2})\s*(am|pm)?(?:\s*\+(\d+))?",
            teksti,
            re.IGNORECASE,
        )
        if not aika_osuma:
            continue
        lahto_t, lahto_m = _aika(
            aika_osuma.group(1), aika_osuma.group(2), aika_osuma.group(3)
        )
        tulo_t, tulo_m = _aika(
            aika_osuma.group(4), aika_osuma.group(5), aika_osuma.group(6)
        )
        tulo_paivia = int(aika_osuma.group(7)) if aika_osuma.group(7) else None
        paivasiirtyma = _paivasiirtyma(
            lahto_t, lahto_m, tulo_t, tulo_m, tulo_paivia
        )

        rivit = [r.strip() for r in teksti.splitlines() if r.strip()]

        kesto_min = 0
        kestot: list[int] = []
        for rivi in rivit:
            osuma = re.match(
                r"^(\d+)\s*(?:h|t)\s*(?:(\d+)\s*m(?:in)?)?$", rivi, re.IGNORECASE
            )
            if osuma:
                kestot.append(int(osuma.group(1)) * 60 + int(osuma.group(2) or 0))
        if kestot:
            kesto_min = max(kestot)
        else:
            osuma = re.search(r"(\d+)\s*(?:h|t)\s*(?:(\d+)\s*m)?", teksti)
            if osuma:
                kesto_min = int(osuma.group(1)) * 60 + int(osuma.group(2) or 0)

        vaihdot = None
        loytyi_vaihdot = False
        for rivi in rivit:
            osuma = re.match(
                r"^(\d+)\s+(?:välilasku\w*|stop\w*|pysähdy\w*)$", rivi, re.IGNORECASE
            )
            if osuma:
                vaihdot = int(osuma.group(1))
                loytyi_vaihdot = True
                break
            if rivi.lower() in ("nonstop", "suora", "suora lento", "direct"):
                vaihdot = 0
                loytyi_vaihdot = True
                break
        if not loytyi_vaihdot:
            osuma = re.search(
                r"\b(\d+)\s+(?:välilasku\w*|stop\w*|pysähdy\w*)", teksti, re.IGNORECASE
            )
            if osuma:
                vaihdot = int(osuma.group(1))

        yhtiö = _lentoyhtio_kortista(rivit)

        tulos.append(
            merkitse_julkaisukelpoisuus(
                {
                    "hinta": hinta,
                    "valuutta": loytynyt_valuutta,
                    "lennot_yht": yhtiö,
                    "lahto": f"{pvm} {_kellonaika(lahto_t, lahto_m)}",
                    "saapuminen": (
                        f"{_saapumispaiva(pvm, paivasiirtyma)} "
                        f"{_kellonaika(tulo_t, tulo_m)}"
                    ),
                    "kesto_min": kesto_min,
                    "vaihdot": vaihdot,
                    "co2_g": None,
                    "lennot": [],
                    "varauslinkki": None,
                    "lahde": lahde,
                    "haettu": haettu_iso,
                    "hinnan_ika_min": ika_min,
                    "omatoimivaihto": _omatoimivaihto(teksti),
                    "lahto_koodi": str(lahto or "").strip().upper(),
                    "kohde_koodi": str(kohde or "").strip().upper(),
                    "osat": [],
                    "menopaluu": None,
                }
            )
        )
    return tulos


def parsii_momondo(
    tekstit: list[str],
    pvm: str,
    valuutta: str = "EUR",
    *,
    lahto: str = "",
    kohde: str = "",
    haettu: str | None = None,
) -> list[dict]:
    return parsii_kayak_perhe(
        tekstit, pvm, valuutta, "momondo", lahto=lahto, kohde=kohde, haettu=haettu
    )


def parsii_kayak(
    tekstit: list[str],
    pvm: str,
    valuutta: str = "EUR",
    *,
    lahto: str = "",
    kohde: str = "",
    haettu: str | None = None,
) -> list[dict]:
    return parsii_kayak_perhe(
        tekstit, pvm, valuutta, "kayak", lahto=lahto, kohde=kohde, haettu=haettu
    )


def _hae_selaimella(url: str, valitsin: str, odotusaika_ms: int = 4000) -> list[str]:
    """Avaa sivun Chromiumilla ja palauta tuloskorttien tekstit."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        raise HakuVirhe(
            "Playwright ei ole asennettu. Asenna: pip install -r requirements-selain.txt"
        ) from e

    try:
        with sync_playwright() as p:
            # Tavallinen selainprofiili: ei automaatioliitteitä, aito
            # Chrome-kayttajatunniste ja ikkunan koko. Pelkka headless-oletus
            # joutuu helposti captchaan.
            asetukset = dict(
                headless=True,
                args=[
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-blink-features=AutomationControlled",
                ],
                ignore_default_args=["--enable-automation"],
            )
            try:
                # Uusi headless-tila kayttaa koko Chromiumia, joten selain ei
                # paljasta itseaan HeadlessChromeksi. Vanhempi Playwright
                # pudottaa tahan fallbackiin.
                selain = p.chromium.launch(channel="chromium", **asetukset)
            except Exception:  # noqa: BLE001
                selain = p.chromium.launch(**asetukset)
            versio = (selain.version or "131").split(".")[0]
            konteksti = selain.new_context(
                locale="fi-FI",
                user_agent=(
                    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    f"(KHTML, like Gecko) Chrome/{versio}.0.0.0 Safari/537.36"
                ),
                viewport={"width": 1440, "height": 900},
                timezone_id="Europe/Helsinki",
            )
            konteksti.add_init_script(
                "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});"
            )
            sivu = konteksti.new_page()
            try:
                sivu.goto(url, wait_until="domcontentloaded", timeout=60000)
                try:
                    sivu.wait_for_selector(valitsin, timeout=30000)
                except Exception:  # noqa: BLE001
                    pass
                sivu.wait_for_timeout(odotusaika_ms)
                tekstit = sivu.locator(valitsin).all_inner_texts()
            finally:
                selain.close()
        return tekstit
    except HakuVirhe:
        raise
    except Exception as e:  # noqa: BLE001
        raise HakuVirhe(f"Selainhaku epäonnistui: {e}") from None


def hae_skyscanner(lahto: str, kohde: str, pvm: str, valuutta: str = "EUR") -> list[dict]:
    url = rakenna_skyscanner_url(lahto, kohde, pvm)
    tekstit = _hae_selaimella(url, SKYSCANNER_KORTTI, 4000)
    return parsii_skyscanner(tekstit, pvm, valuutta, lahto=lahto, kohde=kohde)


def hae_momondo(lahto: str, kohde: str, pvm: str, valuutta: str = "EUR") -> list[dict]:
    url = rakenna_momondo_url(lahto, kohde, pvm)
    tekstit = _hae_selaimella(url, KAYAK_KORTTI, 6000)
    return parsii_momondo(tekstit, pvm, valuutta, lahto=lahto, kohde=kohde)


def hae_kayak(
    lahto: str, kohde: str, pvm: str, valuutta: str = "EUR"
) -> list[dict]:
    url = rakenna_kayak_url(lahto, kohde, pvm, valuutta)
    tekstit = _hae_selaimella(url, KAYAK_KORTTI, 6000)
    return parsii_kayak(tekstit, pvm, valuutta, lahto=lahto, kohde=kohde)


def hae_selain(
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
    """Kokeile selainvarahakua: Skyscanner, Momondo ja KAYAK järjestyksessä."""
    if luotto != "economy":
        raise RakenneVirhe("Selainvarahaku tukee vain economy-luokkaa.")
    if paluu:
        raise RakenneVirhe("Selainvarahaku tukee vain yhdensuuntaisia lentoja.")
    if aikuisia != 1:
        raise RakenneVirhe("Selainvarahaku tukee vain yhtä aikuista.")

    virheet: list[str] = []
    for nimi, funktio in (
        ("Skyscanner", hae_skyscanner),
        ("Momondo", hae_momondo),
        ("KAYAK", hae_kayak),
    ):
        try:
            tulos = funktio(lahto, kohde, pvm, valuutta)
        except Exception as e:  # noqa: BLE001
            virheet.append(f"{nimi}: {e}")
            continue
        if tulos:
            if max_stops is not None:
                tulos = [
                    x
                    for x in tulos
                    if isinstance(x.get("vaihdot"), int)
                    and not isinstance(x.get("vaihdot"), bool)
                    and x["vaihdot"] <= max_stops
                ]
            if tulos:
                return tulos
        virheet.append(f"{nimi}: ei tuloksia")
    raise HakuVirhe("Selainvarahaku ei palauttanut tuloksia (" + "; ".join(virheet) + ").")
