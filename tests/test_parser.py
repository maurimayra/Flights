import base64
import json
import unittest

import hae_lennot as h
import selain_haku as s


def pura_tfs(linkki):
    """Pura varauslinkin tfs-kentan ylimman tason protobuf-kentat."""
    tfs = linkki.split("tfs=")[1].split("&")[0]
    tfs += "=" * (-len(tfs) % 4)
    data = base64.urlsafe_b64decode(tfs)
    i = 0

    def varint():
        nonlocal i
        arvo = 0
        siirto = 0
        while True:
            b = data[i]
            i += 1
            arvo |= (b & 0x7F) << siirto
            if not (b & 0x80):
                return arvo
            siirto += 7

    kentat = []
    while i < len(data):
        tag = varint()
        kentta, wire = tag >> 3, tag & 7
        if wire == 0:
            kentat.append((kentta, varint()))
        elif wire == 2:
            pituus = varint()
            kentat.append((kentta, data[i : i + pituus]))
            i += pituus
        else:
            raise ValueError(f"Tuntematon protobuf-wire-tyyppi: {wire}")
    return kentat


def google_yksi(
    lahto_koodi="HEL",
    kohde_koodi="BCN",
    lahto_pvm=(2027, 2, 10),
    lahto_t=(7, 0),
    tulo_pvm=(2027, 2, 10),
    tulo_t=(12, 55),
    kesto=475,
    lentoyhtio="AY",
    lentonumero="1653",
):
    yksi = [None] * 23
    yksi[3] = lahto_koodi
    yksi[6] = kohde_koodi
    yksi[8] = list(lahto_t)
    yksi[10] = list(tulo_t)
    yksi[11] = kesto
    yksi[20] = list(lahto_pvm)
    yksi[21] = list(tulo_pvm)
    yksi[22] = [lentoyhtio, lentonumero]
    return yksi


def google_rivi(
    hinta=90,
    lentoyhtio="AY",
    lentonumero="1653",
    lahto_koodi="HEL",
    kohde_koodi="BCN",
    lahto_t=(7, 0),
    tulo_t=(12, 55),
    tulo_pvm=(2027, 2, 10),
    kesto=475,
    co2=120000,
    muut_jalat=None,
):
    flight = [None] * 23
    flight[1] = ["Finnair"]
    flight[2] = [
        google_yksi(
            lahto_koodi=lahto_koodi,
            kohde_koodi=kohde_koodi,
            lahto_t=lahto_t,
            tulo_pvm=tulo_pvm,
            tulo_t=tulo_t,
            kesto=kesto,
            lentoyhtio=lentoyhtio,
            lentonumero=lentonumero,
        ),
        *list(muut_jalat or []),
    ]
    flight[22] = [None] * 8
    flight[22][7] = co2
    return [flight, [[None, hinta]]]


def google_html(rivit):
    payload = [None, None, None, [rivit]]
    return '<script class="ds:1">data:' + json.dumps(payload) + ", sideChannel</script>"


class GoogleParserTest(unittest.TestCase):
    def test_yhdensuuntainen_tulos_ja_varauslinkki(self):
        tulos = h.parsii(google_html([google_rivi()]), "EUR", "fi", True)
        self.assertEqual(len(tulos), 1)
        r = tulos[0]
        self.assertEqual(r["hinta"], 90)
        self.assertEqual(r["valuutta"], "EUR")
        self.assertEqual(r["lennot_yht"], "Finnair")
        self.assertEqual(r["lahto"], "2027-02-10 07:00")
        self.assertEqual(r["saapuminen"], "2027-02-10 12:55")
        self.assertEqual(r["kesto_min"], 475)
        self.assertEqual(r["vaihdot"], 0)
        self.assertEqual(r["co2_g"], 120000)
        self.assertEqual(r["lennot"], ["AY 1653"])
        self.assertTrue(
            r["varauslinkki"].startswith(
                "https://www.google.com/travel/flights/booking?tfs="
            )
        )
        self.assertEqual(r["lahde"], "google")
        self.assertTrue(r["haettu"].endswith("Z"))
        self.assertIsInstance(r["hinnan_ika_min"], int)
        self.assertIs(r["omatoimivaihto"], False)
        self.assertEqual(r["lahto_koodi"], "HEL")
        self.assertEqual(r["kohde_koodi"], "BCN")
        self.assertEqual(
            r["osat"],
            [
                {
                    "lahto_koodi": "HEL",
                    "kohde_koodi": "BCN",
                    "lahto": "2027-02-10 07:00",
                    "saapuminen": "2027-02-10 12:55",
                    "kesto_min": 475,
                    "lentoyhtio": "AY",
                    "lentonumero": "1653",
                }
            ],
        )
        self.assertIsNone(r["menopaluu"])
        self.assertTrue(r["julkaisukelpoinen"])
        self.assertEqual(r["puutteet"], [])

    def test_saapuminen_sisaltaa_saapumispaivan(self):
        tulos = h.parsii(
            google_html(
                [
                    google_rivi(
                        lahto_t=(21, 45),
                        tulo_t=(9, 5),
                        tulo_pvm=(2027, 2, 11),
                        kesto=680,
                    )
                ]
            )
        )
        self.assertEqual(tulos[0]["lahto"], "2027-02-10 21:45")
        self.assertEqual(tulos[0]["saapuminen"], "2027-02-11 09:05")

    def test_varauslinkki_saillyttaa_aikuiset_ja_luokan(self):
        tulos = h.parsii(
            google_html([google_rivi()]),
            aikuisia=3,
            luotto="business",
        )
        kentat = pura_tfs(tulos[0]["varauslinkki"])
        self.assertEqual(sum(1 for n, _ in kentat if n == 8), 3)
        self.assertEqual([v for n, v in kentat if n == 9], [3])

    def test_menopaluulla_ei_ole_varauslinkkia(self):
        tulos = h.parsii(google_html([google_rivi()]), yhdensuunta=False)
        self.assertIsNone(tulos[0]["varauslinkki"])

    def test_rikkinainen_rivi_ohitetaan(self):
        rivit = [google_rivi(hinta=90), ["rikki"]]
        tulos = h.parsii(google_html(rivit))
        self.assertEqual(len(tulos), 1)
        self.assertEqual(tulos[0]["hinta"], 90)

    def test_kokonaan_rikkinainen_vastaus_nostaa_rakennevirheen(self):
        with self.assertRaises(h.RakenneVirhe):
            h.parsii(google_html([["rikki"]]))

    def test_tyhja_tulos_palauttaa_listan(self):
        self.assertEqual(h.parsii(google_html([])), [])

    def test_estosivu_tunnistetaan(self):
        with self.assertRaises(h.EstoVirhe):
            h.parsii("<html>unusual traffic from your network</html>")

    def test_ds1_skripti_ilman_dataa_nostaa_rakennevirheen(self):
        with self.assertRaises(h.RakenneVirhe):
            h.parsii('<script class="ds:1">foo</script>')

    def test_rivit_ei_lista_nostaa_rakennevirheen(self):
        html = (
            '<script class="ds:1">data:'
            + json.dumps([None, None, None, [5]])
            + ", sideChannel</script>"
        )
        with self.assertRaises(h.RakenneVirhe):
            h.parsii(html)

    def test_valilaskullinen_tulos_omatoimivaihto_tuntematon(self):
        toinen = google_yksi(
            lahto_koodi="STN",
            kohde_koodi="BCN",
            lahto_t=(14, 0),
            tulo_t=(17, 55),
            kesto=235,
            lentoyhtio="FR",
            lentonumero="123",
        )
        tulos = h.parsii(google_html([google_rivi(muut_jalat=[toinen])]))
        r = tulos[0]
        self.assertEqual(r["vaihdot"], 1)
        self.assertIsNone(r["omatoimivaihto"])
        self.assertEqual(len(r["osat"]), 2)
        self.assertEqual(r["osat"][1]["lahto_koodi"], "STN")
        self.assertEqual(r["kesto_min"], 775)
        self.assertTrue(r["julkaisukelpoinen"])

    def test_menopaluun_meno_ja_paluu_erikseen(self):
        paluu = google_yksi(
            lahto_koodi="BCN",
            kohde_koodi="HEL",
            lahto_pvm=(2027, 2, 17),
            lahto_t=(10, 0),
            tulo_pvm=(2027, 2, 17),
            tulo_t=(16, 0),
            kesto=360,
            lentoyhtio="AY",
            lentonumero="1654",
        )
        tulos = h.parsii(
            google_html([google_rivi(muut_jalat=[paluu])]),
            "EUR",
            "fi",
            False,
            lahto="HEL",
            kohde="BCN",
        )
        r = tulos[0]
        self.assertEqual(r["vaihdot"], 0)
        self.assertEqual(r["saapuminen"], "2027-02-17 16:00")
        self.assertEqual(r["kohde_koodi"], "BCN")
        self.assertEqual(r["kesto_min"], 835)
        self.assertEqual(len(r["osat"]), 2)
        self.assertEqual(len(r["menopaluu"]["meno"]), 1)
        self.assertEqual(len(r["menopaluu"]["paluu"]), 1)
        self.assertEqual(r["menopaluu"]["meno"][0]["lahto_koodi"], "HEL")
        self.assertEqual(r["menopaluu"]["paluu"][0]["kohde_koodi"], "HEL")
        self.assertIsNone(r["varauslinkki"])
        self.assertIs(r["omatoimivaihto"], False)
        self.assertTrue(r["julkaisukelpoinen"])

    def test_menopaluu_ilman_kohdetta_ei_ole_julkaisukelpoinen(self):
        paluu = google_yksi(
            lahto_koodi="BCN",
            kohde_koodi="HEL",
            lahto_pvm=(2027, 2, 17),
            tulo_pvm=(2027, 2, 17),
        )
        tulos = h.parsii(
            google_html([google_rivi(muut_jalat=[paluu])]), yhdensuunta=False
        )
        r = tulos[0]
        self.assertIsNone(r["menopaluu"])
        self.assertFalse(r["julkaisukelpoinen"])
        self.assertIn("menopaluu", r["puutteet"])

    def test_puutteellinen_tulos_merkitään_julkaisukelvottomaksi(self):
        rivi = google_rivi()
        rivi[0][2][0][22] = ["AY", None]
        r = h.parsii(google_html([rivi]))[0]
        self.assertFalse(r["julkaisukelpoinen"])
        self.assertIn("osat.lentonumero", r["puutteet"])
        self.assertNotIn("hinta", r["puutteet"])

    def test_hinnan_ika_lasketaan_haetusta_ajasta(self):
        self.assertEqual(
            h.hinnan_ika_min("2026-12-27T12:00:00Z", "2026-12-27T12:15:30Z"), 15
        )
        self.assertEqual(h.hinnan_ika_min("huono", "2026-12-27T12:15:30Z"), 0)
        tulos = h.parsii(
            google_html([google_rivi()]), haettu="2026-12-27T12:00:00Z"
        )
        self.assertEqual(tulos[0]["haettu"], "2026-12-27T12:00:00Z")
        self.assertIsInstance(tulos[0]["hinnan_ika_min"], int)
        self.assertGreaterEqual(tulos[0]["hinnan_ika_min"], 0)
        huono = h.parsii(google_html([google_rivi()]), haettu="2026-12-27")[0]
        self.assertFalse(huono["julkaisukelpoinen"])
        self.assertIn("haettu", huono["puutteet"])

    def test_puuttuva_aika_merkitään_eikä_keksitä(self):
        rivi = google_rivi()
        rivi[0][2][0][8] = None
        r = h.parsii(google_html([rivi]))[0]
        self.assertEqual(r["lahto"], "")
        self.assertFalse(r["julkaisukelpoinen"])
        self.assertIn("lahto", r["puutteet"])
        self.assertIn("osat.lahto", r["puutteet"])

    def test_puuttuva_saapumispaiva_sailyttaa_tuloksen(self):
        rivi = google_rivi()
        rivi[0][2][0][21] = None
        r = h.parsii(google_html([rivi]))[0]
        self.assertEqual(r["saapuminen"], "")
        self.assertFalse(r["julkaisukelpoinen"])
        self.assertIn("saapuminen", r["puutteet"])
        self.assertIn("osat.saapuminen", r["puutteet"])

    def test_keskiyon_aika_ei_ole_puuttuva(self):
        r = h.parsii(
            google_html([google_rivi(lahto_t=(None, None), kesto=775)])
        )[0]
        self.assertEqual(r["lahto"], "2027-02-10 00:00")
        self.assertTrue(r["julkaisukelpoinen"])


class KiwiJaRyanairParserTest(unittest.TestCase):
    def _kiwi_vastaus(self):
        return {
            "data": {
                "onewayItineraries": {
                    "__typename": "Itineraries",
                    "itineraries": [
                        {
                            "__typename": "ItineraryOneWay",
                            "id": "1",
                            "duration": 28500,
                            "price": {"amount": 74.0},
                            "sector": {
                                "sectorSegments": [
                                    {
                                        "segment": {
                                            "code": "9144",
                                            "carrier": {
                                                "code": "FR",
                                                "name": "Ryanair",
                                            },
                                            "source": {
                                                "localTime": "2027-02-10T21:45:00",
                                                "station": {"code": "HEL", "name": "Helsinki"},
                                            },
                                            "destination": {
                                                "localTime": "2027-02-10T22:55:00",
                                                "station": {"code": "STN", "name": "London"},
                                            },
                                        }
                                    },
                                    {
                                        "segment": {
                                            "code": "5361",
                                            "carrier": {
                                                "code": "W9",
                                                "name": "Wizz Air UK",
                                            },
                                            "source": {
                                                "localTime": "2027-02-11T07:10:00",
                                                "station": {"code": "STN", "name": "London"},
                                            },
                                            "destination": {
                                                "localTime": "2027-02-11T09:05:00",
                                                "station": {"code": "BCN", "name": "Barcelona"},
                                            },
                                        }
                                    },
                                ]
                            },
                        }
                    ],
                }
            }
        }

    def test_kiwi_parsinta_ja_varauslinkki(self):
        tulos = h.parsii_kiwi(
            json.dumps(self._kiwi_vastaus()), "EUR", "fi", True, aikuisia=2
        )
        self.assertEqual(len(tulos), 1)
        r = tulos[0]
        self.assertEqual(r["hinta"], 74)
        self.assertEqual(r["lennot_yht"], "Ryanair/Wizz Air UK")
        self.assertEqual(r["lennot"], ["FR 9144", "W9 5361"])
        self.assertEqual(r["lahto"], "2027-02-10 21:45")
        self.assertEqual(r["saapuminen"], "2027-02-11 09:05")
        self.assertEqual(r["kesto_min"], 475)
        self.assertEqual(r["vaihdot"], 1)
        self.assertIsNone(r["co2_g"])
        kentat = pura_tfs(r["varauslinkki"])
        self.assertEqual(sum(1 for n, _ in kentat if n == 8), 2)
        self.assertEqual([v for n, v in kentat if n == 9], [1])
        self.assertEqual(r["lahde"], "kiwi")
        self.assertIsNone(r["omatoimivaihto"])
        self.assertEqual(r["lahto_koodi"], "HEL")
        self.assertEqual(r["kohde_koodi"], "BCN")
        self.assertEqual(
            [(o["lahto_koodi"], o["kohde_koodi"]) for o in r["osat"]],
            [("HEL", "STN"), ("STN", "BCN")],
        )
        self.assertEqual(r["osat"][0]["kesto_min"], 70)
        self.assertEqual(r["osat"][1]["kesto_min"], 115)
        self.assertEqual(r["osat"][0]["lentoyhtio"], "FR")
        self.assertEqual(r["osat"][0]["lentonumero"], "9144")
        self.assertIsNone(r["menopaluu"])
        self.assertTrue(r["julkaisukelpoinen"])
        self.assertEqual(r["puutteet"], [])
        self.assertTrue(r["haettu"].endswith("Z"))

    def test_kiwi_kesto_johdetaan_jaloista_jos_duration_puuttuu(self):
        vastaus = self._kiwi_vastaus()
        del vastaus["data"]["onewayItineraries"]["itineraries"][0]["duration"]
        r = h.parsii_kiwi(json.dumps(vastaus), "EUR", "fi", True)[0]
        self.assertEqual(r["kesto_min"], 680)
        self.assertTrue(r["julkaisukelpoinen"])

    def test_kiwi_menopaluun_osat_erikseen(self):
        vastaus = self._kiwi_vastaus()
        ulos = vastaus["data"]["onewayItineraries"]["itineraries"][0]["sector"]
        paluu = {
            "sectorSegments": [
                {
                    "segment": {
                        "code": "1654",
                        "carrier": {"code": "AY", "name": "Finnair"},
                        "source": {
                            "localTime": "2027-02-17T10:00:00",
                            "station": {"code": "BCN", "name": "Barcelona"},
                        },
                        "destination": {
                            "localTime": "2027-02-17T16:00:00",
                            "station": {"code": "HEL", "name": "Helsinki"},
                        },
                    }
                }
            ]
        }
        vastaus["data"] = {
            "returnItineraries": {
                "__typename": "Itineraries",
                "itineraries": [
                    {
                        "__typename": "ItineraryReturn",
                        "id": "2",
                        "duration": 78000,
                        "price": {"amount": 199.0},
                        "outbound": ulos,
                        "inbound": paluu,
                    }
                ],
            }
        }
        tulos = h.parsii_kiwi(json.dumps(vastaus), "EUR", "fi", False)
        self.assertEqual(len(tulos), 1)
        r = tulos[0]
        self.assertEqual(r["lahde"], "kiwi")
        self.assertEqual(r["saapuminen"], "2027-02-17 16:00")
        self.assertEqual(r["kohde_koodi"], "BCN")
        self.assertEqual(r["vaihdot"], 1)
        self.assertEqual(len(r["menopaluu"]["meno"]), 2)
        self.assertEqual(len(r["menopaluu"]["paluu"]), 1)
        self.assertEqual(r["menopaluu"]["paluu"][0]["lentoyhtio"], "AY")
        self.assertEqual(r["menopaluu"]["paluu"][0]["lentonumero"], "1654")
        self.assertEqual(r["menopaluu"]["paluu"][0]["saapuminen"], "2027-02-17 16:00")
        self.assertIsNone(r["omatoimivaihto"])
        self.assertIsNone(r["varauslinkki"])
        self.assertTrue(r["julkaisukelpoinen"])
        self.assertEqual(r["puutteet"], [])

    def test_kiwi_virhe_nostaa_rakennevirheen(self):
        with self.assertRaises(h.RakenneVirhe):
            h.parsii_kiwi({"errors": [{"message": "huono haku"}]})
        with self.assertRaises(h.RakenneVirhe):
            h.parsii_kiwi(
                {"data": {"onewayItineraries": {"__typename": "AppError", "error": "x"}}}
            )
        with self.assertRaises(h.RakenneVirhe):
            h.parsii_kiwi({"data": []})
        with self.assertRaises(h.RakenneVirhe):
            h.parsii_kiwi({"data": {"onewayItineraries": "rikki"}})

    def test_ryanair_parsinta(self):
        vastaus = {
            "fares": [
                {
                    "outbound": {
                        "price": {"value": 22.52},
                        "departureDate": "2027-02-10T21:45:00",
                        "arrivalDate": "2027-02-10T22:55:00",
                        "flightNumber": "FR9144",
                        "departureAirport": {"iataCode": "HEL"},
                        "arrivalAirport": {"iataCode": "BCN"},
                    }
                }
            ]
        }
        tulos = h.parsii_ryanair(json.dumps(vastaus), "EUR")
        self.assertEqual(len(tulos), 1)
        r = tulos[0]
        self.assertEqual(r["hinta"], 22.52)
        self.assertEqual(r["lennot_yht"], "Ryanair")
        self.assertEqual(r["lennot"], ["FR 9144"])
        self.assertEqual(r["lahto"], "2027-02-10 21:45")
        self.assertEqual(r["saapuminen"], "2027-02-10 22:55")
        self.assertEqual(r["kesto_min"], 70)
        self.assertEqual(r["vaihdot"], 0)
        self.assertIsNone(r["varauslinkki"])
        self.assertEqual(r["lahde"], "ryanair")
        self.assertIs(r["omatoimivaihto"], False)
        self.assertEqual(r["lahto_koodi"], "HEL")
        self.assertEqual(r["kohde_koodi"], "BCN")
        self.assertEqual(len(r["osat"]), 1)
        self.assertEqual(r["osat"][0]["lahto_koodi"], "HEL")
        self.assertEqual(r["osat"][0]["kohde_koodi"], "BCN")
        self.assertEqual(r["osat"][0]["kesto_min"], 70)
        self.assertEqual(r["osat"][0]["lentoyhtio"], "FR")
        self.assertEqual(r["osat"][0]["lentonumero"], "9144")
        self.assertIsNone(r["menopaluu"])
        self.assertTrue(r["julkaisukelpoinen"])
        self.assertEqual(r["puutteet"], [])

    def test_ryanair_puuttuvat_kentat_merkitään_julkaisukelvottomaksi(self):
        vastaus = {
            "fares": [
                {
                    "outbound": {
                        "price": {"value": 22.52},
                        "departureDate": "2027-02-10T21:45:00",
                        "arrivalDate": "2027-02-10T22:55:00",
                        "flightNumber": "FR9144",
                    }
                }
            ]
        }
        r = h.parsii_ryanair(json.dumps(vastaus), "EUR")[0]
        self.assertFalse(r["julkaisukelpoinen"])
        self.assertIn("lahto_koodi", r["puutteet"])
        self.assertIn("kohde_koodi", r["puutteet"])
        self.assertIn("osat.lahto_koodi", r["puutteet"])
        self.assertIn("osat.kohde_koodi", r["puutteet"])

    def test_ryanair_virheellinen_hinta_ohitetaan(self):
        vastaus = {
            "fares": [
                {
                    "outbound": {
                        "price": "rikki",
                        "departureDate": "2027-02-10T21:45:00",
                        "arrivalDate": "2027-02-10T22:55:00",
                        "flightNumber": "FR9144",
                    }
                }
            ]
        }
        self.assertEqual(h.parsii_ryanair(json.dumps(vastaus), "EUR"), [])


class SelainParserTest(unittest.TestCase):
    def test_skyscanner_lyhyt_kesto(self):
        teksti = (
            "Ryanair\n"
            "klo 10:00 - klo 10:45\n"
            "kestää 45 minuuttia\n"
            "Suora lento\n"
            "85 €"
        )
        tulos = s.parsii_skyscanner([teksti], "2027-02-10")
        self.assertEqual(len(tulos), 1)
        r = tulos[0]
        self.assertEqual(r["kesto_min"], 45)
        self.assertEqual(r["vaihdot"], 0)
        self.assertEqual(r["lennot_yht"], "Ryanair")
        self.assertEqual(r["hinta"], 85)
        self.assertEqual(r["saapuminen"], "2027-02-10 10:45")
        self.assertEqual(r["lahde"], "skyscanner")
        self.assertIs(r["omatoimivaihto"], False)
        self.assertFalse(r["julkaisukelpoinen"])
        self.assertIn("osat", r["puutteet"])

    def test_skyscanner_saapumispaiva_siirtyy_kortin_merkista(self):
        teksti = (
            "Ryanair\n"
            "klo 23:50 - klo 09:05+1\n"
            "kestää 9 tuntia 15 minuuttia\n"
            "1 vaihto\n"
            "85 €"
        )
        tulos = s.parsii_skyscanner([teksti], "2027-02-10")
        self.assertEqual(tulos[0]["saapuminen"], "2027-02-11 09:05")

    def test_skyscanner_valikkoteksti_ei_ole_lentoyhtio(self):
        teksti = (
            "Siirry tuloksen tietoihin\n"
            "Ryanair\n"
            "klo 10:00 - klo 10:45\n"
            "kestää 45 minuuttia\n"
            "Suora lento\n"
            "85 €"
        )
        tulos = s.parsii_skyscanner([teksti], "2027-02-10")
        self.assertEqual(tulos[0]["lennot_yht"], "Ryanair")

    def test_tuntematon_vaihtomaara_ei_ole_suora_lento(self):
        skyscanner = (
            "Ryanair\n"
            "klo 10:00 - klo 11:30\n"
            "kestää 1 tunti 30 minuuttia\n"
            "85 €"
        )
        r = s.parsii_skyscanner(
            [skyscanner], "2027-02-10", lahto="HEL", kohde="BCN"
        )[0]
        self.assertIsNone(r["vaihdot"])
        self.assertFalse(r["julkaisukelpoinen"])
        self.assertIn("vaihdot", r["puutteet"])
        kayak = "Finnair\n07:00 – 12:55\n5h 55m\n148 €\nValitse"
        r = s.parsii_kayak(
            [kayak], "2027-02-10", lahto="HEL", kohde="BCN"
        )[0]
        self.assertIsNone(r["vaihdot"])
        self.assertFalse(r["julkaisukelpoinen"])
        self.assertIn("vaihdot", r["puutteet"])

    def test_skyscanner_tunnit_ja_minuutit(self):
        teksti = (
            "Finnair\n"
            "klo 07:00 - klo 15:45\n"
            "kestää 7 tuntia 45 minuuttia\n"
            "1 vaihto\n"
            "120 €"
        )
        tulos = s.parsii_skyscanner([teksti], "2027-02-10")
        self.assertEqual(tulos[0]["kesto_min"], 465)
        self.assertEqual(tulos[0]["vaihdot"], 1)

    def test_momondo_standard_ei_ole_lentoyhtio(self):
        teksti = (
            "Finnair\n"
            "07:00 – 12:55\n"
            "Suora lento\n"
            "5h 55m\n"
            "148 €\n"
            "Standard\n"
            "Valitse"
        )
        tulos = s.parsii_momondo([teksti], "2027-02-10", lahto="HEL", kohde="BCN")
        self.assertEqual(len(tulos), 1)
        r = tulos[0]
        self.assertEqual(r["lennot_yht"], "Finnair")
        self.assertEqual(r["hinta"], 148)
        self.assertEqual(r["kesto_min"], 355)
        self.assertEqual(r["vaihdot"], 0)
        self.assertEqual(r["saapuminen"], "2027-02-10 12:55")
        self.assertEqual(r["lahde"], "momondo")
        self.assertEqual(r["lahto_koodi"], "HEL")
        self.assertEqual(r["kohde_koodi"], "BCN")
        self.assertIs(r["omatoimivaihto"], False)
        self.assertFalse(r["julkaisukelpoinen"])
        self.assertIn("osat", r["puutteet"])

    def test_momondo_useita_ei_ole_lentoyhtio(self):
        teksti = (
            "Siirry tuloksen tietoihin\n"
            "Omatoiminen vaihto\n"
            "23:50 – 12:45+1\n"
            "HELHelsinki-Vantaan lentoasema\n"
            "-\n"
            "BCNBarcelonan lentoasema (El Prat)\n"
            "2 välilaskua\n"
            "ARN\n"
            "6t 10m välilasku, omatoiminen vaihto kentällä Tukholma Arlandan lentoasema (ARN)\n"
            "CGN\n"
            "2t 35m välilasku, omatoiminen vaihto kentällä Kölnin–Bonnin lentoasema (CGN)\n"
            "13t 55m\n"
            "Useita\n"
            "0\n"
            "105 €\n"
            "Economy Superlight + Basic\n"
            "Valitse"
        )
        tulos = s.parsii_momondo([teksti], "2027-02-10")
        self.assertEqual(len(tulos), 1)
        r = tulos[0]
        self.assertEqual(r["lennot_yht"], "")
        self.assertEqual(r["hinta"], 105)
        self.assertEqual(r["vaihdot"], 2)
        self.assertEqual(r["kesto_min"], 835)
        self.assertEqual(r["saapuminen"], "2027-02-11 12:45")
        self.assertEqual(r["lahde"], "momondo")
        self.assertIs(r["omatoimivaihto"], True)
        self.assertFalse(r["julkaisukelpoinen"])
        self.assertIn("osat", r["puutteet"])

    def test_kayak_multiple_airlines_ei_ole_lentoyhtio(self):
        teksti = (
            "Go to next result\n"
            "11:50 pm – 12:45 pm+1\n"
            "Multiple airlines\n"
            "2 stops\n"
            "ARN\n"
            "6h 10m layover, self-transfer at Stockholm Arlanda (ARN)\n"
            "CGN\n"
            "2h 35m layover, self-transfer at Cologne Köln/Bonn (CGN)\n"
            "13h 55m\n"
            "HEL\n"
            "-\n"
            "BCN\n"
            "0\n"
            "0\n"
            "$114\n"
            "Economy Superlight + Basic\n"
            "Select"
        )
        tulos = s.parsii_kayak([teksti], "2027-02-10")
        self.assertEqual(len(tulos), 1)
        r = tulos[0]
        self.assertEqual(r["lennot_yht"], "")
        self.assertEqual(r["hinta"], 114)
        self.assertEqual(r["valuutta"], "USD")
        self.assertEqual(r["vaihdot"], 2)
        self.assertEqual(r["kesto_min"], 835)
        self.assertEqual(r["lahto"], "2027-02-10 23:50")
        self.assertEqual(r["saapuminen"], "2027-02-11 12:45")
        self.assertEqual(r["lahde"], "kayak")
        self.assertIs(r["omatoimivaihto"], True)
        self.assertFalse(r["julkaisukelpoinen"])
        self.assertIn("osat", r["puutteet"])

    def test_hinnan_tuhaterottimet(self):
        self.assertEqual(s._hinta_tekstista("1 027 €"), (1027, "EUR"))
        self.assertEqual(s._hinta_tekstista("1,027 €"), (1027, "EUR"))
        self.assertEqual(s._hinta_tekstista("1.234,56 €"), (1234.56, "EUR"))
        self.assertEqual(s._hinta_tekstista("$1,234.50"), (1234.5, "USD"))


if __name__ == "__main__":
    unittest.main()
