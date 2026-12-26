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
            + ("x" * 1200)
            + ", sideChannel</script></html>"
        )

    def _tyhja_sovelluskuori(self):
        return '<html><script class="ds:1">data:[{},{}]</script></html>'

    def _varmistussivu(self):
        return '<html><body>Verifying... <a href="/sgsync">Continue</a></body></html>'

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
                return jonossa.pop(0)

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


if __name__ == "__main__":
    unittest.main()
