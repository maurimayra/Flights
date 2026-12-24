# Lentohaut

Ilmainen lentohintojen haku ilman API-avainta. Työkalu hakee hinnat Google Flightsin
julkiselta hakusivulta ja tulostaa halvimmat vaihtoehdot komentoriville. Jos Google ei
palauta hakutuloksia (esimerkiksi uuden selainversion takia), työkalu hakee hinnat
automaattisesti Kiwi.comin julkisesta GraphQL-rajapinnasta. Jos myös Kiwi epäonnistuu,
työkalu kokeilee Ryanairin julkista farfnd-rajapintaa (vain suorat Ryanair-lennot).

Mukana on myös pieni Cloudflare Worker -ajo (`worker.py`), joka hakee reittien hinnat
ajastetusti ja tallentaa tuloksen luonnoksena D1-tietokantaan.

## Mitä työkalu tekee

- Rakentaa Google Flightsin hakuparametrit (`tfs`) ja parsii tulokset sivun
  `ds:1`-datasta. Ei API-avainta, ei kirjautumista, ei selainta.
- Jos Google palauttaa tyhjän sovelluskuoren, esto- tai rajoitussivun, hakee tulokset
  Kiwi.comin julkisesta GraphQL-rajapinnasta samaan muotoon. Jos myös Kiwi epäonnistuu,
  hakee tulokset Ryanairin julkisesta farfnd-rajapinnasta samaan muotoon.
- Näyttää hinnan, lähtöajan, keston, vaihtojen määrän, lentoyhtiöt ja lentonumerot.
- Muodostaa jokaiselle yhdensuuntaiselle vaihtoehdolle suoran varauslinkin
  Google Flightsin varaussivulle.
- Toimii sekä komentoriviltä että Cloudflare Workerin `scheduled()`-ajossa.

## Asennus

Vaatimukset: Python 3.10 tai uudempi ja internetyhteys.

```bash
git clone https://github.com/maurimayra/Flights.git
cd Flights
python3 -m venv .venv
source .venv/bin/activate        # Windowsissa: .venv\Scripts\activate
pip install -r requirements.txt
```

## Käyttö

```bash
python hae_lennot.py HEL BCN 2027-02-10
```

### Parametrit

| Parametri | Pakollinen | Selitys |
| --- | --- | --- |
| `lahto` | kyllä | Lähtökentän koodi, esim. `HEL` |
| `kohde` | kyllä | Kohdekentän koodi, esim. `BCN` |
| `pvm` | kyllä | Lähtöpäivä muodossa `YYYY-MM-DD` |
| `--return PVM` | ei | Paluupäivä. Ilman tätä haetaan yhdensuuntaisia lentoja. |
| `--currency EUR` | ei | Valuutta, oletus `EUR` |
| `--lang fi` | ei | Kieli, oletus `fi` |
| `--max-stops N` | ei | Sallittujen välilaskujen enimmäismäärä |
| `--adults N` | ei | Aikuisten määrä, oletus `1` |
| `--cabin` | ei | `economy`, `premium-economy`, `business` tai `first` |
| `--json` | ei | Tulostaa tulokset JSON-muodossa |

### Esimerkkejä

```bash
# Yhdensuuntainen haku, tuloste taulukkona
python hae_lennot.py HEL BCN 2027-02-10

# Menopaluu, enintään yksi välilasku, JSON-tuloste
python hae_lennot.py HEL BCN 2027-02-10 --return 2027-02-17 --max-stops 1 --json

# Halvimmat vaihtoehdot kolmelle aikuiselle business-luokassa
python hae_lennot.py HEL LHR 2027-03-05 --adults 3 --cabin business
```

### Esimerkkituloste

Oikea ajo 15.12.2026 reitille HEL–BCN (2027-02-10) palautti 6 vaihtoehtoa, joista
halvin oli 105 EUR Air Balticlla. Tulosteen muoto:

```text
6 vaihtoehtoa, halvin 105 EUR

    105 EUR  2027-02-10 08:00  245 min  0 vaihtoa  Air Baltic  BT 123
    118 EUR  2027-02-10 12:35  310 min  1 vaihtoa  Finnair/Air Baltic  AY 123, BT 456
    ...

Varauslinkki (halvin): https://www.google.com/travel/flights/booking?tfs=...
```

Aika, kesto, lentonumerot ja vaihtoehtojen määrä ovat esimerkkejä muodosta.

JSON-tulosteessa jokaisella vaihtoehdolla on nämä kentät:

```json
{
  "hinta": 105,
  "valuutta": "EUR",
  "lennot_yht": "Air Baltic",
  "lahto": "2027-02-10 08:00",
  "saapuminen": "11:25",
  "kesto_min": 205,
  "vaihdot": 0,
  "co2_g": 120000,
  "lennot": ["BT 123"],
  "varauslinkki": "https://www.google.com/travel/flights/booking?tfs=..."
}
```

- `lennot` sisältää jokaisen lennon numeron muodossa `yhtiö numero`.
- `varauslinkki` on suora linkki varaussivulle. Se muodostetaan vain yhdensuuntaisille
  hauille, koska menopaluun paluulentoja ei ole hakutuloksessa.
- `co2_g` voi olla `null`, kun tulos tulee Kiwi-varahausta (Kiwi ei anna CO2-tietoa).

## Cloudflare Worker ja D1 (valinnainen)

`worker.py` hakee `routes`-taulun aktiiviset reitit D1:stä, hakee niiden hinnat ja
tallentaa tuloksen `drafts`-tauluun (`status = 'draft'`, `result_json` sisältää samat
kentät kuin komentorivin JSON, mukaan lukien `lennot` ja `varauslinkki`). Jos Googlen
haku epäonnistuu, worker kokeilee Kiwi-varahakua ja sen jälkeen Ryanair-varahakua ennen
virheen tallentamista. Jos kaikki haut epäonnistuvat, tallennettu `status` ja virheviesti
ovat Googlen haun mukaiset.

Workerin Kiwi-varahaku on testattu oikeassa Cloudflare-ympäristössä 24.12.2026
väliaikaisella tilillä reitillä HEL–BCN 2027-02-10. Kun Googlen haku epäonnistui,
Kiwi-varahaku palautti 30 vaihtoehtoa (halvin 83 EUR) ja luonnos tallentui D1:een
(`status = 'draft'`, `cheapest_price = 83`, `result_count = 30`).

Ryanair-varahaku on testattu 24.12.2026 reiteillä DUB–BCN 2027-02-03 (1 vaihtoehto,
halvin 14,99 EUR, lento FR 6395) ja HEL–STN 2027-02-10 (1 vaihtoehto, halvin 22,52 EUR,
lento FR 9144). Reitillä HEL–BCN Ryanair ei tarjoa suoraa lentoa, joten haku palauttaa
0 vaihtoehtoa.

Hakujen väliin jää tahdistus: worker odottaa 12 sekuntia ennen seuraavaa reittiä.
Jos haku epäonnistuu, worker yrittää uudelleen ja odottaa syyn mukaan: esto 30 s,
rate limit 60 s, rakennevirhe 5 s ja 10 s. Epäonnistunut haku tallentuu myös
`drafts`-tauluun, jossa `status` on virheen koodi ja `result_json` sisältää
virheen viestin:

| `status` | Merkitys |
| --- | --- |
| `draft` | Haku onnistui, luonnos tallennettiin |
| `esto` | Google esti pyynnön (esto-, captcha- tai consent-sivu, HTTP 403) |
| `rate_limit` | Google rajoitti pyyntöjä (HTTP 429 tai liian monta hakua) |
| `rakenne` | Sivun rakenne muuttui tai tuloksia ei saatu |
| `tuntematon` | Muu virhe, esimerkiksi verkkoyhteysvirhe |

```bash
# 1. Luo D1-tietokanta ja kopioi sen id wrangler.jsonc-tiedostoon
npx wrangler@4 d1 create lennot

# 2. Vaihda wrangler.jsonc-tiedostoon oikea database_id

# 3. Luo taulut ja aloitusreitti
npx wrangler@4 d1 migrations apply lennot --remote

# 4. Julkaise worker
npx wrangler@4 deploy
```

Ajastus on `wrangler.jsonc`-tiedostossa (`triggers.crons`, oletus joka päivä klo 06:00
UTC). Paikallinen kokeilu:

```bash
npx wrangler@4 d1 migrations apply lennot --local
npx wrangler@4 dev --test-scheduled
curl "http://127.0.0.1:8787/cdn-cgi/handler/scheduled?cron=0+6+*+*+*"
```

## Tunnetut rajoitteet

- **Google voi estää tai rikkoa haun.** Kyseessä on julkinen sivun parsinta, ei
  virallinen API. Google voi muuttaa sivua milloin tahansa. **16.12.2026 alkaen**
  Google Flightsin uusi selainversio palauttaa pelkän sovelluskuoren, joka lataa
  hakutulokset vasta selaimessa, joten pelkkä HTTP-haku voi palauttaa virheen
  "Google palautti sivun ilman hakutuloksia". Siksi työkalu kokeilee automaattisesti
  Kiwi.comin julkista GraphQL-rajapintaa, jos Google ei palauta tuloksia. Varahaku
  palauttaa samat kentät ja varauslinkin yhdensuuntaisille lennoille, mutta ei sisällä
  CO2-tietoa (`co2_g: null`) ja tukee vain economy-luokkaa. Jos molemmat haut
  epäonnistuvat, virhe on Googlen haun virhe.
- **Käyttöehdot.** Googlen ja Kiwi.comin sivujen automaattinen skreidaus on niiden
  käyttöehtojen vastaista. Käytä työkalua henkilökohtaisesti ja harvakseltaan, älä
  suurtehoisesti.
- **Kiwi-varahaku.** Varahaku käyttää julkista GraphQL-rajapintaa ilman API-avainta,
  joten Kiwi voi muuttaa tai rajoittaa sitä. Varahaku palauttaa enintään 30 halvinta
  vaihtoehtoa ja tukee vain economy-luokkaa.
- **Ryanair-varahaku.** Kolmas varahaku käyttää Ryanairin julkista `farfnd`-rajapintaa
  ilman API-avainta. Se palauttaa vain suorat Ryanair-lennot, vain yhdensuuntaiset
  lennot, vain economy-luokan ja vain yhden aikuisen. `co2_g` ja `varauslinkki` ovat
  `null`. Muilla reiteillä haku palauttaa 0 vaihtoehtoa.
- **Nopeat peräkkäiset haut.** Google rajoittaa pyyntöjä. Komentorivi yrittää kolme
  kertaa ja odottaa välissä 5 ja 10 sekuntia. Worker odottaa 12 sekuntia reittien
  välissä ja pidempään eston (30 s) tai rate limitin (60 s) jälkeen.
- **Vain yhdensuuntainen varauslinkki.** Menopaluun `varauslinkki` on `null`.
- **Ei monivaiheisia (multi-city) hakuja.** `rakenna_params` tukee yhtä tai kahta
  matkasuuntaa.
- **Ei suodattimia tuloksille.** Lentoyhtiö-, aikaikkuna- ja vaihtoaikasuodattimia ei
  ole vielä toteutettu.
- **Cloudflare Workers -ympäristö.** Googlen haku voi estää datakeskus-IP:t.
  Kiwi-varahaku on testattu oikeassa Cloudflare-ympäristössä, mutta Googlen haku voi
  silti epäonnistua. Testaa worker omalla tililläsi ennen tuotantoa.

## Jatkokehitysideoita

- Suodattimet: lentoyhtiöt, lähtö- ja saapumisaikaikkuna, kesto ja vaihtoaikarajat.
- Varauslinkki myös menopaluulle (vaatii paluulennon hakemisen erikseen).
- CO2-tiedot ja muut matkustusluokat myös Kiwi-varahakuun.
- Selainpohjainen haku (esim. Playwright), jos Google ja Kiwi estävät HTTP-haun.

## Lisenssi

MIT. Katso [LICENSE](LICENSE).
