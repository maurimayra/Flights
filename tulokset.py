"""Lentotulosten yhteiset kentät ja varahakujen parserit."""
import json
import math
import re
from datetime import date, datetime, timezone


def utc_aikaleima() -> str:
    """Palauta nykyinen UTC-aikaleima muodossa YYYY-MM-DDTHH:MM:SSZ."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hinnan_ika_min(haettu, nyt=None) -> int:
    """Laske hinnan ikä minuutteina haetun ajan ja nykyhetken erotuksesta."""
    if not isinstance(haettu, str) or not haettu:
        return 0
    try:
        hetki = datetime.fromisoformat(haettu.replace("Z", "+00:00"))
    except ValueError:
        return 0
    if hetki.tzinfo is None:
        hetki = hetki.replace(tzinfo=timezone.utc)
    vertailu = nyt if nyt is not None else datetime.now(timezone.utc)
    if isinstance(vertailu, str):
        try:
            vertailu = datetime.fromisoformat(vertailu.replace("Z", "+00:00"))
        except ValueError:
            return 0
    if not isinstance(vertailu, datetime):
        return 0
    if vertailu.tzinfo is None:
        vertailu = vertailu.replace(tzinfo=timezone.utc)
    return max(0, int((vertailu - hetki).total_seconds() // 60))


def _haettuaika(haettu=None) -> str:
    if isinstance(haettu, str) and haettu.strip():
        return haettu.strip()
    return utc_aikaleima()


def _pvm_muoto(pvm) -> str | None:
    if not isinstance(pvm, (list, tuple)) or len(pvm) < 3:
        return None
    osat = pvm[:3]
    if not all(isinstance(x, int) and not isinstance(x, bool) for x in osat):
        return None
    try:
        return date(osat[0], osat[1], osat[2]).isoformat()
    except ValueError:
        return None


def _aika_pvm_sta(pvm, aika) -> str:
    pvm_teksti = _pvm_muoto(pvm)
    if not pvm_teksti or aika is None:
        return ""
    if not isinstance(aika, (list, tuple)) or len(aika) < 2:
        return ""
    tunti, minuutti = aika[0], aika[1]
    if (
        isinstance(tunti, bool)
        or isinstance(minuutti, bool)
        or not isinstance(tunti, int)
        or not isinstance(minuutti, int)
        or not (0 <= tunti <= 23 and 0 <= minuutti <= 59)
    ):
        return ""
    return f"{pvm_teksti} {tunti:02d}:{minuutti:02d}"


def _kelvollinen_koodi(arvo) -> bool:
    return isinstance(arvo, str) and re.fullmatch(r"[A-Z]{3}", arvo) is not None


def _kelvollinen_aika(arvo) -> bool:
    if not isinstance(arvo, str):
        return False
    try:
        datetime.strptime(arvo, "%Y-%m-%d %H:%M")
    except ValueError:
        return False
    return True


def _aikaero_min(lahto: str, saapuminen: str) -> int:
    if not _kelvollinen_aika(lahto) or not _kelvollinen_aika(saapuminen):
        return 0
    alku = datetime.strptime(lahto, "%Y-%m-%d %H:%M")
    loppu = datetime.strptime(saapuminen, "%Y-%m-%d %H:%M")
    ero = int((loppu - alku).total_seconds() // 60)
    return max(0, ero)


def _jalkojen_kesto(jalat) -> int:
    """Laske jalkojen matka-aika minuutteina: lennot ja vaihdot yhteensa."""
    if not isinstance(jalat, (list, tuple)) or not jalat:
        return 0
    yhteensa = 0
    for i, jalka in enumerate(jalat):
        if not isinstance(jalka, dict):
            continue
        kesto = jalka.get("kesto_min")
        if (
            isinstance(kesto, (int, float))
            and not isinstance(kesto, bool)
            and kesto > 0
        ):
            yhteensa += int(round(kesto))
        if i > 0:
            edellinen = jalat[i - 1] if isinstance(jalat[i - 1], dict) else {}
            yhteensa += _aikaero_min(
                edellinen.get("saapuminen", ""), jalka.get("lahto", "")
            )
    return yhteensa


def _lentojalka(
    lahto_koodi,
    kohde_koodi,
    lahto,
    saapuminen,
    kesto_min,
    lentoyhtio,
    lentonumero,
) -> dict:
    """Rakenna yhden lentojalan tiedot tulokseen."""
    lahto_teksti = str(lahto or "").strip()
    saapumis_teksti = str(saapuminen or "").strip()
    if isinstance(kesto_min, bool):
        kesto = 0
    else:
        try:
            kesto = int(round(float(kesto_min)))
        except (TypeError, ValueError, OverflowError):
            kesto = 0
    if kesto <= 0:
        kesto = _aikaero_min(lahto_teksti, saapumis_teksti)
    return {
        "lahto_koodi": str(lahto_koodi or "").strip().upper(),
        "kohde_koodi": str(kohde_koodi or "").strip().upper(),
        "lahto": lahto_teksti,
        "saapuminen": saapumis_teksti,
        "kesto_min": kesto,
        "lentoyhtio": str(lentoyhtio or "").strip(),
        "lentonumero": str(lentonumero or "").strip(),
    }


def _teksti_aika(arvo) -> str:
    teksti = str(arvo or "")
    if len(teksti) >= 16 and teksti[10] in ("T", " "):
        return f"{teksti[:10]} {teksti[11:16]}"
    return ""


def _kesto_sekunneista(arvo) -> int:
    if isinstance(arvo, bool):
        return 0
    try:
        sekunnit = float(arvo)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(sekunnit) or sekunnit <= 0:
        return 0
    return int(round(sekunnit / 60))


def _kiwi_jalka(segmentti: dict) -> dict:
    if not isinstance(segmentti, dict):
        segmentti = {}
    src = segmentti.get("source") or {}
    dst = segmentti.get("destination") or {}
    if not isinstance(src, dict):
        src = {}
    if not isinstance(dst, dict):
        dst = {}
    src_st = src.get("station") or {}
    dst_st = dst.get("station") or {}
    if not isinstance(src_st, dict):
        src_st = {}
    if not isinstance(dst_st, dict):
        dst_st = {}
    carrier = segmentti.get("carrier") or {}
    if not isinstance(carrier, dict):
        carrier = {}
    lahto = _teksti_aika(src.get("localTime"))
    saapuminen = _teksti_aika(dst.get("localTime"))
    kesto = _kesto_sekunneista(segmentti.get("duration"))
    if kesto <= 0:
        kesto = _aikaero_min(lahto, saapuminen)
    return _lentojalka(
        src_st.get("code") or "",
        dst_st.get("code") or "",
        lahto,
        saapuminen,
        kesto,
        carrier.get("code") or "",
        segmentti.get("code") or "",
    )


def _kelvollinen_aikaleima(arvo) -> bool:
    if not isinstance(arvo, str):
        return False
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", arvo) is None:
        return False
    try:
        datetime.strptime(arvo, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return False
    return True


def merkitse_julkaisukelpoisuus(tulos: dict, vaadi_paluu: bool = False) -> dict:
    """Merkitse tulos julkaisukelpoiseksi tai listaa puuttuvat kentät."""
    puutteet: list[str] = []

    def lisaa(kentta: str) -> None:
        if kentta not in puutteet:
            puutteet.append(kentta)

    hinta = tulos.get("hinta")
    if isinstance(hinta, bool) or not isinstance(hinta, (int, float)) or hinta <= 0:
        lisaa("hinta")
    for kentta in ("valuutta", "lahde"):
        arvo = tulos.get(kentta)
        if not isinstance(arvo, str) or not arvo.strip():
            lisaa(kentta)
    haettu = tulos.get("haettu")
    if not _kelvollinen_aikaleima(haettu):
        lisaa("haettu")
    for kentta in ("lahto", "saapuminen"):
        if not _kelvollinen_aika(tulos.get(kentta)):
            lisaa(kentta)
    kesto = tulos.get("kesto_min")
    if isinstance(kesto, bool) or not isinstance(kesto, (int, float)) or kesto <= 0:
        lisaa("kesto_min")
    vaihdot = tulos.get("vaihdot")
    if isinstance(vaihdot, bool) or not isinstance(vaihdot, int) or vaihdot < 0:
        lisaa("vaihdot")
    for kentta in ("lahto_koodi", "kohde_koodi"):
        if not _kelvollinen_koodi(tulos.get(kentta)):
            lisaa(kentta)
    oma = tulos.get("omatoimivaihto")
    if oma is not None and not isinstance(oma, bool):
        lisaa("omatoimivaihto")

    osat = tulos.get("osat")
    if not isinstance(osat, list) or not osat:
        lisaa("osat")
    else:
        for osa in osat:
            if not isinstance(osa, dict):
                lisaa("osat")
                continue
            for kentta in ("lahto_koodi", "kohde_koodi"):
                if not _kelvollinen_koodi(osa.get(kentta)):
                    lisaa(f"osat.{kentta}")
            for kentta in ("lahto", "saapuminen"):
                if not _kelvollinen_aika(osa.get(kentta)):
                    lisaa(f"osat.{kentta}")
            osan_kesto = osa.get("kesto_min")
            if (
                isinstance(osan_kesto, bool)
                or not isinstance(osan_kesto, (int, float))
                or osan_kesto <= 0
            ):
                lisaa("osat.kesto_min")
            for kentta in ("lentoyhtio", "lentonumero"):
                arvo = osa.get(kentta)
                if not isinstance(arvo, str) or not arvo.strip():
                    lisaa(f"osat.{kentta}")

    if vaadi_paluu:
        menopaluu = tulos.get("menopaluu")
        if (
            not isinstance(menopaluu, dict)
            or not isinstance(menopaluu.get("meno"), list)
            or not menopaluu.get("meno")
            or not isinstance(menopaluu.get("paluu"), list)
            or not menopaluu.get("paluu")
        ):
            lisaa("menopaluu")

    tulos["julkaisukelpoinen"] = not puutteet
    tulos["puutteet"] = puutteet
    return tulos


def _menopaluun_jako(jalat: list[dict], kohde: str | None) -> int | None:
    """Etsi menopaluun paluun alkukohta: ensimmäinen jalka, joka saapuu kohteeseen."""
    if len(jalat) < 2:
        return None
    kohde = str(kohde or "").strip().upper()
    if not _kelvollinen_koodi(kohde):
        return None
    for i, jalka in enumerate(jalat):
        if i < len(jalat) - 1 and jalka.get("kohde_koodi") == kohde:
            return i + 1
    return None


def _kiwi_segmentit(sector) -> list[dict]:
    if not isinstance(sector, dict):
        return []
    segmentit = []
    for x in sector.get("sectorSegments") or []:
        if not isinstance(x, dict):
            continue
        segmentti = x.get("segment")
        segmentit.append(segmentti if isinstance(segmentti, dict) else {})
    return segmentit


def _kiwi_hinta(it: dict):
    try:
        raaka = it["price"]["amount"]
        if isinstance(raaka, bool):
            return None
        amount = float(raaka)
    except (KeyError, TypeError, ValueError):
        return None
    if not math.isfinite(amount):
        return None
    return int(amount) if amount.is_integer() else amount


def parsii_kiwi(
    vastaus,
    valuutta: str = "EUR",
    kieli: str = "fi",
    yhdensuunta: bool = True,
    aikuisia: int = 1,
    luotto: str = "economy",
    *,
    haettu: str | None = None,
) -> list[dict]:
    """Muunna Kiwi.comin GraphQL-vastaus samaan muotoon kuin Google-tulokset."""
    from hae_lennot import RakenneVirhe, rakenna_varauslinkki

    haettu_iso = _haettuaika(haettu)
    ika_min = hinnan_ika_min(haettu_iso)
    if isinstance(vastaus, str):
        try:
            vastaus = json.loads(vastaus)
        except ValueError:
            raise RakenneVirhe("Kiwi-varahaku palautti virheellisen vastauksen.") from None
    if not isinstance(vastaus, dict):
        raise RakenneVirhe("Kiwi-varahaku palautti virheellisen vastauksen.")

    virheet = vastaus.get("errors")
    if virheet:
        eka = virheet[0] if isinstance(virheet, list) else virheet
        viesti = eka.get("message") if isinstance(eka, dict) else eka
        raise RakenneVirhe(f"Kiwi-varahaku palautti virheen: {viesti}")

    avain = "onewayItineraries" if yhdensuunta else "returnItineraries"
    data = vastaus.get("data")
    osio = data.get(avain) if isinstance(data, dict) else None
    if not isinstance(osio, dict) or osio.get("__typename") != "Itineraries":
        viesti = (
            osio.get("error") if isinstance(osio, dict) else None
        ) or "tuntematon virhe"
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
        varaus_jalat: list[dict] = []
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
            varaus_jalat.append(
                {
                    "lahto": src_st.get("code") or "",
                    "kohde": dst_st.get("code") or "",
                    "pvm": aika[:10],
                    "lentoyhtio": yhtiö,
                    "lentonumero": numero,
                }
            )

        varauslinkki = None
        if yhdensuunta and all(j["lahto"] and j["kohde"] and j["pvm"] and j["lentoyhtio"] and j["lentonumero"] for j in varaus_jalat):
            try:
                varauslinkki = rakenna_varauslinkki(
                    varaus_jalat,
                    valuutta=valuutta,
                    kieli=kieli,
                    aikuisia=aikuisia,
                    luotto=luotto,
                )
            except ValueError:
                varauslinkki = None

        try:
            kesto_min = int(round(float(it.get("duration") or 0) / 60))
        except (TypeError, ValueError, OverflowError):
            kesto_min = 0
        if yhdensuunta:
            vaihdot = len(osat) - 1
            ulos_jalat = [_kiwi_jalka(s) for s in osat]
            paluu_jalat: list[dict] = []
        else:
            vaihdot = max(len(ulos) - 1, len(paluu_osat) - 1)
            ulos_jalat = [_kiwi_jalka(s) for s in ulos]
            paluu_jalat = [_kiwi_jalka(s) for s in paluu_osat]
        jalat = ulos_jalat + paluu_jalat
        if kesto_min <= 0:
            if yhdensuunta:
                kesto_min = _jalkojen_kesto(ulos_jalat)
            else:
                kesto_min = (
                    _jalkojen_kesto(ulos_jalat) + _jalkojen_kesto(paluu_jalat)
                )
        menopaluu = (
            None
            if yhdensuunta
            else {"meno": ulos_jalat, "paluu": paluu_jalat}
        )
        if yhdensuunta:
            omatoimivaihto = False if len(ulos_jalat) <= 1 else None
        else:
            omatoimivaihto = (
                False
                if len(ulos_jalat) <= 1 and len(paluu_jalat) <= 1
                else None
            )
        lahto_koodi = jalat[0]["lahto_koodi"] if jalat else ""
        if not yhdensuunta and ulos_jalat:
            kohde_koodi = ulos_jalat[-1]["kohde_koodi"]
        elif jalat:
            kohde_koodi = jalat[-1]["kohde_koodi"]
        else:
            kohde_koodi = ""

        tulos.append(
            merkitse_julkaisukelpoisuus(
                {
                    "hinta": hinta,
                    "valuutta": valuutta,
                    "lennot_yht": "/".join(dict.fromkeys(nimet)),
                    "lahto": f"{alku_aika[:10]} {alku_aika[11:16]}",
                    "saapuminen": f"{tulo_aika[:10]} {tulo_aika[11:16]}",
                    "kesto_min": kesto_min,
                    "vaihdot": vaihdot,
                    "co2_g": None,
                    "lennot": numerot,
                    "varauslinkki": varauslinkki,
                    "lahde": "kiwi",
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
    return tulos


def parsii_ryanair(
    vastaus,
    valuutta: str = "EUR",
    kieli: str = "fi",
    yhdensuunta: bool = True,
    *,
    haettu: str | None = None,
) -> list[dict]:
    """Muunna Ryanairin farfnd-vastaus samaan muotoon kuin Google-tulokset."""
    from hae_lennot import RakenneVirhe

    haettu_iso = _haettuaika(haettu)
    ika_min = hinnan_ika_min(haettu_iso)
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
        hinta_osio = out.get("price")
        hinta_raaka = (
            hinta_osio.get("value") if isinstance(hinta_osio, dict) else None
        )
        if isinstance(hinta_raaka, bool):
            continue
        try:
            hinta = float(hinta_raaka)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(hinta):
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
        except (TypeError, ValueError):
            kesto_min = 0

        lento_nro = str(out.get("flightNumber") or "")
        yhtiö = lento_nro[:2] if lento_nro else ""
        numero = lento_nro[2:] if lento_nro else ""
        numerot = []
        if lento_nro:
            numerot.append(f"{yhtiö} {numero}".strip())

        lahto_kentta = out.get("departureAirport")
        kohde_kentta = out.get("arrivalAirport")
        lahto_koodi = (
            str(lahto_kentta.get("iataCode") or "")
            if isinstance(lahto_kentta, dict)
            else ""
        )
        kohde_koodi = (
            str(kohde_kentta.get("iataCode") or "")
            if isinstance(kohde_kentta, dict)
            else ""
        )
        lahto_teksti = f"{lahtoaika[:10]} {lahtoaika[11:16]}"
        saapumis_teksti = f"{saapumisaika[:10]} {saapumisaika[11:16]}"
        jalka = _lentojalka(
            lahto_koodi,
            kohde_koodi,
            lahto_teksti,
            saapumis_teksti,
            kesto_min,
            yhtiö,
            numero,
        )

        tulos.append(
            merkitse_julkaisukelpoisuus(
                {
                    "hinta": hinta,
                    "valuutta": valuutta,
                    "lennot_yht": "Ryanair",
                    "lahto": lahto_teksti,
                    "saapuminen": saapumis_teksti,
                    "kesto_min": kesto_min,
                    "vaihdot": 0,
                    "co2_g": None,
                    "lennot": numerot,
                    "varauslinkki": None,
                    "lahde": "ryanair",
                    "haettu": haettu_iso,
                    "hinnan_ika_min": ika_min,
                    "omatoimivaihto": False,
                    "lahto_koodi": jalka["lahto_koodi"],
                    "kohde_koodi": jalka["kohde_koodi"],
                    "osat": [jalka],
                    "menopaluu": None,
                },
                vaadi_paluu=not yhdensuunta,
            )
        )
    return tulos
