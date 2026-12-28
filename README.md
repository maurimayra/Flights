# Lentohaut

Ilmainen lentohintojen haku ilman API-avainta. Työkalu hakee hinnat Google Flightsin
julkiselta hakusivulta ja tulostaa halvimmat vaihtoehdot komentoriville. Jos Google ei
palauta hakutuloksia (esimerkiksi uuden selainversion takia), työkalu hakee hinnat
automaattisesti Kiwi.comin julkisesta GraphQL-rajapinnasta. Jos myös Kiwi epäonnistuu,
työkalu kokeilee Ryanairin julkista farfnd-rajapintaa (vain suorat Ryanair-lennot).
Komentorivillä on lisäksi valinnainen Playwright-varahaku (Skyscanner, Momondo ja
KAYAK). Se on erillisessä `selain_haku.py`-tiedostossa, ja Cloudflare Worker ei
tarvitse sitä.

Mukana on myös pieni Cloudflare Worker -ajo (`worker.py`), joka hakee reittien hinnat
ajastetusti ja tallentaa tuloksen luonnoksena D1-tietokantaan.

## Mitä työkalu tekee

- Tarkistaa hakutiedot (IATA-koodit, päivämäärät, matkustajamäärä ja luokka) ennen
  verkkopyyntoja.
- Rakentaa Google Flightsin hakuparametrit (`tfs`) ja parsii tulokset sivun
  `ds:1`-datasta. Ei API-avainta, ei kirjautumista, ei selainta.
- Jos Google palauttaa tyhjän sovelluskuoren, esto- tai rajoitussivun, hakee tulokset
  Kiwi.comin julkisesta GraphQL-rajapinnasta samaan muotoon. Jos myös Kiwi epäonnistuu,
  hakee tulokset Ryanairin julkisesta farfnd-rajapinnasta samaan muotoon. Jos Google,
  Kiwi ja Ryanair eivät palauta tuloksia, komentorivi kokeilee valinnaista
  Playwright-varahakua: Skyscanner, Momondo ja KAYAK.
- Näyttää hinnan, lähtöajan, keston, vaihtojen määrän, lentoyhtiöt ja lentonumerot.
  JSON-tuloksessa myös saapumisaika sisältää päivämäärän.
- Lisää jokaiseen tulokseen lähteen, hinnan iän ja hakuajan, omatoimivaihdon,
  lähtö- ja kohdekentät, jokaisen jalan tiedot erikseen sekä menopaluun meno- ja
  paluuosat erikseen. Puutteellisen tuloksen se merkitsee julkaisukelvottomaksi.
- Muodostaa yhdensuuntaisille vaihtoehdoille suoran varauslinkin Google Flightsin
  varaussivulle, kun lentonumerot ja päivämäärät saadaan (Google- ja
  Kiwi-varahaku). Linkki säilyttää haun matkustajamäärän ja matkustusluokan.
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

Valinnainen Playwright-varahaku komentoriville (ei tarvita Cloudflare Workerissa):

```bash
pip install -r requirements-selain.txt
playwright install chromium
```

Ilman Playwright-asennusta työkalu toimii ennallaan eikä yritä selainvarahakua.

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
| `--max-stops N` | ei | Sallittujen välilaskujen enimmäismäärä (`0` = vain suorat lennot) |
| `--adults N` | ei | Aikuisten määrä, oletus `1` |
| `--cabin` | ei | `economy`, `premium-economy`, `business` tai `first` |
| `--json` | ei | Tulostaa tulokset JSON-muodossa |
| `--no-playwright` | ei | Ohittaa valinnaisen selainvarahaun (Skyscanner, Momondo, KAYAK) |

Työkalu tarkistaa ennen hakua, että lentokenttäkoodit ovat kolmen kirjaimen
IATA-koodeja (isot ja pienet kirjaimet sekä ympärillä olevat välilyönnit hyväksytään),
päivämäärät ovat kelvollisia ja muodossa `YYYY-MM-DD`, lähtöpäivä ei ole mennyt,
lähtö- ja kohdekenttä eivät ole samat, paluupäivä ei ole ennen lähtöpäivää ja
aikuisia on 1–9. Virheellinen syöte antaa selkeän virheilmoituksen eikä käynnistä
hakua.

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

Oikea ajo 27.12.2026 reitille HEL–BCN (2027-02-10) palautti Kiwi-varahaun kautta
30 vaihtoehtoa, joista halvin oli 71 EUR. Tulosteen muoto:

```text
30 vaihtoehtoa, halvin 71 EUR

     71 EUR  2027-02-10 21:45   740 min  1 vaihto  Ryanair/Wizz Air UK  FR 9144, W9 5361
     85 EUR  2027-02-10 21:45  1490 min  1 vaihto  Ryanair/easyJet  FR 9144, U2 8059
    ...

Varauslinkki (halvin): https://www.google.com/travel/flights/booking?tfs=...
```

Aika, kesto, lentonumerot ja vaihtoehtojen määrä ovat esimerkkejä muodosta.
Komentorivin taulukkotuloste merkitsee julkaisukelvottomat rivit tekstillä
`(julkaisukelvoton: ...)` ja valitsee halvimman hinnan sekä varauslinkin vain
julkaisukelpoisista tuloksista.

JSON-tulosteessa jokaisella vaihtoehdolla on nämä kentät:

```json
{
  "hinta": 71,
  "valuutta": "EUR",
  "lennot_yht": "Ryanair/Wizz Air UK",
  "lahto": "2027-02-10 21:45",
  "saapuminen": "2027-02-11 09:05",
  "kesto_min": 740,
  "vaihdot": 1,
  "co2_g": null,
  "lennot": ["FR 9144", "W9 5361"],
  "varauslinkki": "https://www.google.com/travel/flights/booking?tfs=...",
  "lahde": "kiwi",
  "haettu": "2026-12-27T13:30:00Z",
  "hinnan_ika_min": 0,
  "omatoimivaihto": null,
  "lahto_koodi": "HEL",
  "kohde_koodi": "BCN",
  "osat": [
    {
      "lahto_koodi": "HEL",
      "kohde_koodi": "STN",
      "lahto": "2027-02-10 21:45",
      "saapuminen": "2027-02-10 22:55",
      "kesto_min": 70,
      "lentoyhtio": "FR",
      "lentonumero": "9144"
    },
    {
      "lahto_koodi": "STN",
      "kohde_koodi": "BCN",
      "lahto": "2027-02-11 07:10",
      "saapuminen": "2027-02-11 09:05",
      "kesto_min": 115,
      "lentoyhtio": "W9",
      "lentonumero": "5361"
    }
  ],
  "menopaluu": null,
  "julkaisukelpoinen": true,
  "puutteet": []
}
```

- `lahto` ja `saapuminen` ovat paikallista aikaa muodossa `YYYY-MM-DD HH:MM`.
  `saapuminen` sisältää saapumispäivän, joten yölennot näkyvät seuraavan päivän
  päivämäärällä. Jos aika tai päivämäärä puuttuu lähteestä, kenttä on tyhjä ja tulos
  merkitään julkaisukelvottomaksi.
- `kesto_min` on koko matkan aika minuutteina: lennot ja vaihdot. Menopaluulla se on
  meno- ja paluusuunnan yhteenlaskettu aika.
- `lennot` sisältää jokaisen lennon numeron muodossa `yhtiö numero`.
- `varauslinkki` on suora linkki varaussivulle. Se muodostetaan vain yhdensuuntaisille
  hauille, koska menopaluun paluulentoja ei ole hakutuloksessa. Linkki säilyttää
  haun aikuisten määrän ja matkustusluokan.
- `lahde` kertoo hakutuloksen lähteen: `google`, `kiwi`, `ryanair`, `skyscanner`,
  `momondo` tai `kayak`.
- `haettu` on aika UTC-muodossa (`YYYY-MM-DDTHH:MM:SSZ`), jolloin hinta haettiin.
  `hinnan_ika_min` on hinnan ikä minuutteina tästä ajasta laskettuna. Tuoreessa
  hakukierroksessa se on `0`, ja vanhenevan tuloksen ikä saadaan vertaamalla
  `haettu`-aikaa nykyhetkeen (funktio `hinnan_ika_min`).
- `omatoimivaihto` on `false`, jos lento on suora, `true`, jos selainkortti kertoo
  omatoimivaihdosta, ja `null`, jos lähde ei kerro sitä (yleensä vaihdollinen
  Google- tai Kiwi-lento).
- `lahto_koodi` ja `kohde_koodi` ovat reitin lähtö- ja kohdekenttä. Menopaluussa
  `kohde_koodi` on meno-osan kohdekenttä.
- `osat` sisältää jokaisen lentojalan erikseen: `lahto_koodi`, `kohde_koodi`,
  `lahto`, `saapuminen`, `kesto_min`, `lentoyhtio` ja `lentonumero`.
- `menopaluu` on yhdensuuntaisella `null`. Menopaluulla se on
  `{"meno": [...], "paluu": [...]}`, joissa kummassakin on saman muotoiset
  jalkaosat kuin `osat`-listassa. `osat` sisältää silti kaikki jalat peräkkäin.
- `julkaisukelpoinen` ja `puutteet` kertovat, kelpaako tulos julkaistavaksi.
  `julkaisukelpoinen` on `true`, kun hinta, valuutta, lähde, aikaleima, ajat,
  kesto, vaihdot, kenttäkoodit ja jalkojen tiedot ovat kunnossa ja menopaluulla on
  sekä meno- että paluuosa. Muuten se on `false` (julkaisukelvoton) ja `puutteet`
  listaa puuttuvat tai virheelliset kentät, esimerkiksi `["osat"]` tai
  `["osat.lentonumero"]`. Tulosta ei poisteta hakutuloksesta.
- `lennot_yht` voi olla tyhjä merkkijono omatoimivaihtokortissa, jossa lukee
  esimerkiksi "Useita" tai "Multiple airlines".
- `co2_g` voi olla `null`, kun tulos tulee Kiwi- tai Ryanair-varahausta tai
  selainvarahausta (ne eivät anna CO2-tietoa).

## Testit

Regressiotestit tarkistavat parserit, syötetarkistuksen ja varahakuketjun. Testit
käyttävät vain Pythonin standardikirjastoa. Ne eivät tarvitse verkkoa, Playwrightia
eikä Cloudflare-ympäristöä.

```bash
python3 -m unittest discover -s tests -t . -v
```

GitHub Actions ajaa samat testit jokaisesta pushista ja vetopyynnöstä
(`.github/workflows/testit.yml`).

## Cloudflare Worker ja D1 (valinnainen)

`worker.py` hakee `routes`-taulun aktiiviset reitit D1:stä, hakee niiden hinnat ja
tallentaa tuloksen `drafts`-tauluun (`status = 'draft'`, `result_json` sisältää samat
kentät kuin komentorivin JSON, mukaan lukien `lennot`, `varauslinkki`, `lahde`,
`haettu`, `hinnan_ika_min`, `omatoimivaihto`, `lahto_koodi`, `kohde_koodi`, `osat`,
`menopaluu`, `julkaisukelpoinen` ja `puutteet`). Worker tallentaa
luonnokseen myös julkaisukelvottomat tulokset, jotta raakadata ei katoa. Jatkokäsittelyn
pitää jättää ne julkaisematta `julkaisukelpoinen`-kentän perusteella. `cheapest_price`
ja `result_count` lasketaan vain julkaisukelpoisista tuloksista; jos yhtään
julkaisukelpoista tulosta ei ole, `result_count` on 0 ja `cheapest_price` on `null`.
Jos Googlen
haku epäonnistuu tai palauttaa tyhjän tuloksen, worker kokeilee Kiwi-varahakua ja sen
jälkeen Ryanair-varahakua ennen virheen tallentamista. Myös tyhjä Kiwi- tai
Ryanair-tulos siirtää seuraavaan varahakuun. Jos kaikki haut epäonnistuvat, tallennettu
`status` ja päävirheviesti ovat Googlen haun mukaiset. `result_json` sisältää lisäksi
`vaiheet`-listan, johon on kirjattu jokaisen kokeillun vaiheen (`google`, `kiwi`,
`ryanair`) virhekoodi ja viesti tai nollatulos:

```json
{
  "virhe": "rakenne",
  "viesti": "Google palautti tyhjän sovelluskuoren ilman lentorivejä.",
  "vaiheet": [
    {"lahde": "google", "koodi": "rakenne", "viesti": "Google palautti tyhjän sovelluskuoren ilman lentorivejä."},
    {"lahde": "kiwi", "koodi": "tuntematon", "viesti": "Kiwi-varahaku epäonnistui (HTTP 500)."},
    {"lahde": "ryanair", "tulos": 0}
  ]
}
```

Worker tarkistaa reitin syötteet samalla tavalla kuin komentorivi. Worker ei käytä
Playwright-varahakua eikä tarvitse `selain_haku.py`-tiedostoa.

Workerin Kiwi-varahaku on testattu oikeassa Cloudflare-ympäristössä 24.12.2026
väliaikaisella tilillä reitillä HEL–BCN 2027-02-10. Kun Googlen haku epäonnistui,
Kiwi-varahaku palautti 30 vaihtoehtoa (halvin 83 EUR) ja luonnos tallentui D1:een
(`status = 'draft'`, `cheapest_price = 83`, `result_count = 30`).

Ryanair-varahaku on testattu 24.12.2026 reiteillä DUB–BCN 2027-02-03 (1 vaihtoehto,
halvin 14,99 EUR, lento FR 6395) ja HEL–STN 2027-02-10 (1 vaihtoehto, halvin 22,52 EUR,
lento FR 9144). Reitillä HEL–BCN Ryanair ei tarjoa suoraa lentoa, joten haku palauttaa
0 vaihtoehtoa.

Hakujen väliin jää tahdistus: worker odottaa 12 sekuntia ennen seuraavaa reittiä.
Jos haku epäonnistuu, worker yrittää uudelleen ja odottaa syyn mukaan: esto
(HTTP 401, 403 tai 451) 30 s, rate limit (HTTP 429) 60 s, varmistussivu tai tyhjä
sovelluskuori 1 s ja 2 s. Muu rakennevirhe (myös `errorHasStatus: true`) palautuu
heti ilman uudelleenyritystä. Epäonnistunut haku tallentuu myös
`drafts`-tauluun, jossa `status` on virheen koodi ja `result_json` sisältää
virheen viestin:

| `status` | Merkitys |
| --- | --- |
| `draft` | Haku onnistui, luonnos tallennettiin |
| `esto` | Google esti pyynnön (esto-, captcha- tai consent-sivu, HTTP 401, 403 tai 451) |
| `rate_limit` | Google rajoitti pyyntöjä (HTTP 429 tai liian monta hakua) |
| `rakenne` | Sivun rakenne muuttui tai tuloksia ei saatu |
| `syote` | Reitin tiedot ovat virheelliset (esim. huono IATA-koodi tai päivämäärä) |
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
  Kiwi.comin julkista GraphQL-rajapintaa, jos Google ei palauta tuloksia. Jos myös
  Kiwi epäonnistuu, työkalu kokeilee Ryanairin `farfnd`-rajapintaa ja komentorivillä
  lopuksi valinnaista Playwright-varahakua. Varahaut palauttavat samat kentät ja
  tukevat vain economy-luokkaa. Kiwi muodostaa varauslinkin yhdensuuntaisille
  lennoille; Ryanair- ja selainvarahaku eivät muodosta sitä. CO2-tieto (`co2_g`) on
  varahauissa `null`. Google- ja Kiwi-varahaku eivät kerro omatoimivaihdosta, joten
  niiden vaihdollisissa tuloksissa `omatoimivaihto` on `null`; selainvarahaku tunnistaa
  sen kortin tekstistä ja Ryanair-varahaku palauttaa vain suoria lentoja (`false`).
  Jos kaikki haut epäonnistuvat, päävirhe on Googlen haun virhe ja
  `result_json`-kentän `vaiheet`-lista kertoo kaikkien vaiheiden virheet.
- **Käyttöehdot.** Googlen ja Kiwi.comin sivujen automaattinen skreidaus on niiden
  käyttöehtojen vastaista. Käytä työkalua henkilökohtaisesti ja harvakseltaan, älä
  suurtehoisesti.
- **Kiwi-varahaku.** Varahaku käyttää julkista GraphQL-rajapintaa ilman API-avainta,
  joten Kiwi voi muuttaa tai rajoittaa sitä. Varahaku palauttaa enintään 30 halvinta
  vaihtoehtoa ja tukee vain economy-luokkaa.
- **Ryanair-varahaku.** Kolmas varahaku käyttää Ryanairin julkista `farfnd`-rajapintaa
  ilman API-avainta. Se palauttaa vain suorat Ryanair-lennot, vain yhdensuuntaiset
  lennot, vain economy-luokan ja vain yhden aikuisen. `omatoimivaihto` on `false`,
  mutta `co2_g` ja `varauslinkki` ovat `null`. Jos vastauksesta puuttuu lentokenttien
  IATA-koodit, tulos merkitään julkaisukelvottomaksi. Muilla reiteillä haku palauttaa
  0 vaihtoehtoa.
- **Playwright-varahaku (valinnainen, vain komentorivi).** Jos Google, Kiwi ja Ryanair
  eivät palauta tuloksia, komentorivi avaa Chromiumin tavallisella selainprofiililla ja
  hakee tulokset Skyscannerista, Momondosta ja KAYAKista. Se tukee vain yhdensuuntaisia
  lentoja, economy-luokkaa ja yhtä aikuista. `max_stops` suodattaa tulokset myös
  selainhaussa. `lennot` on tyhjä lista eikä `varauslinkki`-linkkiä muodosteta, koska
  sivun tekstistä ei saada lentonumeroita eikä jalkojen tietoja. Siksi selainhaun
  tulokset ovat julkaisukelvottomia (`julkaisukelpoinen: false`, ja `puutteet`
  sisältää `osat`). Jos kortista ei saada vaihtojen määrää, `vaihdot` on `null`,
  `puutteet` sisältää myös `vaihdot` ja `max_stops` ohittaa tuloksen.
  `lahto_koodi` ja `kohde_koodi` tulevat hakupyynnöstä.
  `omatoimivaihto` on `true`, jos kortin teksti kertoo omatoimivaihdosta, muuten
  `false`. `saapuminen` sisältää päivämäärän, joka
  lasketaan kortin päiväsiirtymästä (`+1`) tai kellonaikojen perusteella. `co2_g` on
  `null`. `lennot_yht` voi olla tyhjä omatoimivaihtokortissa. KAYAK näyttää hinnan sivun omassa valuutassa
  (esimerkiksi USD); `valuutta`-kenttä kertoo todellisen valuutan. Selainvarahaku on
  hidas (noin 10–20 sekuntia palvelua kohden). Skyscanner voi estää datakeskus-IP:n
  captchalla, vaikka Momondo ja KAYAK toimivat. Cloudflare Worker ei käytä tätä
  varahakua.
- **Nopeat peräkkäiset haut ja verkkohäiriöt.** Google rajoittaa pyyntöjä. Kun
  vastaus on HTTP 401, 403, 451 tai 429, tai kun verkkoyhteys katkeaa, komentorivi
  yrittää kolme kertaa ja odottaa välissä 5 ja 10 sekuntia. Muut HTTP 4xx- ja
  5xx-vastaukset (esimerkiksi 400, 404, 500 ja 503) palauttavat rakennevirheen heti
  ilman uudelleenyritystä. Verkkoyhteysvirheet ja odottamattomat HTTP-vastaukset
  siirtävät haun varahakuihin. Worker yrittää samalla tavalla kolme kertaa ja pitää
  estona HTTP-vastauksia 401, 403 ja 451. Worker odottaa 12 sekuntia reittien
  välissä ja pidempään eston (30 s) tai rate limitin (60 s) jälkeen.
- **Varmistussivu ja tyhjä sovelluskuori (FLI:n tapa).** Jos Google palauttaa
  "Verifying..."-varmistussivun (`/sgsync`) tai tyhjän sovelluskuoren ilman
  lentorivejä, työkalu tyhjentää evästeet (uusi istunto) ja yrittää enintään kolme
  kertaa tauoilla 1 s ja 2 s. Testi 25.12.2026: Google palautti yhä tyhjän
  sovelluskuoren, joten evästeiden tyhjennys ei palauttanut Googlen tuloksia.
  Myös FLI-repo v0.11.1 itse antoi samasta syystä virheen (`no flights array at
  inner[2]/[3]`). Myös 27.12.2026 Google palautti tyhjän sovelluskuoren ja
  verifying-sivun; Kiwi-varahaku palautti 30 vaihtoehtoa (halvin 71 EUR). Googlen
  virhetila `errorHasStatus: true` palauttaa rakennevirheen heti ilman
  uudelleenyritystä. Siksi haku jatkuu edelleen Kiwi-varahakuun.
- **Vain yhdensuuntainen varauslinkki.** Menopaluun `varauslinkki` on `null`.
  Menopaluun `menopaluu`-kenttä sisältää meno- ja paluuosat erikseen. Google-parseri
  jakaa osat meno- ja paluuosaan haun kohdekentän perusteella; jos jakoa ei saada,
  tulos merkitään julkaisukelvottomaksi (`puutteet` sisältää `menopaluu`).
- **Ei monivaiheisia (multi-city) hakuja.** `rakenna_params` tukee yhtä tai kahta
  matkasuuntaa.
- **Ei suodattimia tuloksille.** Lentoyhtiö-, aikaikkuna- ja vaihtoaikasuodattimia ei
  ole.
- **Cloudflare Workers -ympäristö.** Googlen haku voi estää datakeskus-IP:t.
  Kiwi-varahaku on testattu oikeassa Cloudflare-ympäristössä, mutta Googlen haku voi
  silti epäonnistua. Testaa worker omalla tililläsi ennen tuotantoa.

## Playwright-varahaun testit (25.12.2026 ja 28.12.2026)

Selainhaku käyttää tavallista Chromium-profiilia: selain käynnistyy ilman
automaatioliitteitä, käyttäjätunniste vastaa selaimen oikeaa Chrome-versiota,
ikkuna on 1440×900, kieli on `fi-FI`, aikavyöhyke on `Europe/Helsinki` ja
`navigator.webdriver` on piilotettu. Ensisijaisesti käytetään uutta headless-tilaa
(`channel="chromium"`), jotta selain ei kerro olevansa HeadlessChrome.

Oikea Playwright-ajo 25.12.2026 virtuaalikoneesta:

| Reitti | Sivu | Kortit | Tulokset | Halvin |
| --- | --- | ---: | ---: | --- |
| HEL–LHR 5.3.2027 | Skyscanner | 0 | 0 | captcha |
| HEL–LHR 5.3.2027 | Momondo | 56 | 50 | 90 EUR, Scandinavian Airlines |
| HEL–LHR 5.3.2027 | KAYAK | 63 | 50 | 97 USD, Scandinavian Airlines |
| HEL–BCN 10.2.2027 | Skyscanner | 0 | 0 | captcha |
| HEL–BCN 10.2.2027 | Momondo | 58 | 50 | 56 EUR, Ryanair/Wizz Air |
| HEL–BCN 10.2.2027 | KAYAK | 62 | 50 | 61 USD, Ryanair/Wizz Air |

Skyscanner ohjasi sekä hakusivun että etusivun PerimeterX-captchaan tästä
virtuaalikoneesta kaikilla kokeilluilla profiileilla. Momondo ja KAYAK toimivat, ja
`hae_selain` palautti molemmilla reiteillä 50 tulosta Momondosta, kun Skyscanner
ohitettiin. Pois jääneet kortit olivat mainoksia, tyhjiä tai hinnattomia rivejä.

Oikea Playwright-ajo 28.12.2026 virtuaalikoneesta (Momondo):

| Reitti | Sivu | Kortit | Tulokset | Halvin |
| --- | --- | ---: | ---: | --- |
| HEL–BCN 10.2.2027 | Momondo | 58 | 50 | 53 EUR, Ryanair/Wizz Air |

Kaikki 50 tulosta olivat julkaisukelvottomia, koska Momondon kortin tekstistä ei
saada jalkojen tietoja: `osat` on tyhjä ja `puutteet` sisältää `osat`. Haku kesti
noin 15 sekuntia.

Skyscanner-parseri on testattu aiemmin pilviselaimella kerätyillä oikeilla
tuloskorteilla: 11 korttia, 11 tulosta, halvin 62 EUR (Ryanair/easyJet).
KAYAK/Momondo-parserin testeissä korjattiin, että sivun valikkoteksti (esim.
"Siirry tuloksen tietoihin") ei päädy lentoyhtiöksi, pelkillä isoilla kirjaimilla
kirjoitetut lentoyhtiöt (KLM, SAS) tunnistetaan, eivätkä lentokenttäkoodit (HEL,
BCN, AMS) tai hintaluokat (esim. "Economy Superlight" tai "Standard") tule
lentoyhtiöiksi. Omatoimivaihtokorteissa "Useita" ja "Multiple airlines" eivät tule
lentoyhtiönimeksi. Sama valikkotekstien suodatus on nyt myös Skyscanner-parserissa.

## Jatkokehitysideoita

- Menopaluun varauslinkki (vaatii paluulennon tietojen hakemisen erikseen).
- Yhteinen Googlen haku- ja virheluokittelufunktio komentoriville ja workerille,
  jotta niiden käytös ei eroa vahingossa.
- `Retry-After`-otsikon käyttö HTTP 429 -vastauksessa kiinteän 60 sekunnin odotuksen
  sijaan, jos Google antaa otsikon.
- Workerin hintahistoria: vertaa uutta halvinta hintaa edelliseen luonnokseen.
- Selkeämpi virheilmoitus, jos `primp`-paketti puuttuu (ehdota
  `pip install -r requirements.txt`).
- Selainhaku: menopaluu ja useampi matkustaja.
- CO2-tiedot ja muut matkustusluokat Kiwi-varahakuun.

## Lisenssi

MIT. Katso [LICENSE](LICENSE).
