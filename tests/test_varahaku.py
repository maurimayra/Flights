import asyncio
import io
import json
import sys
import types
import unittest
from contextlib import redirect_stdout
from datetime import date, timedelta
from unittest.mock import AsyncMock, patch

import hae_lennot as h
import selain_haku as s

# Worker tarvitsee Cloudflare-ympäristön workers-moduulin. Testeissä käytetään
# kevyttä stubia, jotta worker.py voidaan tuoda tavallisessa Pythonissa.
if "workers" not in sys.modules:
    _workers = types.ModuleType("workers")

    class _WorkerEntrypoint:
        pass

    async def _fetch(*args, **kwargs):
        raise RuntimeError("verkkoa ei käytetä testeissä")

    _workers.WorkerEntrypoint = _WorkerEntrypoint
    _workers.fetch = _fetch
    sys.modules["workers"] = _workers

import worker

TULEVA = (date.today() + timedelta(days=30)).isoformat()


def tulos(hinta=100, vaihdot=0):
    return {
        "hinta": hinta,
        "valuutta": "EUR",
        "lennot_yht": "Finnair",
        "lahto": f"{TULEVA} 08:00",
        "saapuminen": f"{TULEVA} 11:00",
        "kesto_min": 180,
        "vaihdot": vaihdot,
        "co2_g": None,
        "lennot": ["AY 1653"],
        "varauslinkki": None,
        "lahde": "google",
        "haettu": f"{TULEVA}T08:00:00Z",
        "hinnan_ika_min": 0,
        "omatoimivaihto": False,
        "lahto_koodi": "HEL",
        "kohde_koodi": "BCN",
        "osat": [
            {
                "lahto_koodi": "HEL",
                "kohde_koodi": "BCN",
                "lahto": f"{TULEVA} 08:00",
                "saapuminen": f"{TULEVA} 11:00",
                "kesto_min": 180,
                "lentoyhtio": "AY",
                "lentonumero": "1653",
            }
        ],
        "menopaluu": None,
        "julkaisukelpoinen": True,
        "puutteet": [],
    }


class HaeVarahakuTest(unittest.TestCase):
    def test_google_onnistuu_ensin(self):
        google_tulos = [tulos(50)]
        with (
            patch.object(h, "_hae_html_sync", return_value="<html>") as html,
            patch.object(h, "parsii", return_value=google_tulos),
            patch.object(h, "hae_kiwi") as kiwi,
            patch.object(h, "hae_ryanair") as ryanair,
            patch.object(h, "_hae_selain") as selain,
        ):
            self.assertEqual(h.hae("HEL", "BCN", "2027-02-10"), google_tulos)
        html.assert_called_once()
        self.assertFalse(kiwi.called)
        self.assertFalse(ryanair.called)
        self.assertFalse(selain.called)

    def test_verkkovirhe_siirtyy_kiwiin(self):
        kiwi_tulos = [tulos(60)]
        with (
            patch.object(h, "_hae_html_sync", side_effect=RuntimeError("verkko katkesi")),
            patch.object(h, "hae_kiwi", return_value=kiwi_tulos) as kiwi,
            patch.object(h, "hae_ryanair") as ryanair,
            patch.object(h, "_hae_selain") as selain,
        ):
            self.assertEqual(h.hae("HEL", "BCN", "2027-02-10"), kiwi_tulos)
        kiwi.assert_called_once()
        self.assertFalse(ryanair.called)
        self.assertFalse(selain.called)

    def test_kiwi_tyhja_siirtyy_ryanairiin(self):
        ryanair_tulos = [tulos(70)]
        with (
            patch.object(h, "_hae_html_sync", side_effect=h.EstoVirhe("Google esti")),
            patch.object(h, "hae_kiwi", return_value=[]) as kiwi,
            patch.object(h, "hae_ryanair", return_value=ryanair_tulos) as ryanair,
            patch.object(h, "_hae_selain") as selain,
        ):
            self.assertEqual(h.hae("HEL", "BCN", "2027-02-10"), ryanair_tulos)
        kiwi.assert_called_once()
        ryanair.assert_called_once()
        self.assertFalse(selain.called)

    def test_ryanair_tyhja_siirtyy_selaimeen(self):
        selain_tulos = [tulos(80)]
        with (
            patch.object(h, "_hae_html_sync", side_effect=h.EstoVirhe("Google esti")),
            patch.object(h, "hae_kiwi", return_value=[]),
            patch.object(h, "hae_ryanair", return_value=[]),
            patch.object(h, "_hae_selain", return_value=selain_tulos) as selain,
        ):
            self.assertEqual(h.hae("HEL", "BCN", "2027-02-10"), selain_tulos)
        selain.assert_called_once()

    def test_kaikki_epaonnistuvat_antaa_googlen_virheen(self):
        google_virhe = h.EstoVirhe("Google esti pyynnön (HTTP 403).")
        with (
            patch.object(h, "_hae_html_sync", side_effect=google_virhe),
            patch.object(h, "hae_kiwi", side_effect=RuntimeError("Kiwi rikki")),
            patch.object(h, "hae_ryanair", return_value=[]),
            patch.object(h, "_hae_selain", side_effect=RuntimeError("Selain rikki")),
        ):
            with self.assertRaises(h.EstoVirhe) as ctx:
                h.hae("HEL", "BCN", "2027-02-10")
        self.assertIs(ctx.exception, google_virhe)

    def test_no_playwright_ei_kokeile_selainta(self):
        google_virhe = h.EstoVirhe("Google esti")
        with (
            patch.object(h, "_hae_html_sync", side_effect=google_virhe),
            patch.object(h, "hae_kiwi", return_value=[]),
            patch.object(h, "hae_ryanair", return_value=[]),
            patch.object(h, "_hae_selain") as selain,
        ):
            with self.assertRaises(h.EstoVirhe):
                h.hae("HEL", "BCN", "2027-02-10", kayta_selain=False)
        self.assertFalse(selain.called)

    def test_selain_ohitetaan_ilman_playwrightia(self):
        with patch.object(h.importlib.util, "find_spec", return_value=None):
            self.assertEqual(h._hae_selain("HEL", "BCN", "2027-02-10"), [])

    def test_muu_luokka_ei_kokeile_varahakuja(self):
        with (
            patch.object(h, "_hae_html_sync", side_effect=h.EstoVirhe("Google esti")),
            patch.object(h, "hae_kiwi") as kiwi,
            patch.object(h, "hae_ryanair") as ryanair,
            patch.object(h, "_hae_selain") as selain,
        ):
            with self.assertRaises(h.EstoVirhe):
                h.hae("HEL", "BCN", "2027-02-10", luotto="business")
        self.assertFalse(kiwi.called)
        self.assertFalse(ryanair.called)
        self.assertFalse(selain.called)

    def test_max_stops_ja_aikuiset_valittyvat_kiwiin(self):
        with (
            patch.object(h, "_hae_html_sync", side_effect=h.EstoVirhe("Google esti")),
            patch.object(h, "hae_kiwi", return_value=[tulos(60)]) as kiwi,
            patch.object(h, "hae_ryanair"),
            patch.object(h, "_hae_selain"),
        ):
            h.hae(
                "HEL",
                "BCN",
                "2027-02-10",
                max_stops=1,
                aikuisia=2,
                kayta_selain=False,
            )
        args = kiwi.call_args.args
        self.assertEqual(args[6], 1)
        self.assertEqual(args[7], 2)


class SelainVarahakuTest(unittest.TestCase):
    def test_skyscanner_tyhja_siirtyy_momondoon(self):
        momondo = [tulos(56, vaihdot=2)]
        with (
            patch.object(s, "hae_skyscanner", return_value=[]),
            patch.object(s, "hae_momondo", return_value=momondo),
            patch.object(s, "hae_kayak") as kayak,
        ):
            self.assertEqual(s.hae_selain("HEL", "BCN", "2027-02-10"), momondo)
        self.assertFalse(kayak.called)

    def test_max_stops_suodattaa_ja_jatkaa_seuraavaan_palveluun(self):
        momondo = [tulos(56, vaihdot=2), tulos(70, vaihdot=1)]
        kayak = [tulos(61, vaihdot=0)]
        with (
            patch.object(s, "hae_skyscanner", side_effect=s.HakuVirhe("captcha")),
            patch.object(s, "hae_momondo", return_value=momondo),
            patch.object(s, "hae_kayak", return_value=kayak) as hae_kayak,
        ):
            tulos_lista = s.hae_selain("HEL", "BCN", "2027-02-10", max_stops=0)
        self.assertEqual(tulos_lista, kayak)
        hae_kayak.assert_called_once()

    def test_max_stops_ei_hyvaksy_tuntematonta_vaihtomaaraa(self):
        tuntematon = tulos(56, vaihdot=None)
        kayak = [tulos(61, vaihdot=0)]
        with (
            patch.object(s, "hae_skyscanner", return_value=[]),
            patch.object(s, "hae_momondo", return_value=[tuntematon]),
            patch.object(s, "hae_kayak", return_value=kayak) as hae_kayak,
        ):
            tulos_lista = s.hae_selain("HEL", "BCN", "2027-02-10", max_stops=0)
        self.assertEqual(tulos_lista, kayak)
        hae_kayak.assert_called_once()

    def test_kaikki_tyhjat_nostaa_virheen(self):
        with (
            patch.object(s, "hae_skyscanner", return_value=[]),
            patch.object(s, "hae_momondo", return_value=[]),
            patch.object(s, "hae_kayak", return_value=[]),
        ):
            with self.assertRaises(s.HakuVirhe) as ctx:
                s.hae_selain("HEL", "BCN", "2027-02-10")
        viesti = str(ctx.exception)
        self.assertIn("Skyscanner", viesti)
        self.assertIn("Momondo", viesti)
        self.assertIn("KAYAK", viesti)

    def test_selain_tarkistaa_tuetut_rajaukset(self):
        with self.assertRaises(s.RakenneVirhe):
            s.hae_selain("HEL", "BCN", "2027-02-10", luotto="business")
        with self.assertRaises(s.RakenneVirhe):
            s.hae_selain("HEL", "BCN", "2027-02-10", paluu="2027-02-17")
        with self.assertRaises(s.RakenneVirhe):
            s.hae_selain("HEL", "BCN", "2027-02-10", aikuisia=2)


class WorkerVarahakuTest(unittest.TestCase):
    RIVI = {
        "id": 1,
        "origin": "HEL",
        "destination": "BCN",
        "depart_date": TULEVA,
        "return_date": None,
        "currency": "EUR",
        "language": "fi",
        "max_stops": None,
        "adults": 1,
        "cabin": "economy",
    }
    TULOS = tulos(75)

    def _aja(
        self,
        status=403,
        parsii_tulos=None,
        parsii_virhe=None,
        kiwi=None,
        ryanair=None,
        parsii_kutsut=None,
    ):
        kutsut = []
        vastauksen_status = status

        class Vastaus:
            status = vastauksen_status

            async def text(self):
                return "<html></html>"

        async def fake_fetch(url, **kwargs):
            return Vastaus()

        async def fake_kiwi(rivi):
            kutsut.append("kiwi")
            if isinstance(kiwi, Exception):
                raise kiwi
            return [] if kiwi is None else kiwi

        async def fake_ryanair(rivi):
            kutsut.append("ryanair")
            if isinstance(ryanair, Exception):
                raise ryanair
            return [] if ryanair is None else ryanair

        if parsii_virhe is not None:
            parsii_patch = patch.object(
                worker.hae_lennot, "parsii", side_effect=parsii_virhe
            )
        elif parsii_tulos is not None:
            if parsii_kutsut is None:
                parsii_patch = patch.object(
                    worker.hae_lennot, "parsii", return_value=parsii_tulos
                )
            else:
                def fake_parsii(*args, **kwargs):
                    parsii_kutsut.append((args, kwargs))
                    return parsii_tulos

                parsii_patch = patch.object(
                    worker.hae_lennot, "parsii", side_effect=fake_parsii
                )
        else:
            parsii_patch = patch.object(
                worker.hae_lennot, "parsii", return_value=[self.TULOS]
            )

        with (
            patch.object(worker, "fetch", fake_fetch),
            patch.object(worker, "_tauko", return_value=0),
            patch.object(worker.asyncio, "sleep", new=AsyncMock()),
            patch.object(worker, "hae_kiwi_worker", fake_kiwi),
            patch.object(worker, "hae_ryanair_worker", fake_ryanair),
            parsii_patch,
            redirect_stdout(io.StringIO()),
        ):
            tulos_lista = asyncio.run(worker.hae_reitti(dict(self.RIVI)))
        return tulos_lista, kutsut

    def test_googlen_onnistuessa_ei_varahakuja(self):
        tulos_lista, kutsut = self._aja(status=200, parsii_tulos=[self.TULOS])
        self.assertEqual(tulos_lista, [self.TULOS])
        self.assertEqual(kutsut, [])

    def test_parsii_saa_lahton_ja_kohteen(self):
        kutsut = []
        self._aja(status=200, parsii_tulos=[self.TULOS], parsii_kutsut=kutsut)
        self.assertEqual(len(kutsut), 1)
        self.assertEqual(kutsut[0][1].get("lahto"), "HEL")
        self.assertEqual(kutsut[0][1].get("kohde"), "BCN")

    def test_tallenna_luonnos_saillyttaa_uudet_kentat(self):
        class FakeStmt:
            def __init__(self, db):
                self.db = db

            def bind(self, *arvot):
                self.db.arvot = arvot
                return self

            async def run(self):
                return None

        class FakeDB:
            arvot = None

            def prepare(self, sql):
                return FakeStmt(self)

        db = FakeDB()
        kelvoton = dict(
            self.TULOS,
            hinta=50,
            julkaisukelpoinen=False,
            puutteet=["osat"],
        )
        asyncio.run(
            worker.tallenna_luonnos(db, dict(self.RIVI), [kelvoton, self.TULOS])
        )
        tallennettu = json.loads(db.arvot[9])
        self.assertEqual(len(tallennettu), 2)
        self.assertEqual(tallennettu[0]["lahde"], "google")
        self.assertFalse(tallennettu[0]["julkaisukelpoinen"])
        self.assertTrue(tallennettu[1]["julkaisukelpoinen"])
        self.assertEqual(tallennettu[1]["osat"][0]["lahto_koodi"], "HEL")
        self.assertEqual(db.arvot[7], 75)
        self.assertEqual(db.arvot[8], 1)

    def test_tallenna_luonnos_ilman_julkaisukelpoisia(self):
        class FakeStmt:
            def __init__(self, db):
                self.db = db

            def bind(self, *arvot):
                self.db.arvot = arvot
                return self

            async def run(self):
                return None

        class FakeDB:
            arvot = None

            def prepare(self, sql):
                return FakeStmt(self)

        db = FakeDB()
        kelvoton = dict(
            self.TULOS,
            julkaisukelpoinen=False,
            puutteet=["osat"],
        )
        asyncio.run(worker.tallenna_luonnos(db, dict(self.RIVI), [kelvoton]))
        self.assertEqual(db.arvot[7], "")
        self.assertEqual(db.arvot[8], 0)
        tallennettu = json.loads(db.arvot[9])
        self.assertFalse(tallennettu[0]["julkaisukelpoinen"])

    def test_kiwi_tyhja_jatkaa_ryanairiin(self):
        tulos_lista, kutsut = self._aja(
            status=403, kiwi=[], ryanair=[self.TULOS]
        )
        self.assertEqual(tulos_lista, [self.TULOS])
        self.assertEqual(kutsut, ["kiwi", "ryanair"])

    def test_kiwi_poikkeus_jatkaa_ryanairiin(self):
        tulos_lista, kutsut = self._aja(
            status=403,
            kiwi=RuntimeError("Kiwi rikki"),
            ryanair=[self.TULOS],
        )
        self.assertEqual(tulos_lista, [self.TULOS])
        self.assertEqual(kutsut, ["kiwi", "ryanair"])

    def test_kaikki_tyhjat_antaa_googlen_eston(self):
        with self.assertRaises(worker.EstoVirhe) as ctx:
            self._aja(status=403, kiwi=[], ryanair=[])
        self.assertIn("403", str(ctx.exception))

    def test_parsintavirhe_siirtyy_kiwiin(self):
        tulos_lista, kutsut = self._aja(
            status=200,
            parsii_virhe=RuntimeError("muoto rikki"),
            kiwi=[self.TULOS],
        )
        self.assertEqual(tulos_lista, [self.TULOS])
        self.assertEqual(kutsut, ["kiwi"])

    def test_tyhja_google_tulos_siirtyy_kiwiin(self):
        tulos_lista, kutsut = self._aja(
            status=200,
            parsii_tulos=[],
            kiwi=[self.TULOS],
        )
        self.assertEqual(tulos_lista, [self.TULOS])
        self.assertEqual(kutsut, ["kiwi"])

    def test_http_401_ja_451_ovat_esto(self):
        for status in (401, 451):
            with self.subTest(status=status):
                with self.assertRaises(worker.EstoVirhe) as ctx:
                    self._aja(status=status, kiwi=[], ryanair=[])
                self.assertIn(str(status), str(ctx.exception))

    def _tallenna_virhe(self, kiwi, ryanair, status=403):
        class FakeStmt:
            def __init__(self, db):
                self.db = db

            def bind(self, *arvot):
                self.db.arvot = arvot
                return self

            async def run(self):
                return None

        class FakeDB:
            arvot = None

            def prepare(self, sql):
                return FakeStmt(self)

        db = FakeDB()
        with self.assertRaises(worker.EstoVirhe) as ctx:
            self._aja(status=status, kiwi=kiwi, ryanair=ryanair)
        asyncio.run(worker.tallenna_virhe(db, dict(self.RIVI), ctx.exception))
        return json.loads(db.arvot[9])

    def test_varahakujen_virheet_tallennetaan_result_jsoniin(self):
        tiedot = self._tallenna_virhe(RuntimeError("Kiwi rikki"), [])
        self.assertEqual(tiedot["virhe"], "esto")
        self.assertIn("403", tiedot["viesti"])
        self.assertEqual(
            [v["lahde"] for v in tiedot["vaiheet"]],
            ["google", "kiwi", "ryanair"],
        )
        self.assertEqual(tiedot["vaiheet"][0]["koodi"], "esto")
        self.assertIn("403", tiedot["vaiheet"][0]["viesti"])
        self.assertIn("Kiwi rikki", tiedot["vaiheet"][1]["viesti"])
        self.assertEqual(tiedot["vaiheet"][2], {"lahde": "ryanair", "tulos": 0})

    def test_ryanairin_virhe_tallennetaan_result_jsoniin(self):
        tiedot = self._tallenna_virhe([], RuntimeError("Ryanair rikki"))
        self.assertEqual(tiedot["vaiheet"][1], {"lahde": "kiwi", "tulos": 0})
        self.assertEqual(tiedot["vaiheet"][2]["lahde"], "ryanair")
        self.assertIn("Ryanair rikki", tiedot["vaiheet"][2]["viesti"])

    def test_virheellinen_reitti_antaa_syotevirheen_ilman_verkkoa(self):
        rivi = dict(self.RIVI, origin="XX")
        with patch.object(
            worker, "fetch", side_effect=AssertionError("verkkoa ei pitäisi kutsua")
        ):
            with self.assertRaises(worker.SyoteVirhe):
                asyncio.run(worker.hae_reitti(rivi))


if __name__ == "__main__":
    unittest.main()
