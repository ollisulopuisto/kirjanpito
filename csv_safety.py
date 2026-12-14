"""CSV-solujen suojaus taulukkolaskennan kaavatulkinnalta.

Kirjanpidon selitteet tulevat ulkopuolelta: verkkolaskun lähettäjä valitsee
oman nimensä, ja se päätyy sellaisenaan päiväkirjaan, pääkirjaan ja
raportteihin. Excel ja LibreOffice lukevat merkeillä =, +, - ja @ alkavan
solun kaavaksi, ja putki (|) on DDE-komentojen erotinmerkki. Nimi "=cmd|' /c calc'!A1" on siis suoritettava komento
siinä koneessa, jossa tiedosto avataan, ja nämä tiedostot lähetetään
tilintarkastajalle.

Suojaus on heittomerkki solun eteen. Taulukkolaskenta näyttää tekstin
oikein eikä tulkitse sitä kaavaksi.

Rahamääriä ei saa suojata, vaikka ne alkavat miinuksella: "-12,50" on luku
ja se on saatava pysyä lukuna. Siksi numeroksi tulkittava arvo päästetään
läpi koskematta.
"""

import re
import unicodedata

# Merkit, jotka aloittavat kaavan tai solun jäsennyksen taulukkolaskennassa.
# OWASP:n kaavainjektiosuositusten mukaan: =, +, -, @, sarkain ja
# rivinvaihtomerkit. Putki (|) on mukana, koska se on DDE-komennon
# erotinmerkki (esim. =cmd|'/c calc'!A1) eikä |-alkuista solua saa jättää
# suojaamatta.
RISKY_FIRST_CHARS = ("=", "+", "-", "@", "|", "\t", "\r", "\n")

# Luku suomalaisittain: etumerkki, numerot, väli- ja desimaalierottimet.
# Sitova välilyönti (\xa0) on mukana, koska tuhaterotin on usein sellainen.
_NUMBER = re.compile(r"^[-+]?[0-9][0-9\s .,]*$")


def _is_risky(text):
    """Tosi, jos taulukkolaskenta tulkitsisi tekstin kaavaksi (luvut eivät ole)."""
    if not text or _NUMBER.match(text.strip()):
        return False
    # Tietoturva: Taulukkolaskentaohjelmat (Excel, Calc) sivuuttavat solun
    # alussa olevat välilyönnit, Unicode-tyhjätilamerkit sekä näkymättömät
    # muotoilumerkit (kuten BOM \ufeff, nollaleveät välit \u200b-\u200d, \u2060)
    # ennen kaavan tulkintaa.
    if text[0] in RISKY_FIRST_CHARS:
        return True
    for ch in text:
        if ch.isspace() or unicodedata.category(ch) in ("Cf", "Cc"):
            continue
        return ch in RISKY_FIRST_CHARS
    return False


def escape_cell(value):
    """Palauttaa solun turvallisena. Muut kuin merkkijonot menevät läpi.

    Koodaus on yksikäsitteinen ja palautuva: solun eteen lisätään yksi
    heittomerkki, kun heittomerkit pois jätettynä arvo alkaisi kaavamerkillä.
    Aito '|ref (heittomerkki + putki) saa siis muodon ''|ref eikä sekoitu
    suojattuun |ref-arvoon ('|ref).
    """
    if not isinstance(value, str) or not value:
        return value
    if _is_risky(value.lstrip("'")):
        return "'" + value
    return value


# Merkki siitä, että tiedoston solut on suojattu escape_cell-funktiolla. Pankin
# omassa tiliotteessa tätä saraketta ei ole, joten sen heittomerkit ovat aitoja
# eikä niitä puretä. Sarake on viennin viimeinen, joten muiden sarakkeiden
# paikat eivät muutu.
MARKER_COLUMN = "Kirjanpito Escaped"
MARKER_VALUE = "v1"


def is_marked(columns):
    """Tosi, jos sarakeluettelo kuuluu omaan, suojattuun vientiimme."""
    return MARKER_COLUMN in (columns or [])


def row_marked(row):
    """Tosi, jos rivin oma merkkisolu on MARKER_VALUE (rivikohtainen merkki).

    Päiväkirjaan lisätään rivejä käsin kirjoitettujen rivien joukkoon, joten
    siinä merkki on rivillä eikä koko tiedostolla.
    """
    return isinstance(row, dict) and row.get(MARKER_COLUMN) == MARKER_VALUE


def unescape_if_marked(value, marked):
    """Purkaa suojauksen vain merkityn viennin soluista."""
    return unescape_cell(value) if marked else value


def escape_row(row):
    """Suojaa rivin jokaisen solun."""
    return [escape_cell(cell) for cell in row]


def unescape_cell(value):
    """Purkaa escape_cell-funktion lisäämän yhden heittomerkin.

    Heittomerkki puretaan vain, jos sen (ja mahdollisten muiden alkuheittomerkkien)
    jälkeen arvo alkaisi kaavamerkillä, eli juuri silloin kun escape_cell sen
    lisäsi. Aidot heittomerkillä alkavat tiedot ('O'Connor, 'Vendor) säilyvät.

    Kutsu tätä vain tiedostolle, jonka sarakkeissa on MARKER_COLUMN (ks.
    is_marked). Ilman merkkiä tiedosto on pankin lataama tai vanha vienti, ja
    sen heittomerkit ovat aitoja.
    """
    if not isinstance(value, str) or not value.startswith("'"):
        return value
    if _is_risky(value.lstrip("'")):
        return value[1:]
    return value


def unescape_row(row):
    """Purkaa rivin jokaisen solun suojauksen."""
    return [unescape_cell(cell) for cell in row]


__all__ = [
    "MARKER_COLUMN",
    "MARKER_VALUE",
    "RISKY_FIRST_CHARS",
    "escape_cell",
    "escape_row",
    "is_marked",
    "row_marked",
    "unescape_cell",
    "unescape_if_marked",
    "unescape_row",
]
