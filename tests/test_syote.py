import unittest
from datetime import date, timedelta

import hae_lennot as h

TULEVA = (date.today() + timedelta(days=30)).isoformat()
PALUU = (date.today() + timedelta(days=37)).isoformat()
AIEMPI = (date.today() + timedelta(days=29)).isoformat()


class SyoteTest(unittest.TestCase):
    def test_kelvolliset_syotteet_hyvaksytaan(self):
        for lahto, kohde in (("HEL", "BCN"), ("hel", "bcn")):
            with self.subTest(lahto=lahto, kohde=kohde):
                params = h.rakenna_params(lahto, kohde, TULEVA)
                self.assertEqual(set(params), {"tfs", "hl", "curr"})
                self.assertEqual(params["hl"], "fi")
                self.assertEqual(params["curr"], "EUR")

        params = h.rakenna_params(
            "HEL",
            "BCN",
            TULEVA,
            paluu=PALUU,
            max_stops=0,
            aikuisia=3,
            luotto="business",
        )
        self.assertTrue(params["tfs"])

    def test_taman_paivan_lahto_hyvaksytaan(self):
        params = h.rakenna_params("HEL", "BCN", date.today().isoformat())
        self.assertTrue(params["tfs"])

    def test_vaara_iata_koodi(self):
        for huono in ("XX", "HEL1", "HE", "", None):
            with self.subTest(huono=huono):
                with self.assertRaises(h.SyoteVirhe):
                    h.rakenna_params(huono, "BCN", TULEVA)
                with self.assertRaises(h.SyoteVirhe):
                    h.rakenna_params("HEL", huono, TULEVA)

    def test_vaara_paivamaara(self):
        for huono in ("2027-2-10", "2027-13-10", "2027-02-30", "10.2.2027", ""):
            with self.subTest(huono=huono):
                with self.assertRaises(h.SyoteVirhe):
                    h.rakenna_params("HEL", "BCN", huono)
                with self.assertRaises(h.SyoteVirhe):
                    h.rakenna_params("HEL", "BCN", TULEVA, paluu=huono)

    def test_mennyt_lahtopaiva_hylataan(self):
        eilen = (date.today() - timedelta(days=1)).isoformat()
        with self.assertRaises(h.SyoteVirhe) as ctx:
            h.rakenna_params("HEL", "BCN", eilen)
        self.assertIn("menneisyydessä", str(ctx.exception))

    def test_samat_kentat_hylataan(self):
        for lahto, kohde in (("HEL", "HEL"), ("hel", " HEL ")):
            with self.subTest(lahto=lahto, kohde=kohde):
                with self.assertRaises(h.SyoteVirhe) as ctx:
                    h.rakenna_params(lahto, kohde, TULEVA)
                self.assertIn("samat", str(ctx.exception))

    def test_paluupaiva_ei_voi_olla_ennen_lahtopaivaa(self):
        with self.assertRaises(h.SyoteVirhe):
            h.rakenna_params("HEL", "BCN", TULEVA, paluu=AIEMPI)

    def test_tuntematon_luokka(self):
        for huono in ("premium", ["economy"], 1):
            with self.subTest(huono=huono):
                with self.assertRaises(h.SyoteVirhe):
                    h.rakenna_params("HEL", "BCN", TULEVA, luotto=huono)

    def test_aikuisten_maara(self):
        for huono in (0, -1, True, "2", 1.5, 10, 99):
            with self.subTest(huono=huono):
                with self.assertRaises(h.SyoteVirhe):
                    h.rakenna_params("HEL", "BCN", TULEVA, aikuisia=huono)
        # Kilpailija sallii ysittaisten ryhman.
        self.assertTrue(
            h.rakenna_params("HEL", "BCN", TULEVA, aikuisia=9)["tfs"]
        )

    def test_kenttakoodien_valilyonnit_ja_kirjainkoko_normalisoidaan(self):
        self.assertEqual(
            h.rakenna_params("HEL", "BCN", TULEVA),
            h.rakenna_params(" hel ", " bcn ", TULEVA),
        )
        self.assertEqual(
            h.rakenna_kiwi_haku("HEL", "BCN", TULEVA),
            h.rakenna_kiwi_haku(" hel ", " bcn ", TULEVA),
        )
        self.assertEqual(
            h.rakenna_ryanair_haku("HEL", "BCN", TULEVA),
            h.rakenna_ryanair_haku(" hel ", " bcn ", TULEVA),
        )

    def test_puuttuva_lahtopaiva_on_syotevirhe(self):
        with self.assertRaises(h.SyoteVirhe):
            h.rakenna_params("HEL", "BCN", None)
        with self.assertRaises(h.SyoteVirhe):
            h.rakenna_params("HEL", "BCN", None, paluu=PALUU)
        with self.assertRaises(h.SyoteVirhe):
            h.rakenna_kiwi_haku("HEL", "BCN", None)
        with self.assertRaises(h.SyoteVirhe):
            h.rakenna_ryanair_haku("HEL", "BCN", None)

    def test_valilaskujen_maara(self):
        for huono in (-1, True, "1", 1.5):
            with self.subTest(huono=huono):
                with self.assertRaises(h.SyoteVirhe):
                    h.rakenna_params("HEL", "BCN", TULEVA, max_stops=huono)

    def test_kiwi_ja_ryanair_tarkistavat_syotteen(self):
        with self.assertRaises(h.SyoteVirhe):
            h.rakenna_kiwi_haku("HEL", "BCN", TULEVA, paluu=AIEMPI)
        with self.assertRaises(h.SyoteVirhe):
            h.rakenna_kiwi_haku("XX", "BCN", TULEVA)
        with self.assertRaises(h.SyoteVirhe):
            h.rakenna_ryanair_haku("HEL", "BCN", "2027-13-01")

    def test_syotevirheen_koodi(self):
        self.assertEqual(h.SyoteVirhe.koodi, "syote")


if __name__ == "__main__":
    unittest.main()
