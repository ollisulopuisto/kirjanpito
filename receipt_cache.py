"""Kuittitiedostosta luetut tiedot muistiin kertaalleen.

Kuittilistan kokoaminen jäsensi jokaisen PDF:n uudelleen joka kerta: 71
kuittia maksoi 43 sekuntia, ja sama työ toistui joka käynnistyksellä ja
joka tilikauden vaihdolla. Jäsennys on Python-koodia, joten se ei vain
kestä vaan myös syö GIL:iä ja tekee käyttöliittymästä tahmean, vaikka se
ajetaankin taustasäikeessä.

Välimuistiin kuuluvat vain ne tiedot, jotka riippuvat *pelkästään
tiedoston tavuista*: laskun päiväys, toimittaja, summat, laskunumero ja
tiivisteet. Kirjanpidon osumat, kirjaukset ja ohitukset jäävät
välimuistin ulkopuolelle, koska ne muuttuvat ilman että kuittitiedosto
muuttuu - välimuistiin pantuna ne näyttäisivät kuitin kirjaamattomana
vielä kirjaamisen jälkeenkin.

Avaimena on muokkausaika ja koko, ei sisällön tiiviste. Tiivisteen
laskeminen vaatisi tiedoston lukemisen, mikä on juuri se kustannus, jota
vältetään. Muokkausaika ja koko yhdessä erehtyvät vain, jos tiedosto
korvataan tarkalleen yhtä pitkällä sisällöllä aikaleimaa muuttamatta;
kuittikansiossa tiedostot tulevat ja menevät, niitä ei muokata paikallaan.
"""

import file_cache

CACHE_FILE = "kuitit_valimuisti.json"

# Kentät, jotka luetaan laskusta ja jotka riippuvat vain tiedostosta.
INVOICE_FIELDS = (
    "invoice_date",
    "supplier_name",
    "total_amount",
    "vat_amount",
    "invoice_number",
)

# Säilytysmekaniikka on file_cachessa, koska sama kuvio tarvitaan myös
# tositteiden PDF-tekstille. Tässä moduulissa on vain se, mikä koskee
# nimenomaan kuittia: mitkä laskun kentät talletetaan ja miten ne
# palautuvat Decimaleiksi ja päiväyksiksi.
file_key = file_cache.file_key
get = file_cache.get
put = file_cache.put
prune = file_cache.prune


def cache_path():
    """Välimuistin sijainti: projektin juuri, kuten ohituslistallakin."""
    return file_cache.store_path(CACHE_FILE)


def load(path=None):
    """Välimuisti sanakirjana polku -> tiedot."""
    return file_cache.load(path or cache_path())


def save(entries, path=None):
    """Välimuisti levylle."""
    file_cache.save(entries, path or cache_path())


def invoice_to_data(invoice):
    """Laskusta talletettavat kentät. Päiväys ISO-muodossa, summat teksteinä.

    Decimal ei ole JSONia ja float pyöristäisi sentit, joten summat
    kulkevat merkkijonoina.
    """
    data = {}
    for field in INVOICE_FIELDS:
        value = getattr(invoice, field, None)
        if value is None:
            data[field] = None
        elif field == "invoice_date":
            data[field] = value.isoformat()
        elif field in ("total_amount", "vat_amount"):
            data[field] = str(value)
        else:
            data[field] = value
    return data


class CachedInvoice:
    """Välimuistista palautettu lasku niiltä osin kuin kuittilista sitä käyttää.

    Ei ole IncomingInvoice eikä esitä olevansa: vain nämä kentät on
    talletettu, ja muun lukeminen vaatisi tiedoston jäsentämisen.
    """

    __slots__ = INVOICE_FIELDS

    def __init__(self, data):
        import datetime
        from decimal import Decimal, InvalidOperation

        raw_date = data.get("invoice_date")
        try:
            self.invoice_date = (
                datetime.date.fromisoformat(raw_date) if raw_date else None
            )
        except ValueError:
            self.invoice_date = None

        for field in ("total_amount", "vat_amount"):
            raw = data.get(field)
            try:
                setattr(self, field, Decimal(raw) if raw is not None else None)
            except (InvalidOperation, TypeError):
                setattr(self, field, None)

        self.supplier_name = data.get("supplier_name")
        self.invoice_number = data.get("invoice_number")
