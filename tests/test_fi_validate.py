"""Tunnisteiden tarkisteet ja rahamäärien jäsennys.

Tarkisteiden arvo on nimenomaan hylkäämisessä: laskulla on kymmeniä
numerosarjoja, ja ilman tarkistetta mikä tahansa niistä kelpaisi viitteeksi.
"""

import os
import sys
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fi_validate import (
    iban_bank,
    is_valid_iban,
    is_valid_reference,
    is_valid_rf_viite,
    is_valid_viite,
    is_valid_ytunnus,
    parse_amount,
)

# --------------------------------------------------------------------------
# Kotimainen viitenumero
# --------------------------------------------------------------------------


def test_domestic_reference_checksum():
    # Oikea viite tositteelta 14032575.
    assert is_valid_viite("765090385083")
    assert is_valid_viite("1234561")
    # Välilyönnit kuuluvat painettuun asuun.
    assert is_valid_viite("7650 90385 083")


def test_domestic_reference_rejects_near_misses():
    assert not is_valid_viite("765090385084")  # tarkiste väärin
    assert not is_valid_viite("12345")
    assert not is_valid_viite("")
    assert not is_valid_viite("RF18539007547034")
    assert not is_valid_viite("abc")


def test_domestic_reference_length_limits():
    """Alle nelinumeroinen ei ole viite.

    Kitsas hyväksyy kolmenkin, jolloin lähes mikä tahansa kolmen numeron
    sarja laskulla kelpaisi viitteeksi.
    """
    assert not is_valid_viite("123")
    assert not is_valid_viite("1" * 21)


# --------------------------------------------------------------------------
# RF-viite
# --------------------------------------------------------------------------


def test_rf_reference():
    assert is_valid_rf_viite("RF18539007547034")
    assert is_valid_rf_viite("RF18 5390 0754 7034")
    assert not is_valid_rf_viite("RF19539007547034")
    assert not is_valid_rf_viite("RF")


def test_reference_dispatches_on_prefix():
    assert is_valid_reference("RF18539007547034")
    assert is_valid_reference("765090385083")
    assert not is_valid_reference("765090385084")


# --------------------------------------------------------------------------
# Y-tunnus
# --------------------------------------------------------------------------


def test_ytunnus_checksum():
    assert is_valid_ytunnus("3478209-8")   # Maventa Oy
    assert is_valid_ytunnus("2791799-4")
    assert is_valid_ytunnus("0112038-9")


def test_ytunnus_rejects_wrong_check_digit():
    assert not is_valid_ytunnus("3478209-7")
    assert not is_valid_ytunnus("1234567-9")
    assert not is_valid_ytunnus("")
    assert not is_valid_ytunnus("abcdefg-1")


def test_ytunnus_checks_the_checksum_not_the_punctuation():
    """Väliviivan paikkaa ei valvota, koska stdnum poistaa välimerkit.

    Se riittää tähän käyttöön: tarkiste on se, joka erottaa Y-tunnuksen
    muista laskun numerosarjoista.
    """
    assert is_valid_ytunnus("347820-98")


def test_ytunnus_accepts_the_forms_that_appear_on_invoices():
    """Sama tunnus kirjoitetaan laskuilla kolmella tavalla."""
    assert is_valid_ytunnus("3478209-8")   # painettu asu
    assert is_valid_ytunnus("34782098")    # ilman viivaa
    assert is_valid_ytunnus("FI34782098")  # ALV-tunnuksena


# --------------------------------------------------------------------------
# IBAN
# --------------------------------------------------------------------------


def test_iban_validation():
    assert is_valid_iban("FI8380000710184188")
    assert is_valid_iban("FI83 8000 0710 1841 88")
    assert not is_valid_iban("FI8380000710184189")
    assert not is_valid_iban("FI83800007101841")  # liian lyhyt


def test_iban_bank_lookup():
    name, bic = iban_bank("FI2112345600000785")
    assert bic is not None
    assert name


def test_iban_bank_is_quiet_on_rubbish():
    assert iban_bank("not an iban") == (None, None)


# --------------------------------------------------------------------------
# Rahamäärät
# --------------------------------------------------------------------------


def test_amount_separator_conventions():
    assert parse_amount("1 234,56") == Decimal("1234.56")
    assert parse_amount("1.234,56") == Decimal("1234.56")
    assert parse_amount("1,234.52") == Decimal("1234.52")
    assert parse_amount("10") == Decimal("10.00")
    assert parse_amount("12,5") == Decimal("12.50")


def test_amount_handles_currency_and_spacing():
    assert parse_amount("3,51 €") == Decimal("3.51")
    assert parse_amount("€ 1 000,00") == Decimal("1000.00")
    assert parse_amount("\xa01\xa0234,56\xa0") == Decimal("1234.56")


def test_amount_minus_may_trail():
    """Pohjoismaisissa tulosteissa miinus on rivin lopussa."""
    assert parse_amount("-12,34") == Decimal("-12.34")
    assert parse_amount("1,5-") == Decimal("-1.50")


def test_amount_returns_none_without_digits():
    assert parse_amount("") is None
    assert parse_amount("Yhteensä") is None
    assert parse_amount(None) is None
    assert parse_amount("€") is None


def test_thousands_dot_is_not_a_decimal_point():
    """Kitsaksen Euro::fromString lukee tämän arvoksi 1,23."""
    assert parse_amount("1.234,56") == Decimal("1234.56")
    assert parse_amount("1.234.567,89") == Decimal("1234567.89")
