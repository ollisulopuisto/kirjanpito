"""Vientien järjestys: päivä, tositesarja, tositenumero.

Päivät ovat tallessa suomalaisessa muodossa pp.kk.vvvv, ja tekstinä
lajiteltuna se järjestää kuukauden päivän mukaan: ensin kaikkien
kuukausien ensimmäiset päivät, sitten kaikki toiset. Tositteet-näkymä
näytti siksi T001:n vieressä T035:n ja T059:n, ja - mikä pahempaa - tilien
juokseva saldo laskettiin samassa järjestyksessä. Vuoden 2025 pankkitilin
164 "negatiivista saldoa" olivat kaikki tämän tuotetta; aikajärjestyksessä
saldo ei käy miinuksella kertaakaan.

Tositenumerokaan ei lajittele tekstinä: "ML12/26" tulisi ennen "ML3/26".
Siksi sarja ja numero erotetaan ja numero vertaillaan lukuna.
"""

import re
from datetime import date, datetime

# Suomen aakkosjärjestys: Å, Ä, Ö tulevat Z:n jälkeen tässä järjestyksessä.
# Merkkikoodien järjestys olisi Ä, Å, Ö - väärin päin.
_FINNISH_TAIL = {"Å": "[", "Ä": "\\", "Ö": "]"}

_VOUCHER = re.compile(r"^\s*([^\d/]*?)\s*(\d+)")


def finnish_key(text):
    """Merkkijono vertailumuotoon, jossa Å < Ä < Ö ja kaikki Z:n jälkeen.

    ASCII-merkit [, \\ ja ] ovat heti Z:n jälkeen, joten korvaamalla
    kirjaimet niillä tavallinen merkkijonovertailu noudattaa suomen
    aakkosjärjestystä ilman localea - joka ei ole joka koneella asennettu.
    """
    return "".join(_FINNISH_TAIL.get(ch, ch) for ch in (text or "").upper())


def date_key(pvm):
    """Päivä vertailtavaksi. Tuntematon muoto viimeiseksi, ei virheeksi."""
    if isinstance(pvm, date):
        return pvm
    text = (pvm or "").strip()
    # Fast path: direct slicing and int parsing for standard 10-char date representations
    # (DD.MM.YYYY, YYYY-MM-DD, DD-MM-YYYY) avoids expensive strptime regexes and exception handling.
    if len(text) == 10:
        try:
            if text[2] == "." and text[5] == ".":
                return date(int(text[6:10]), int(text[3:5]), int(text[0:2]))
            elif text[4] == "-" and text[7] == "-":
                return date(int(text[0:4]), int(text[5:7]), int(text[8:10]))
            elif text[2] == "-" and text[5] == "-":
                return date(int(text[6:10]), int(text[3:5]), int(text[0:2]))
        except ValueError:
            pass
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    return date.max


def voucher_key(tosite):
    """Tositetunnus vertailtavaksi: sarja aakkosittain, numero lukuna."""
    match = _VOUCHER.match(tosite or "")
    if not match:
        return (finnish_key(tosite), 0)
    return (finnish_key(match.group(1)), int(match.group(2)))


def entry_key(pvm, tosite, row_id=0):
    """Vientirivin paikka päiväkirjassa."""
    return (date_key(pvm), voucher_key(tosite), row_id)
