import json
import subprocess
import sys
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import hae_lennot as h


class KomentoriviTest(unittest.TestCase):
    TULOS = {
        "hinta": 61,
        "valuutta": "USD",
        "lennot_yht": "Scandinavian Airlines",
        "lahto": "2027-03-05 07:00",
        "saapuminen": "2027-03-05 12:55",
        "kesto_min": 355,
        "vaihdot": 0,
        "co2_g": None,
        "lennot": ["AY 1653"],
        "varauslinkki": None,
        "lahde": "kayak",
        "haettu": "2027-03-05T07:00:00Z",
        "hinnan_ika_min": 0,
        "omatoimivaihto": False,
        "lahto_koodi": "HEL",
        "kohde_koodi": "BCN",
        "osat": [
            {
                "lahto_koodi": "HEL",
                "kohde_koodi": "BCN",
                "lahto": "2027-03-05 07:00",
                "saapuminen": "2027-03-05 12:55",
                "kesto_min": 355,
                "lentoyhtio": "AY",
                "lentonumero": "1653",
            }
        ],
        "menopaluu": None,
        "julkaisukelpoinen": True,
        "puutteet": [],
    }
    KENTAT = {
        "hinta",
        "valuutta",
        "lennot_yht",
        "lahto",
        "saapuminen",
        "kesto_min",
        "vaihdot",
        "co2_g",
        "lennot",
        "varauslinkki",
        "lahde",
        "haettu",
        "hinnan_ika_min",
        "omatoimivaihto",
        "lahto_koodi",
        "kohde_koodi",
        "osat",
        "menopaluu",
        "julkaisukelpoinen",
        "puutteet",
    }

    def _aja(self, args, hae=None):
        out, err = StringIO(), StringIO()
        with ExitStack() as stack:
            stack.enter_context(patch.object(sys, "argv", ["hae_lennot.py", *args]))
            stack.enter_context(redirect_stdout(out))
            stack.enter_context(redirect_stderr(err))
            if hae is not None:
                stack.enter_context(patch.object(h, "hae", **hae))
            koodi = h.main()
        return koodi, out.getvalue(), err.getvalue()

    def test_virheellinen_syote_antaa_paluukoodin_1(self):
        with (
            patch.object(
                h,
                "_hae_html_sync",
                side_effect=AssertionError("verkkoa ei pitäisi kutsua"),
            ),
            patch.object(
                h,
                "hae_kiwi",
                side_effect=AssertionError("verkkoa ei pitäisi kutsua"),
            ),
            patch.object(
                h,
                "hae_ryanair",
                side_effect=AssertionError("verkkoa ei pitäisi kutsua"),
            ),
            patch.object(
                h,
                "_hae_selain",
                side_effect=AssertionError("verkkoa ei pitäisi kutsua"),
            ),
        ):
            koodi, out, err = self._aja(["XX", "BCN", "2027-02-10"])
        self.assertEqual(koodi, 1)
        self.assertEqual(out, "")
        self.assertIn("Virhe:", err)
        self.assertIn("IATA", err)

    def test_komennon_suoritus_antaa_paluukoodin_1(self):
        projekti = Path(__file__).resolve().parents[1]
        tulos = subprocess.run(
            [sys.executable, "hae_lennot.py", "XX", "BCN", "2027-02-10"],
            cwd=projekti,
            capture_output=True,
            text=True,
        )
        self.assertEqual(tulos.returncode, 1)
        self.assertEqual(tulos.stdout, "")
        self.assertIn("Virhe:", tulos.stderr)
        self.assertIn("IATA", tulos.stderr)

    def test_json_tuloste_sisaltaa_oikeat_kentat(self):
        koodi, out, err = self._aja(
            ["HEL", "BCN", "2027-02-10", "--json"],
            hae={"return_value": [self.TULOS]},
        )
        self.assertEqual(koodi, 0)
        self.assertEqual(err, "")
        data = json.loads(out)
        self.assertIsInstance(data, list)
        self.assertEqual(len(data), 1)
        self.assertEqual(set(data[0]), self.KENTAT)
        self.assertEqual(data[0], self.TULOS)

    def test_otsikko_kayttaa_tuloksen_valuuttaa(self):
        koodi, out, err = self._aja(
            ["HEL", "BCN", "2027-03-05", "--currency", "EUR"],
            hae={"return_value": [self.TULOS]},
        )
        self.assertEqual(koodi, 0)
        self.assertEqual(err, "")
        rivit = out.splitlines()
        self.assertEqual(rivit[0], "1 vaihtoehtoa, halvin 61 USD")
        self.assertNotIn("EUR", out)
        self.assertIn("61 USD", rivit[2])

    def test_vaihtojen_yksikkomuoto(self):
        for maara, odotettu in ((0, "0 vaihtoa"), (1, "1 vaihto"), (2, "2 vaihtoa")):
            with self.subTest(maara=maara):
                tulos = dict(self.TULOS, vaihdot=maara)
                koodi, out, err = self._aja(
                    ["HEL", "BCN", "2027-03-05"],
                    hae={"return_value": [tulos]},
                )
                self.assertEqual(koodi, 0)
                self.assertEqual(err, "")
                rivi = out.splitlines()[2]
                self.assertIn(odotettu, rivi)
                if maara == 1:
                    self.assertNotIn("1 vaihtoa", rivi)

    def test_halvin_ja_varauslinkki_vain_julkaisukelpoisista(self):
        kelvoton = dict(
            self.TULOS,
            hinta=10,
            vaihdot=None,
            julkaisukelpoinen=False,
            puutteet=["osat", "vaihdot"],
        )
        kelvollinen = dict(
            self.TULOS, varauslinkki="https://www.google.com/travel/flights/booking?tfs=x"
        )
        koodi, out, err = self._aja(
            ["HEL", "BCN", "2027-03-05"],
            hae={"return_value": [kelvoton, kelvollinen]},
        )
        self.assertEqual(koodi, 0)
        self.assertEqual(err, "")
        rivit = out.splitlines()
        self.assertEqual(rivit[0], "2 vaihtoehtoa, halvin 61 USD")
        self.assertIn("10 USD", rivit[2])
        self.assertIn("vaihdot tuntematon", rivit[2])
        self.assertIn("(julkaisukelvoton: osat, vaihdot)", rivit[2])
        self.assertNotIn("julkaisukelvoton", rivit[3])
        self.assertEqual(
            rivit[-1],
            "Varauslinkki (halvin): https://www.google.com/travel/flights/booking?tfs=x",
        )

    def test_kaikki_julkaisukelvottomat(self):
        kelvoton = dict(
            self.TULOS,
            julkaisukelpoinen=False,
            puutteet=["osat"],
            varauslinkki="https://www.google.com/travel/flights/booking?tfs=x",
        )
        koodi, out, err = self._aja(
            ["HEL", "BCN", "2027-03-05"],
            hae={"return_value": [kelvoton]},
        )
        self.assertEqual(koodi, 0)
        self.assertEqual(err, "")
        self.assertIn("1 vaihtoehtoa, ei julkaisukelpoisia tuloksia", out)
        self.assertIn("(julkaisukelvoton: osat)", out)
        self.assertNotIn("Varauslinkki", out)


if __name__ == "__main__":
    unittest.main()
