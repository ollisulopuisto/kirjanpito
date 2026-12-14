"""Tilikaudet.

Muu koodi on olettanut, että tilikausi on kalenterivuosi ja että sen nimi
on sen vuosiluku. Kumpikaan ei pidä yleisesti paikkaansa, eikä itse asiassa
tässäkään kirjanpidossa: Esimerkki Oy:n ensimmäinen tilikausi alkoi 12.2.2025,
ja se oli financial_statement.py:ssä yhtenä kovakoodattuna if-haarana.

Kirjanpitolain 1:4 §:n mukaan tilikausi on kaksitoista kuukautta. Toimintaa
aloitettaessa tai lopetettaessa tai tilinpäätöksen ajankohtaa muutettaessa
se saa olla lyhyempi tai pidempi, kuitenkin enintään kahdeksantoista
kuukautta. Suomessa ensimmäinen tilikausi on usein juuri pidempi kuin vuosi,
joten oletus "tilikausi = kalenterivuosi" hajoaa heti ensimmäisellä
yrityksellä, joka on perustettu loppuvuodesta.

Tämä ei ole pelkkä esitysasia. Tositteiden säilytysaika lasketaan sen
kalenterivuoden lopusta, jonka aikana tilikausi PÄÄTTYI (KPL 2:10 §). Jos
tilikausi 2024 päättyy 31.3.2025, säilytysaika lasketaan vuodesta 2025 eikä
2024:stä - vuoden virhe suuntaan, jossa aineisto hävitetään liian aikaisin.

Tilikaudet luetaan rebuild_config.json:in avaimesta "tilikaudet":

    "tilikaudet": [
      {"nimi": "2025", "alkaa": "2025-02-12", "paattyy": "2025-12-31"},
      {"nimi": "2026", "alkaa": "2026-01-01", "paattyy": "2026-12-31"}
    ]

Nimi on myös tilikauden hakemiston nimi. Jos tilikautta ei ole määritelty,
oletetaan kalenterivuosi - näin olemassa oleva aineisto ja kaikki nykyinen
käytös säilyvät ennallaan, ja määrittely tarvitaan vasta kun se poikkeaa.
"""

import datetime
import json
import os
from itertools import pairwise

CONFIG_KEY = "tilikaudet"

# KPL 1:4 §
MAX_FISCAL_MONTHS = 18

# KPL 2:10 §: kirjanpitokirjat kymmenen vuotta, tositteet kuusi vuotta sen
# kalenterivuoden lopusta, jonka aikana tilikausi päättyi.
BOOK_RETENTION_YEARS_DEFAULT = 10
VOUCHER_RETENTION_YEARS_DEFAULT = 6


class FiscalPeriod:
    """Yksi tilikausi: nimi ja rajapäivät (molemmat mukaan luettuina)."""

    __slots__ = ("end", "label", "start")

    def __init__(self, label, start, end):
        self.label = str(label)
        self.start = start
        self.end = end

    def __repr__(self):
        return f"FiscalPeriod({self.label!r}, {self.start}, {self.end})"

    def __eq__(self, other):
        return (
            isinstance(other, FiscalPeriod)
            and (self.label, self.start, self.end) == (other.label, other.start, other.end)
        )

    def __hash__(self):
        # __eq__ ilman __hash__ tekee oliosta hajautuskelvottoman, jolloin
        # tilikausi ei kelpaa joukkoon eikä sanakirjan avaimeksi. Se olisi
        # yllätys vasta käyttöpaikassa, ei täällä.
        return hash((self.label, self.start, self.end))

    def contains(self, day):
        return self.start <= day <= self.end

    @property
    def months(self):
        """Pituus kuukausina, sama laskutapa kuin lain 18 kuukauden rajassa."""
        whole = (self.end.year - self.start.year) * 12 + (self.end.month - self.start.month)
        return whole + (1 if self.end.day >= self.start.day else 0)

    @property
    def retention_start_year(self):
        """Kalenterivuosi, josta säilytysaika alkaa: päättymisvuosi."""
        return self.end.year

    def as_dict(self):
        return {
            "nimi": self.label,
            "alkaa": self.start.isoformat(),
            "paattyy": self.end.isoformat(),
        }


def calendar_period(year):
    """Kalenterivuoden mittainen tilikausi - oletus, kun muuta ei tiedetä.

    Nimen on oltava vuosiluku, koska muuta ei voi olettaa kalenterivuodeksi.
    Pitkälle ensimmäiselle tilikaudelle annetaan luontevasti nimi kuten
    "2023-2024", ja jos sitä ei ole määritelty konfiguraatiossa, virhe
    kannattaa kertoa nimeltä eikä int():n omilla sanoilla.
    """
    try:
        year = int(str(year).strip())
    except (TypeError, ValueError):
        raise ValueError(
            f"Tilikautta {year!r} ei ole määritelty eikä sen nimi ole vuosiluku, "
            f"joten sitä ei voi olettaa kalenterivuodeksi. Lisää se "
            f"rebuild_config.json:in {CONFIG_KEY}-listaan."
        ) from None
    return FiscalPeriod(str(year), datetime.date(year, 1, 1), datetime.date(year, 12, 31))


def _parse_date(value):
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    return datetime.date.fromisoformat(str(value).strip())


def periods_from_config(config):
    """Lukee tilikaudet konfiguraatiosanakirjasta. Puuttuva avain ei ole virhe."""
    entries = (config or {}).get(CONFIG_KEY) or []
    periods = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        try:
            start = _parse_date(entry["alkaa"])
            end = _parse_date(entry["paattyy"])
        except (KeyError, ValueError) as e:
            raise ValueError(f"Virheellinen tilikausi {entry!r}: {e}") from e
        label = entry.get("nimi") or str(end.year)
        periods.append(FiscalPeriod(label, start, end))
    periods.sort(key=lambda p: p.start)
    return periods


_CACHE = {}


def load_periods(config_path=None):
    """Tilikaudet rebuild_config.json:ista. Puuttuva tiedosto ei ole virhe.

    Tulos muistetaan tiedoston muokkausajan mukaan: tätä kutsutaan kerran
    jokaista tositetta kohti, eikä konfiguraatiota kannata jäsentää joka
    kerta uudelleen. Muuttunut tiedosto luetaan silti heti uudelleen.
    """
    if config_path is None:
        from paths import rebuild_config_path

        config_path = rebuild_config_path()
    if not os.path.exists(config_path):
        return []

    try:
        stamp = os.stat(config_path).st_mtime_ns
    except OSError:
        stamp = None

    cached = _CACHE.get(config_path)
    if cached and cached[0] == stamp:
        return cached[1]

    try:
        with open(config_path, encoding="utf-8") as f:
            config = json.load(f)
    except (OSError, ValueError):
        return []

    periods = periods_from_config(config)
    _CACHE[config_path] = (stamp, periods)
    return periods


def validate(periods):
    """Tarkistaa tilikaudet lain ehtoja vasten. Palauttaa listan ongelmia.

    Aukkoja ei raportoida virheenä vaan huomiona: ne ovat laillisesti
    mahdottomia mutta käytännössä usein merkki siitä, että jokin tilikausi
    on vain jäänyt kirjaamatta konfiguraatioon.
    """
    problems = []
    for period in periods:
        if period.end < period.start:
            problems.append(
                f"tilikausi {period.label}: päättyy ({period.end}) ennen alkuaan ({period.start})"
            )
            continue
        if period.months > MAX_FISCAL_MONTHS:
            problems.append(
                f"tilikausi {period.label}: {period.months} kuukautta, "
                f"laki sallii enintään {MAX_FISCAL_MONTHS} (KPL 1:4 §)"
            )

    by_start = sorted(periods, key=lambda p: p.start)
    for earlier, later in pairwise(by_start):
        if later.start <= earlier.end:
            problems.append(
                f"tilikaudet {earlier.label} ja {later.label} menevät päällekkäin "
                f"({later.start} <= {earlier.end})"
            )
        elif later.start > earlier.end + datetime.timedelta(days=1):
            problems.append(
                f"tilikausien {earlier.label} ja {later.label} väliin jää aukko "
                f"{earlier.end + datetime.timedelta(days=1)} - "
                f"{later.start - datetime.timedelta(days=1)}"
            )

    labels = [p.label for p in periods]
    for label in sorted(set(labels)):
        if labels.count(label) > 1:
            problems.append(f"tilikauden nimi {label} esiintyy {labels.count(label)} kertaa")

    return problems


def find_period(day, periods=None):
    """Määritelty tilikausi, jolle päivä kuuluu, tai None.

    Erillään period_for_datesta, koska "ei kuulu mihinkään tunnettuun
    tilikauteen" on oikeasti eri asia kuin "kuuluu kalenterivuoteen": se on
    tavallisesti merkki väärästä päiväyksestä tai puuttuvasta tilikaudesta,
    eikä sitä pidä hukata anteliaaseen oletukseen.
    """
    if isinstance(day, datetime.datetime):
        day = day.date()
    for period in periods if periods is not None else load_periods():
        if period.contains(day):
            return period
    return None


def period_for_date(day, periods=None):
    """Tilikausi, jolle päivä kuuluu.

    Jos määriteltyä tilikautta ei löydy, oletetaan kalenterivuosi. Näin
    määrittelemätön menneisyys käyttäytyy kuten ennenkin.
    """
    if isinstance(day, datetime.datetime):
        day = day.date()
    return find_period(day, periods) or calendar_period(day.year)


def period_for_label(label, periods=None):
    """Tilikausi nimeltä, tai kalenterivuosi jos nimeä ei ole määritelty."""
    label = str(label)
    for period in periods if periods is not None else load_periods():
        if period.label == label:
            return period
    return calendar_period(label)


def label_for_date(day, periods=None):
    """Tilikauden nimi - myös hakemiston nimi - jolle päivä kuuluu."""
    return period_for_date(day, periods).label


def previous_period(label, periods=None):
    """Edellinen tilikausi, tai None jos tämä on ensimmäinen.

    Järjestys tulee rajapäivistä, ei nimestä. Nimestä vähentäminen
    (int(year) - 1) toimii vain peräkkäisillä vuosiluvuilla eikä lainkaan
    nimillä kuten "2023-2024", joka on luonteva nimi pitkälle ensimmäiselle
    tilikaudelle.
    """
    periods = periods if periods is not None else load_periods()
    if not periods:
        return None
    ordered = sorted(periods, key=lambda p: p.start)
    for earlier, later in pairwise(ordered):
        if later.label == str(label):
            return earlier
    return None


def is_first_period(label, periods=None):
    """Onko tämä ensimmäinen määritelty tilikausi.

    Ensimmäisellä tilikaudella ei ole avaavia saldoja. Aiemmin tämä oli
    rebuild_accounting.py:ssä ehtona year != "2025", eli tämän yrityksen
    perustamisvuosi oli kirjoitettu koodiin: kuka tahansa muu olisi saanut
    koneen etsimään edellistä tilikautta, jota ei ole olemassa.
    """
    periods = periods if periods is not None else load_periods()
    if not periods:
        return False
    ordered = sorted(periods, key=lambda p: p.start)
    return ordered[0].label == str(label)


def is_defined(label, periods=None):
    """Onko tilikausi määritelty konfiguraatiossa."""
    periods = periods if periods is not None else load_periods()
    return any(p.label == str(label) for p in periods)


def retention_deadline(label_or_period, years, periods=None):
    """Viimeinen säilytyspäivä: päättymisvuoden lopusta + vuodet (KPL 2:10 §).

    Laskenta perustuu tilikauden PÄÄTTYMISVUOTEEN, ei sen nimeen. Nimestä
    laskeminen antaa väärän tuloksen aina kun tilikausi päättyy eri vuonna
    kuin miksi se on nimetty, ja virhe on siihen suuntaan, että aineisto
    hävitettäisiin liian aikaisin.
    """
    period = (
        label_or_period
        if isinstance(label_or_period, FiscalPeriod)
        else period_for_label(label_or_period, periods)
    )
    return datetime.date(period.retention_start_year + int(years), 12, 31)


def format_period(label_or_period, periods=None):
    """Tilikausi suomalaisessa muodossa, esim. "12.02.2025 - 31.12.2025"."""
    period = (
        label_or_period
        if isinstance(label_or_period, FiscalPeriod)
        else period_for_label(label_or_period, periods)
    )
    return f"{period.start.strftime('%d.%m.%Y')} - {period.end.strftime('%d.%m.%Y')}"
