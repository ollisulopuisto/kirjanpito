# Kirjanpito

Kirjanpito-ohjelma pienelle suomalaiselle osakeyhtiölle. Päätteessä toimiva
Textual-sovellus hoitaa koko ketjun: tiliotteet pankista, ostolaskut ja
kuitit, myyntilaskut, palkat, verot ja tilinpäätöksen. Kirjanpito
rakennetaan aina uudelleen lähdeaineistosta (tiliotteet, tositteet ja käsin
tehty päiväkirja), joten virheen korjaus on sääntö tai korjausrivi, ei
käsin muokattu saldo.

Ohjelma on tehty yhden yhtiön tarpeisiin. Lue kohta
[Oletukset ja rajoitukset](#oletukset-ja-rajoitukset) ennen kuin käytät sitä
omassa kirjanpidossasi.

---

## Mitä se tekee

**Pankki**
- Noutaa Wisen tiliotteet Enable Bankingin PSD2-rajapinnasta tai Wise Platform
  API:sta. Holvin tiliotteet ladataan CSV:nä.
- Täsmäyttää pankkitapahtumat kirjanpitoon: päivämäärässä ja summassa
  sallitaan pieni heitto, ja tilien väliset siirrot tunnistetaan.
- Muuntaa USD-tapahtumat EKP:n tai Wisen kurssilla.
- Laskee Wisen säästötilien (jarien) tavoitesaldot ja ennustaa kassan.

**Ostot**
- Noutaa saapuvat verkkolaskut Maventasta (Finvoice 3.0).
- Lukee PDF-laskut ja kuitit: ensin tekstikerros, sitten OCR, ja viimeisenä
  keinona Claude, joka lukee sivun kuvana. Toimittajakohtaiset säännöt ovat
  tiedostossa `invoice_profiles.yaml`.
- Ehdottaa laskulle kirjauksen ja tekee Wiseen maksuluonnoksen eräpäivää
  edeltäväksi arkipäiväksi. Maksut allekirjoitetaan omalla RSA-avaimella.
- Kokoaa omalla kortilla maksetut kuitit kulukorvaukseksi.
- Siirtyvä osto (`x` Tositteet-välilehdellä): tilauksesta velaksi kirjatun
  oston myöhemmät maksut, myös seuraavalla tilikaudella ja useassa erässä,
  kuittaavat velan eivätkä kirjaudu uudeksi kuluksi. Laskun kirjaaminen vaatii
  vahvistuksen. Tiedot ovat tiedostossa `siirtyvat_ostot.json`. Jos muu saman
  toimittajan maksu kohdistuu ostoon, lisää sen Wise-tunniste (näkyy
  tarkistuksissa) merkinnän `ohita`-listaan.

**Myynti**
- Tekee myyntilaskun PDF:nä ja Finvoice-XML:nä. Laskunumero ja viite
  muodostetaan automaattisesti, ja keskeneräisen laskun voi tallentaa
  luonnokseksi.
- Sisältää asiakas- ja tuoterekisterin. Asiakkaan nimi ja osoite haetaan
  Y-tunnuksella YTJ:stä ja verkkolaskuosoite verkkolaskuosoite.fi:stä.
- Täsmäyttää Stripen kautta tulleet jäsenmaksut ja palkkiot.

**Palkat ja verot**
- Hakee verokortin Vero API:sta ja laskee ennakonpidätyksen ja työnantajan
  sairausvakuutusmaksun.
- Palkanmaksu (`h`): laskelma, palkkatietoilmoitus, tosite, osakaslainan
  kuittaus ja maksuluonnos Wiseen yhdestä lomakkeesta (YEL-vakuutettu osakas).
- Lähettää palkkatietoilmoituksen ja työnantajan erillisilmoituksen
  Tulorekisteriin allekirjoitetulla SOAP-kutsulla.
- Noutaa verotilin tapahtumat Verohallinnolta ja vertaa niitä kirjanpitoon.
- Tekee ALV-laskelman, veroilmoituksen 6B pohjan ja maksuluonnoksen
  oma-aloitteisille veroille.

**Kirjanpito ja tilinpäätös**
- Tositteiden ja tilien selaus, haku ja korjaukset sekä tilikauden vaihto.
- Tarkistukset: aukot tositenumeroinnissa, tuplakirjaukset, väärät
  vastatilit, negatiivinen pankkisaldo, saldojen jatkuvuus pankin ja
  pääkirjan välillä sekä tunnettujen kirjanpitobugien haku.
- Tuloslaskelma, tase, pääkirja ja päiväkirja PDF:nä ja CSV:nä,
  tilinpäätös liitetietoineen (pohja `tilinpaatos_pohja.txt`), budjetti
  ja kustannuspaikat.
- Osakkaan nostojen seuranta: verovapaan noston raja ja osakaslainasuojat.
- Arkistoi tilikauden aineiston lakisääteiseksi zip-arkistoksi.

---

## Asennus

Tarvitset [uv](https://docs.astral.sh/uv/):n. Python-versio tulee
tiedostosta `.python-version`.

```bash
uv sync
cp .env.example ~/.config/kirjanpito/.env   # täytä vain käyttämäsi palvelut
cp rebuild_config.example.json rebuild_config.json   # yhtiön tiedot ja säännöt
uv run app.py                               # tai: uv run app.py --year 2026
```

Rajapintatunnukset luetaan `.env`-tiedostosta. Ohjeet jokaiselle palvelulle
ovat [.env.example](.env.example)-tiedostossa. Pidä tunnukset ja avaimet
hakemistossa `~/.config/kirjanpito/`, ei pilvisynkronoidussa
projektikansiossa; ohjelma varoittaa, jos ne ovat synkronoidussa kansiossa.
Jokainen integraatio on valinnainen: ilman tunnuksia vastaava toiminto vain
jää pois käytöstä.

---

## Tiedostot

Kirjanpitoaineisto on vuosihakemistoissa projektin juuressa. Ne,
tietokanta `accounting.db` ja kaikki muut yhtiökohtaiset tiedostot ovat
`.gitignoressa`.

```text
tilikartta.csv              Tilikartta (yleinen pienen osakeyhtiön tilikartta)
rebuild_config.json         Yhtiön tiedot, pankkitilit ja kirjaussäännöt
invoice_profiles.yaml       Toimittajakohtaiset laskujen lukusäännöt
2026/
├── päiväkirja.csv          Käsin tehdyt kirjaukset (Kitsasin CSV-muoto)
├── tiliotteet/
│   ├── ajantasaiset/       Uusin tiliote kultakin tililtä
│   └── arkisto/            Alkuperäiset erät
├── tositteet/
│   ├── verkkolaskut/       Saapuneet verkkolaskut
│   └── myyntilaskut/       Lähetetyt laskut (PDF, Finvoice, kuvailu)
├── kuitit/
└── raportit/               Tuotetut raportit (PDF, CSV)
```

`rebuild_accounting.py` lukee nämä, rakentaa siivotun päivä- ja pääkirjan
tietokantaan ja siirtää edellisen tilikauden loppusaldot uuden tilikauden
alkusaldoiksi. TUI ajaa sen tarvittaessa itse.

### ALV-kantojen tarkistus

Tilikauden `raportit/alv_tarkistettavat.csv` luettelee epäselvät kotimaan
myyntitositteet, ALV-kirjaukset ilman myyntiriviä ja täsmäämättömät
lähde-erittelyt. Ehdotetut kannat ovat
vain yhden verokannan senttipyöristysosumia, eivät vahvistettuja kantoja.
Tarkista lista ennen ilmoittamista. Ilman vahvistettua erittelyä ohjelma
säilyttää laskelmassa vanhan luokittelun ja kirjatut summat.

Jos tarkistit summat ja kannat alkuperäiseltä laskulta, voit lisätä
paikalliseen `<tilikausi>/alv_vahvistetut_kannat.json`-tiedostoon esimerkiksi:

```json
{
  "ML1/26": {
    "date": "01.02.2026",
    "net": "0.25",
    "source": "Myyntilasku 1001",
    "vat_by_rate": {"13.5": "0.03"}
  }
}
```

Tosite, päivä ja nettopohja ovat alkuperäisen päiväkirjan tietoja. Lista ja
erittely käyttävät alkuperäisiä tositetunnuksia myös tilikauden lukituksessa.
`source` on tarkistetun
laskun tunniste; ohjelma ei hae lähdettä automaattisesti. Erittelyn senttien
ja etumerkkien on täsmättävä kirjattuun veroon. Sekakantaiselle laskulle
anna veroerä kullekin kannalle; hyvityksessä summat ovat negatiivisia.
Erittely vaikuttaa vain raportin kantajakoon, ei päiväkirjaan eikä veron
yhteissummaan. Tarkista erittely uudelleen, jos tositteen sisältö muuttuu.

Muut hyödylliset komennot:

```bash
uv run python watchdog_watch.py      # käsittelee incoming/-kansioon pudotetut tiedostot
uv run python sales_invoice.py --esimerkki > lasku.json
uv run python sales_invoice.py lasku.json
uv run python import_kitsas.py       # tuo Kitsasin tositeviennin arkistoon
```

---

## Oletukset ja rajoitukset

- **Yritysmuoto:** suomalainen osakeyhtiö. Palkanlaskenta ja osakkaan
  nostojen seuranta on tehty yhtiölle, jossa on yksi osakas ja tämä on myös
  ainoa palkansaaja. Useampaa osakasta tai työntekijää ei ole testattu.
- **Pankit:** tiliotteet luetaan Wisestä ja Holvista. Muu pankki tarvitsee
  oman tiliotejäsentimen. Pankkitilit ja niiden kirjanpitotilit
  määritellään `rebuild_config.json`:n kohdassa `bank_accounts`.
  Ensimmäinen `checking`-tili on pääkäyttötili, jota saldojen täsmäytys
  koskee. Kaikki omat pankkitilit ovat sallittuja vastatilejä, eivätkä ne
  kuulu ALV-laskelman veropohjaan.
- **Päiväkirja:** käsin tehdyt kirjaukset kirjoitetaan tiedostoon
  `<tilikausi>/päiväkirja.csv` puolipisteerotteisena (sama muoto kuin
  Kitsasin CSV-vienti). Kertaluonteiset tositteet voi antaa myös
  konfiguraatiossa:
  `"lisatositteet": {"2026": {"ML35/26": [{"Pvm": "30.01.2026", "Tili": "...", "Selite": "...", "Debet €": "300,00", "Kredit €": "0,00"}]}}`.
- **Integraatiot:** jokainen vaatii omat tunnukset palveluntarjoajalta:
  Maventan vendor-avain, Enable Bankingin sovellus, Verohallinnon
  varmenne ja ohjelmistoavain sekä Wisen API-tunnus ja maksuavain.
- **Ajastus:** `launchd/`-hakemistossa ovat macOS:n ajastusmallit Wisen
  maksuluonnoksille (`wise_schedule.py`) ja työnantajan erillisilmoitukselle
  (`payroll_schedule.py`, lähettää ilman vahvistusta, jos kuussa on maksettu
  palkkaa). Linuxissa ne ajetaan cronilla ja ilmoitukset tulevat
  `notify-send`illä.

Ohjelma ei ole tilitoimiston ohjelmisto eikä korvaa kirjanpitäjää. Tarkista
tilinpäätös ja veroilmoitukset itse.

---

## Kehitys

```bash
uv run pytest          # testit; conftest.py estää koskemasta oikeaan aineistoon
uv run ruff check .
uv run ruff format .
```

---

## Lisenssi

MIT, katso [LICENSE](LICENSE).
