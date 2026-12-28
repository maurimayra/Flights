import sys
import types
import unittest
from unittest.mock import patch

import hae_lennot as h


class HaeHtmlSyncTest(unittest.TestCase):
    PARAMS = {"tfs": "x", "hl": "fi", "curr": "EUR"}

    def _vastaus(self, status=200, text=""):
        return types.SimpleNamespace(status_code=status, text=text)

    def _kelvollinen_html(self):
        return (
            '<html><script class="ds:1">data:'
            + '[null,null,null,[[["rivi"]]]]'
            + ", sideChannel</script></html>"
        )

    def _tyhja_sovelluskuori(self):
        return '<html><script class="ds:1">data:[{},{}]</script></html>'

    def _pitka_tyhja_sovelluskuori(self):
        return (
            '<html><script class="ds:1">data:[null,null,{"x":"'
            + ("x" * 1200)
            + '"}]</script></html>'
        )

    def _varmistussivu(self):
        return '<html><body>Verifying... <a href="/sgsync">Continue</a></body></html>'

    def _virhetila_html(self):
        return (
            '<html><script class="ds:1">data:errorHasStatus: true '
            + ("x" * 1200)
            + ", sideChannel</script></html>"
        )

    def _aja(self, vastaukset):
        jonossa = list(vastaukset)
        asiakkaat = []
        tauot = []

        class FakeClient:
            def __init__(self, **kwargs):
                self.alustus = kwargs
                self.get_kutsut = []
                asiakkaat.append(self)

            def get(self, url, **kwargs):
                self.get_kutsut.append((url, kwargs))
                if not jonossa:
                    raise AssertionError("liian monta verkkopyyntoja")
                kohde = jonossa.pop(0)
                if isinstance(kohde, Exception):
                    raise kohde
                return kohde

        fake_primp = types.ModuleType("primp")
        fake_primp.Client = FakeClient

        def fake_sleep(sekunnit):
            tauot.append(sekunnit)

        with (
            patch.dict(sys.modules, {"primp": fake_primp}),
            patch.object(h.time, "sleep", side_effect=fake_sleep),
        ):
            try:
                paluuarvo = h._hae_html_sync(self.PARAMS)
            except Exception as exc:  # noqa: BLE001
                paluuarvo = exc
        return paluuarvo, asiakkaat, tauot

    def _tarkista_kutsut(self, asiakkaat, maara):
        self.assertEqual(len(asiakkaat), maara)
        for asiakas in asiakkaat:
            self.assertEqual(len(asiakas.get_kutsut), 1)
            url, kwargs = asiakas.get_kutsut[0]
            self.assertEqual(url, "https://www.google.com/travel/flights")
            self.assertEqual(kwargs["params"], self.PARAMS)
            self.assertEqual(kwargs["cookies"], h.CONSENT_COOKIES)

    def test_http_401_palauttaa_estovirheen_ja_tauot(self):
        tulos, asiakkaat, tauot = self._aja(
            [self._vastaus(401)] * 3
        )
        self.assertIsInstance(tulos, h.EstoVirhe)
        self.assertIn("401", str(tulos))
        self._tarkista_kutsut(asiakkaat, 3)
        self.assertEqual(tauot, [5, 10])

    def test_http_403_palauttaa_estovirheen_ja_tauot(self):
        tulos, asiakkaat, tauot = self._aja(
            [self._vastaus(403)] * 3
        )
        self.assertIsInstance(tulos, h.EstoVirhe)
        self.assertIn("403", str(tulos))
        self._tarkista_kutsut(asiakkaat, 3)
        self.assertEqual(tauot, [5, 10])

    def test_http_429_palauttaa_ratelimitvirheen_ja_tauot(self):
        tulos, asiakkaat, tauot = self._aja(
            [self._vastaus(429)] * 3
        )
        self.assertIsInstance(tulos, h.RateLimitVirhe)
        self.assertIn("429", str(tulos))
        self._tarkista_kutsut(asiakkaat, 3)
        self.assertEqual(tauot, [5, 10])

    def test_tyhja_sovelluskuori_yrittaa_uudelleen_lyhyilla_tauoilla(self):
        tulos, asiakkaat, tauot = self._aja(
            [self._vastaus(200, self._tyhja_sovelluskuori())] * 3
        )
        self.assertIsInstance(tulos, h.TyhjaKuoriVirhe)
        self._tarkista_kutsut(asiakkaat, 3)
        self.assertEqual(tauot, [1, 2])

    def test_varmistussivu_yrittaa_uudelleen_lyhyilla_tauoilla(self):
        tulos, asiakkaat, tauot = self._aja(
            [self._vastaus(200, self._varmistussivu())] * 3
        )
        self.assertIsInstance(tulos, h.VarmistusVirhe)
        self._tarkista_kutsut(asiakkaat, 3)
        self.assertEqual(tauot, [1, 2])

    def test_pitka_tyhja_sovelluskuori_yrittaa_uudelleen(self):
        tulos, asiakkaat, tauot = self._aja(
            [self._vastaus(200, self._pitka_tyhja_sovelluskuori())] * 3
        )
        self.assertIsInstance(tulos, h.TyhjaKuoriVirhe)
        self._tarkista_kutsut(asiakkaat, 3)
        self.assertEqual(tauot, [1, 2])

    def test_tyhja_sovelluskuori_toipuu_toisella_yrityksella(self):
        kelvollinen = self._kelvollinen_html()
        tulos, asiakkaat, tauot = self._aja(
            [
                self._vastaus(200, self._tyhja_sovelluskuori()),
                self._vastaus(200, kelvollinen),
            ]
        )
        self.assertEqual(tulos, kelvollinen)
        self._tarkista_kutsut(asiakkaat, 2)
        self.assertEqual(tauot, [1])

    def test_varmistussivu_toipuu_kolmannella_yrityksella(self):
        kelvollinen = self._kelvollinen_html()
        tulos, asiakkaat, tauot = self._aja(
            [
                self._vastaus(200, self._varmistussivu()),
                self._vastaus(200, self._varmistussivu()),
                self._vastaus(200, kelvollinen),
            ]
        )
        self.assertEqual(tulos, kelvollinen)
        self._tarkista_kutsut(asiakkaat, 3)
        self.assertEqual(tauot, [1, 2])

    def test_onnistunut_haku_ei_odota(self):
        kelvollinen = self._kelvollinen_html()
        tulos, asiakkaat, tauot = self._aja(
            [self._vastaus(200, kelvollinen)]
        )
        self.assertEqual(tulos, kelvollinen)
        self._tarkista_kutsut(asiakkaat, 1)
        self.assertEqual(tauot, [])

    def test_http_451_palauttaa_estovirheen_ja_tauot(self):
        tulos, asiakkaat, tauot = self._aja(
            [self._vastaus(451)] * 3
        )
        self.assertIsInstance(tulos, h.EstoVirhe)
        self.assertIn("451", str(tulos))
        self._tarkista_kutsut(asiakkaat, 3)
        self.assertEqual(tauot, [5, 10])

    def test_muu_http_4xx_ja_5xx_palauttaa_rakennevirheen_heti(self):
        for status in (400, 404, 500, 503):
            with self.subTest(status=status):
                tulos, asiakkaat, tauot = self._aja(
                    [self._vastaus(status)]
                )
                self.assertIsInstance(tulos, h.RakenneVirhe)
                self.assertNotIsInstance(tulos, h.TyhjaKuoriVirhe)
                self.assertIn(str(status), str(tulos))
                self._tarkista_kutsut(asiakkaat, 1)
                self.assertEqual(tauot, [])

    def test_verkkoyhteyden_virhe_palauttaa_hakuvirheen(self):
        tulos, asiakkaat, tauot = self._aja(
            [ConnectionError("yhteys katkesi")] * 3
        )
        self.assertEqual(type(tulos), h.HakuVirhe)
        self.assertIn("Google-haku epäonnistui", str(tulos))
        self.assertIn("yhteys katkesi", str(tulos))
        self._tarkista_kutsut(asiakkaat, 3)
        self.assertEqual(tauot, [5, 10])

    def test_errorhasstatus_virhetila_palauttaa_rakennevirheen_heti(self):
        tulos, asiakkaat, tauot = self._aja(
            [self._vastaus(200, self._virhetila_html())]
        )
        self.assertIsInstance(tulos, h.RakenneVirhe)
        self.assertNotIsInstance(tulos, h.TyhjaKuoriVirhe)
        self.assertIn("errorHasStatus", str(tulos))
        self._tarkista_kutsut(asiakkaat, 1)
        self.assertEqual(tauot, [])

    def test_sivu_ilman_ds1_dataa_ei_yrita_uudelleen(self):
        tulos, asiakkaat, tauot = self._aja(
            [self._vastaus(200, "<html><body>Ei tuloksia</body></html>")]
        )
        self.assertIsInstance(tulos, h.RakenneVirhe)
        self.assertNotIsInstance(tulos, h.TyhjaKuoriVirhe)
        self._tarkista_kutsut(asiakkaat, 1)
        self.assertEqual(tauot, [])


if __name__ == "__main__":
    unittest.main()
