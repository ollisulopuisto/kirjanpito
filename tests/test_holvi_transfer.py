"""Holvi -> Wise -siirron turvallinen summa.

Holvi Flexissä jokainen lähtevä SEPA-siirto maksaa. Maksu veloitetaan
siirron päälle, joten siirtämällä koko saldon tilille jää miinusta.
"""

import os
import sys
from decimal import Decimal

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import holvi_transfer as ht

D = Decimal


def test_max_transfer_leaves_room_for_fee():
    assert ht.max_transfer(D("100.00"), fee=D("0.25")) == D("99.75")


def test_max_transfer_respects_reserve():
    assert ht.max_transfer(D("100.00"), fee=D("0.25"), reserve=D("5")) == D("94.75")


def test_max_transfer_never_negative():
    assert ht.max_transfer(D("0.10"), fee=D("0.25")) == D("0")
    assert ht.max_transfer(D("0"), fee=D("0.25")) == D("0")


def test_max_transfer_rounds_down_to_cents():
    # Pyöristys ylös ylittäisi saldon.
    assert ht.max_transfer(D("10.009"), fee=D("0.005")) == D("10.00")


def test_check_amount_accepts_exact_maximum():
    ht.check_amount(D("99.75"), D("100.00"), fee=D("0.25"))


def test_check_amount_rejects_one_cent_over():
    with pytest.raises(ValueError, match="ylittää"):
        ht.check_amount(D("99.76"), D("100.00"), fee=D("0.25"))


def test_check_amount_rejects_non_positive():
    with pytest.raises(ValueError):
        ht.check_amount(D("0"), D("100.00"), fee=D("0.25"))


@pytest.mark.parametrize("text,expected", [
    ("1234.56", D("1234.56")),
    ("1234,56", D("1234.56")),
    ("1 234,56", D("1234.56")),
    ("1 234,56 €", D("1234.56")),
    ("0", D("0")),
])
def test_parse_amount(text, expected):
    assert ht.parse_amount(text) == expected


@pytest.mark.parametrize("text", ["", "abc", "-5", "nan", "inf", "1,2,3"])
def test_parse_amount_rejects_garbage(text):
    with pytest.raises(ValueError):
        ht.parse_amount(text)


def test_wise_destination_reads_nested_iban_of_eur_current_account():
    # Muoto on oikean istunnon: IBAN kohdassa account_id, GBP-tilillä myös IBAN,
    # jarilla (SVGS) IBAN on mutta se ei ota maksuja vastaan.
    session = {"accounts": [
        {"account_id": {"iban": "GB83TRWI23080156334139"},
         "currency": "GBP", "cash_account_type": "CACC"},
        {"account_id": {"iban": "BE00JAR"}, "currency": "EUR",
         "cash_account_type": "SVGS"},
        {"account_id": {"iban": "BE79905000012333"}, "currency": "EUR",
         "cash_account_type": "CACC"},
    ]}
    assert ht.wise_destination(session)["iban"] == "BE79905000012333"


def test_wise_destination_none_without_iban():
    assert ht.wise_destination({"accounts": [{"uid": "jar"}]}) is None
    assert ht.wise_destination(None) is None


def test_wise_destination_override_wins():
    session = {"accounts": [{"uid": "eur", "iban": "BE79905000012333"}]}
    assert ht.wise_destination(session, iban="FI00X")["iban"] == "FI00X"
