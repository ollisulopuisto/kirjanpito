"""Maksun viimeinen vaihe: hyväksyntä Wisen sovelluksessa.

Wisen oma ohje (payouts for SMBs) sanoo, että henkilökohtaisella
API-tunnuksella voi luoda saajan, hinta-arvion ja siirron, mutta

    "funding individual transfers and batch groups via API is not
     supported for most countries at this time"

poikkeuksina Yhdysvallat, Kanada, Australia, Uusi-Seelanti, Singapore ja
Malesia. Suomi ei ole listalla.

Luotu mutta maksamaton siirto ei siis ole virhe vaan se, miten maksu
etenee: se näkyy Wisen sovelluksessa maksettavana. Maksamaton siirto
peruuntuu itsestään noin neljässätoista päivässä, joten unohtunut luonnos
vanhenee eikä jää roikkumaan.
"""

import datetime
import os
import sys
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from models import IncomingInvoice
from wise_client import WiseError
from wise_payments import (
    FundingNotAvailable,
    WisePaymentClient,
    _looks_like_funding_refusal,
)


def an_invoice():
    return IncomingInvoice(
        supplier_name="Toimittaja Oy",
        invoice_number="123",
        invoice_date=datetime.date(2026, 7, 1),
        iban="FI2112345600000785",
        reference_number="1232",
        total_amount=Decimal("62.00"),
        currency="EUR",
    )


def an_error(status, body):
    e = WiseError(f"Wise palautti {status}: {body}")
    e.status_code = status
    e.body = body
    return e


class StubClient(WisePaymentClient):
    """Korvaa verkkokutsut; vain vaiheiden järjestys ja lopputulos kiinnostavat."""

    def __init__(self, funding_error=None):
        self.calls = []
        self.funding_error = funding_error
        self.profile_id = "1"
        self.signer = None

    def create_recipient(self, account_holder_name, iban, currency="EUR"):
        self.calls.append("recipient")
        return 111

    def create_quote(self, target_amount, source_currency="EUR", target_currency="EUR"):
        self.calls.append("quote")
        return {"id": 222}

    def create_transfer(self, *a, **kw):
        self.calls.append("transfer")
        return 333

    def fund_transfer(self, transfer_id):
        self.calls.append("fund")
        if self.funding_error:
            raise self.funding_error
        return {"status": "COMPLETED"}


# --- kieltäytymisen tunnistaminen -------------------------------------


def test_a_regional_refusal_is_recognised():
    assert _looks_like_funding_refusal(
        an_error(403, "Funding via API is not supported for this country")
    )
    assert _looks_like_funding_refusal(an_error(403, "PSD2 restrictions apply"))


def test_an_unrelated_failure_is_not_explained_away():
    """Epävarmassa tapauksessa virhe nousee sellaisenaan.

    Väärin selitetty virhe olisi pahempi kuin selittämätön: se ohjaisi
    hyväksymään käsin maksun, joka epäonnistui jostain muusta syystä.
    """
    assert not _looks_like_funding_refusal(an_error(500, "Internal server error"))
    assert not _looks_like_funding_refusal(an_error(400, "insufficient balance"))
    assert not _looks_like_funding_refusal(WiseError("verkkovirhe"))


# --- maksun eteneminen ------------------------------------------------


def test_a_refused_funding_leaves_the_transfer_awaiting_approval():
    client = StubClient(
        funding_error=FundingNotAvailable("ei tuettu tällä tilillä")
    )
    plan = client.pay_invoice(an_invoice(), dry_run=False, confirm=True, fund="auto")

    assert client.calls == ["recipient", "quote", "transfer", "fund"]
    assert plan["transfer_id"] == 333
    assert plan["awaiting_approval"] is True
    assert plan["funded"] is False


def test_the_default_drafts_without_attempting_to_pay():
    """Oletus ei yritä maksaa, koska yritys hylättäisiin varmasti.

    Wise ei salli maksamista rajapinnan kautta tällä tilillä. Turha yritys
    jättäisi lokiin hylätyn allekirjoituksen, joka näyttää vialta vaikka
    kyse on rajauksesta - ja siirto syntyy joka tapauksessa.
    """
    client = StubClient()
    plan = client.pay_invoice(an_invoice(), dry_run=False, confirm=True)

    assert "fund" not in client.calls
    assert plan["awaiting_approval"] is True
    assert plan["funded"] is False
    assert plan["transfer_id"] == 333


def test_funding_can_be_skipped_explicitly():
    """fund=False luo siirron hyväksyttäväksi eikä yritä maksaa."""
    client = StubClient()
    plan = client.pay_invoice(an_invoice(), dry_run=False, confirm=True, fund=False)

    assert "fund" not in client.calls
    assert plan["awaiting_approval"] is True
    assert plan["funded"] is False
    assert plan["transfer_id"] == 333


def test_successful_funding_is_still_reported_as_funded():
    """Maissa joissa maksaminen rajapinnasta onnistuu, mikään ei muutu."""
    client = StubClient()
    plan = client.pay_invoice(an_invoice(), dry_run=False, confirm=True, fund="auto")

    assert plan["funded"] is True
    assert plan["awaiting_approval"] is False


def test_fund_true_raises_instead_of_degrading():
    """Kutsuja voi vaatia, että maksun on mentävä läpi."""
    client = StubClient(funding_error=FundingNotAvailable("ei tuettu"))
    with pytest.raises(FundingNotAvailable):
        client.pay_invoice(an_invoice(), dry_run=False, confirm=True, fund=True)


def test_an_unrelated_error_still_carries_the_transfer_id():
    """Ilman tätä kutsuja menettäisi roikkumaan jääneen siirron."""
    client = StubClient(funding_error=an_error(500, "Internal server error"))
    with pytest.raises(WiseError) as excinfo:
        client.pay_invoice(an_invoice(), dry_run=False, confirm=True, fund="auto")
    assert excinfo.value.plan["transfer_id"] == 333
    assert excinfo.value.plan["awaiting_approval"] is False


def test_dry_run_still_touches_nothing():
    client = StubClient()
    plan = client.pay_invoice(an_invoice())
    assert client.calls == []
    assert plan["dry_run"] is True
    assert plan["awaiting_approval"] is False
