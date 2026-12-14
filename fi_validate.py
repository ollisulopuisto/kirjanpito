"""Suomalaisten tunnisteiden tarkistus ja rahamäärien jäsennys.

Tarkisteet ovat laskuja luettaessa arvokkaita siksi, että ne erottavat
oikean tunnisteen sattumalta samannäköisestä numerosarjasta: yhdellä PDF-
sivulla on kymmeniä numeroita, joista vain osa on viitteitä tai Y-tunnuksia.

Y-tunnus, IBAN ja RF-viite tarkistetaan python-stdnum:lla ja IBANin pankki
schwiftyllä - ylläpidetyt kirjastot osaavat nämä paremmin kuin käsin
kirjoitettu taulukko. Omana koodina on vain se, mitä valmiina ei ole:

  * kotimaisen viitenumeron 7-3-1-tarkiste (stdnum tuntee vain RF-muodon)
  * rahamäärän jäsennys, jossa erotinmerkit ovat monitulkintaisia
"""

import re
from decimal import Decimal, InvalidOperation

from stdnum import iban as _iban
from stdnum import iso11649 as _rf
from stdnum.fi import ytunnus as _ytunnus

__all__ = [
    "iban_bank",
    "is_valid_iban",
    "is_valid_reference",
    "is_valid_rf_viite",
    "is_valid_viite",
    "is_valid_ytunnus",
    "normalise",
    "parse_amount",
]

_WS = re.compile(r"\s+")

# Kotimaisen viitteen painot oikealta lukien.
_VIITE_WEIGHTS = (7, 3, 1)


def normalise(value):
    """Poistaa välilyönnit ja muuttaa suuraakkosiksi."""
    if not isinstance(value, str):
        return ""
    return _WS.sub("", value).upper()


def is_valid_viite(value):
    """Kotimaisen viitenumeron tarkiste (painot 7, 3, 1 oikealta).

    Tälle ei ole ylläpidettyä kirjastoa: py-viitenumero on vuodelta 2014 ja
    GPL-lisensoitu, joten algoritmi on tässä.
    """
    s = normalise(value)
    if not s.isdigit():
        return False
    # Virallinen pituus on 4-20 merkkiä tarkiste mukaan lukien. Kitsas
    # hyväksyy kolmenkin, mikä päästäisi läpi liikaa satunnaisia numeroita.
    if not (4 <= len(s) <= 20):
        return False

    check = int(s[-1])
    total = sum(
        _VIITE_WEIGHTS[i % 3] * int(ch) for i, ch in enumerate(reversed(s[:-1]))
    )
    return (10 - total % 10) % 10 == check


def is_valid_rf_viite(value):
    """RF-viite (ISO 11649)."""
    return _rf.is_valid(normalise(value))


def is_valid_reference(value):
    """Kelpaako viitteeksi kummassa tahansa muodossa."""
    s = normalise(value)
    if s.startswith("RF"):
        return is_valid_rf_viite(s)
    return is_valid_viite(s)


def is_valid_ytunnus(value):
    """Y-tunnuksen tarkiste. Hyväksyy myös ALV-muodon FI12345678."""
    s = normalise(value)
    s = s.removeprefix("FI")
    return _ytunnus.is_valid(s)


def is_valid_iban(value):
    """IBANin rakenne ja MOD-97-tarkiste."""
    return _iban.is_valid(normalise(value))


def iban_bank(value):
    """(pankin nimi, BIC) IBANista, tai (None, None).

    Käsin ylläpidetty etuliitetaulukko vanhenisi hiljaa; schwifty pitää
    pankkirekisteriä yllä.
    """
    s = normalise(value)
    if not is_valid_iban(s):
        return (None, None)
    from schwifty import IBAN
    from schwifty.exceptions import SchwiftyException

    try:

        parsed = IBAN(s)
        return (parsed.bank_name, parsed.bic and str(parsed.bic))
    except SchwiftyException:
        return (None, None)


def parse_amount(value):
    """Rahamäärä Decimaliksi. Palauttaa None jos merkkijonossa ei ole numeroa.

    Hyväksyy muodot 1 234,56 / 1.234,56 / 1,234.52 / -12,34 / 1,5- / 10.
    Oikeanpuoleisin pilkku tai piste on desimaalierotin vain jos se on
    yhden tai kahden merkin päässä lopusta; muut ovat tuhaterottimia.
    Miinus kelpaa alussa tai lopussa (pohjoismainen 1,5- -tapa).

    Sääntö on Kitsaksen TuontiApu::sentteina:sta. Sen oma Euro::fromString
    lukee vain osan tapauksista ja tulkitsee "1.234,56" arvoksi 1,23.
    """
    if isinstance(value, Decimal):
        return value
    if not isinstance(value, str):
        return None

    negative = "-" in value
    cleaned = re.sub(r"[^0-9,.]", "", value)
    if not any(ch.isdigit() for ch in cleaned):
        return None

    decimals = ""
    sep = max(cleaned.rfind(","), cleaned.rfind("."))
    if sep > -1 and len(cleaned) - sep in (2, 3):
        decimals = cleaned[sep + 1 :]
        cleaned = cleaned[:sep]
        if len(decimals) == 1:
            decimals += "0"

    whole = cleaned.replace(",", "").replace(".", "") or "0"
    try:
        amount = Decimal(f"{whole}.{decimals or '00'}")
    except InvalidOperation:
        return None
    return -amount if negative else amount
