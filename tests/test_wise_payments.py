import json
import os
import sys
from datetime import date
from decimal import Decimal

import httpx
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models import IncomingInvoice
from wise_client import WiseError
from wise_payments import (
    PaymentNotConfirmed,
    ScaSignatureRequired,
    WisePaymentClient,
)

INVOICE = IncomingInvoice(
    supplier_name="Maventa Oy",
    supplier_y_tunnus="3478209-8",
    invoice_number="14032575",
    invoice_date=date(2026, 7, 31),
    due_date=date(2026, 8, 14),
    iban="FI8380000710184188",
    bic="DABAFIHH",
    reference_number="765090385083",
    total_amount=Decimal("3.51"),
    currency="EUR",
)


def recording_handler(calls, sca_on_fund=False):
    def handler(request):
        path = request.url.path
        body = {}
        if request.content:
            try:
                body = json.loads(request.content)
            except ValueError:
                body = {}
        calls.append({"method": request.method, "path": path, "body": body,
                      "headers": dict(request.headers)})

        if path == "/v1/accounts":
            return httpx.Response(200, json={"id": 5001})
        if path.endswith("/quotes"):
            return httpx.Response(200, json={"id": "quote-uuid-1",
                                             "targetAmount": 3.51,
                                             "sourceAmount": 3.51})
        if path == "/v1/transfers":
            return httpx.Response(200, json={"id": 7001, "status": "incoming_payment_waiting"})
        if path.endswith("/payments"):
            if sca_on_fund and "x-2fa-approval" not in request.headers:
                return httpx.Response(
                    403,
                    headers={"x-2fa-approval": "challenge-abc",
                             "x-2fa-approval-result": "REJECTED"},
                    json={"error": "sca required"},
                )
            return httpx.Response(200, json={"type": "BALANCE", "status": "COMPLETED"})
        return httpx.Response(404, json={})

    return handler


def make_client(handler, signer=None, **kwargs):
    return WisePaymentClient(
        token="tok",
        profile_id=222,
        transport=httpx.MockTransport(handler),
        signer=signer,
        **kwargs,
    )


# --------------------------------------------------------------------------
# Yksittäiset vaiheet
# --------------------------------------------------------------------------


def test_create_recipient_posts_iban_account():
    calls = []
    acc = make_client(recording_handler(calls)).create_recipient(
        "Maventa Oy", "FI8380000710184188"
    )
    assert acc == 5001
    (call,) = [c for c in calls if c["path"] == "/v1/accounts"]
    assert call["method"] == "POST"
    assert call["body"]["currency"] == "EUR"
    assert call["body"]["type"] == "iban"
    assert call["body"]["profile"] == 222
    assert call["body"]["accountHolderName"] == "Maventa Oy"
    assert call["body"]["details"]["iban"] == "FI8380000710184188"


def test_create_quote_uses_v3_profile_scoped_path():
    calls = []
    q = make_client(recording_handler(calls)).create_quote(Decimal("3.51"))
    assert q["id"] == "quote-uuid-1"
    (call,) = [c for c in calls if c["path"].endswith("/quotes")]
    assert call["path"] == "/v3/profiles/222/quotes"
    assert call["body"]["sourceCurrency"] == "EUR"
    assert call["body"]["targetCurrency"] == "EUR"
    assert call["body"]["targetAmount"] == 3.51
    # Ilman tätä Wise hinnoittelee pankkisiirtokatteena (0,95 €), saldosta 0 €.
    assert call["body"]["preferredPayIn"] == "BALANCE"


def test_create_transfer_carries_finnish_reference():
    calls = []
    tid = make_client(recording_handler(calls)).create_transfer(
        target_account=5001, quote_id="quote-uuid-1", reference="765090385083"
    )
    assert tid == 7001
    (call,) = [c for c in calls if c["path"] == "/v1/transfers"]
    assert call["body"]["targetAccount"] == 5001
    assert call["body"]["quoteUuid"] == "quote-uuid-1"
    assert call["body"]["details"]["reference"] == "765090385083"
    # idempotenssiavain on pakollinen, jottei tuplamaksua synny
    assert call["body"]["customerTransactionId"]


def test_transfer_reuses_customer_transaction_id_when_given():
    calls = []
    c = make_client(recording_handler(calls))
    c.create_transfer(5001, "q", "ref", customer_transaction_id="fixed-uuid")
    assert calls[-1]["body"]["customerTransactionId"] == "fixed-uuid"


def test_fund_transfer_posts_balance_type():
    calls = []
    make_client(recording_handler(calls)).fund_transfer(7001)
    (call,) = [c for c in calls if c["path"].endswith("/payments")]
    assert call["path"] == "/v3/profiles/222/transfers/7001/payments"
    assert call["body"] == {"type": "BALANCE"}


# --------------------------------------------------------------------------
# Turvallisuus: kuivaharjoittelu ja vahvistus
# --------------------------------------------------------------------------


def test_pay_invoice_is_dry_run_by_default():
    """Oletuksena rahaa ei saa liikkua: maksun rahoituskutsua ei tehdä."""
    calls = []
    result = make_client(recording_handler(calls)).pay_invoice(INVOICE)

    assert result["dry_run"] is True
    assert result["funded"] is False
    assert not [c for c in calls if c["path"].endswith("/payments")]


def test_dry_run_still_reports_what_it_would_do():
    result = make_client(recording_handler([])).pay_invoice(INVOICE)
    assert result["amount"] == Decimal("3.51")
    assert result["iban"] == "FI8380000710184188"
    assert result["reference"] == "765090385083"
    assert result["recipient_name"] == "Maventa Oy"


def test_live_payment_without_confirm_is_refused():
    calls = []
    with pytest.raises(PaymentNotConfirmed):
        make_client(recording_handler(calls)).pay_invoice(INVOICE, dry_run=False)
    assert not [c for c in calls if c["path"].endswith("/payments")]


def test_live_payment_with_confirm_funds_once():
    calls = []
    result = make_client(recording_handler(calls)).pay_invoice(
        INVOICE, dry_run=False, confirm=True, fund=True
    )
    assert result["funded"] is True
    assert result["transfer_id"] == 7001
    assert len([c for c in calls if c["path"].endswith("/payments")]) == 1


def test_invoice_without_iban_is_rejected_before_any_call():
    calls = []
    bad = INVOICE.model_copy(update={"iban": None})
    with pytest.raises(WiseError):
        make_client(recording_handler(calls)).pay_invoice(bad, dry_run=False, confirm=True)
    assert calls == []


def test_zero_or_negative_amount_rejected():
    calls = []
    bad = INVOICE.model_copy(update={"total_amount": Decimal("0.00")})
    with pytest.raises(WiseError):
        make_client(recording_handler(calls)).pay_invoice(bad, dry_run=False, confirm=True)
    assert calls == []


def test_non_eur_invoice_rejected_for_balance_payout():
    calls = []
    bad = INVOICE.model_copy(update={"currency": "USD"})
    with pytest.raises(WiseError):
        make_client(recording_handler(calls)).pay_invoice(bad, dry_run=False, confirm=True)
    assert calls == []


# --------------------------------------------------------------------------
# SCA (vahva tunnistautuminen)
# --------------------------------------------------------------------------


def test_sca_challenge_without_signer_raises_actionable_error():
    calls = []
    client = make_client(recording_handler(calls, sca_on_fund=True), signer=None)
    with pytest.raises(ScaSignatureRequired) as exc:
        client.fund_transfer(7001)
    assert "WISE_PRIVATE_KEY_PATH" in str(exc.value)


def test_sca_challenge_is_signed_and_retried():
    calls = []
    signed = {}

    def fake_signer(challenge):
        signed["challenge"] = challenge
        return "c2lnbmF0dXJl"

    client = make_client(recording_handler(calls, sca_on_fund=True), signer=fake_signer)
    client.fund_transfer(7001)

    assert signed["challenge"] == "challenge-abc"
    funds = [c for c in calls if c["path"].endswith("/payments")]
    assert len(funds) == 2
    assert funds[1]["headers"]["x-2fa-approval"] == "challenge-abc"
    assert funds[1]["headers"]["x-signature"] == "c2lnbmF0dXJl"


# --------------------------------------------------------------------------
# Idempotenssi ja keskeytynyt maksu
# --------------------------------------------------------------------------


def test_idempotency_key_is_derived_from_the_invoice():
    """Uusintayritys ei saa maksaa kahdesti.

    Aiemmin create_transfer arpoi uuid4:n aina kun kutsuja ei antanut avainta,
    eikä pay_invoice antanut sitä koskaan. Silloin kesken katkennut maksu sai
    uusinnalla eri avaimen ja Wise loi toisen siirron.
    """
    from wise_payments import derive_transaction_id

    first = derive_transaction_id(INVOICE)
    second = derive_transaction_id(INVOICE.model_copy())
    assert first == second

    # Eri summa on eri maksu, joten myös avaimen pitää erota.
    other = INVOICE.model_copy(update={"total_amount": Decimal("4.00")})
    assert derive_transaction_id(other) != first


def test_pay_invoice_sends_the_derived_key_not_a_random_one():
    from wise_payments import derive_transaction_id

    calls_a, calls_b = [], []
    make_client(recording_handler(calls_a)).pay_invoice(
        INVOICE, dry_run=False, confirm=True
    )
    make_client(recording_handler(calls_b)).pay_invoice(
        INVOICE, dry_run=False, confirm=True
    )

    (a,) = [c for c in calls_a if c["path"] == "/v1/transfers"]
    (b,) = [c for c in calls_b if c["path"] == "/v1/transfers"]
    assert a["body"]["customerTransactionId"] == b["body"]["customerTransactionId"]
    assert a["body"]["customerTransactionId"] == derive_transaction_id(INVOICE)


def test_dry_run_reveals_the_key_it_would_use():
    from wise_payments import derive_transaction_id

    plan = make_client(recording_handler([])).pay_invoice(INVOICE)
    assert plan["customer_transaction_id"] == derive_transaction_id(INVOICE)


def test_interrupted_payment_exposes_what_already_exists_at_wise():
    """Ilman tätä kutsuja menettäisi transfer_id:n eikä voisi perua siirtoa."""
    calls = []
    client = make_client(recording_handler(calls, sca_on_fund=True), signer=None)

    with pytest.raises(ScaSignatureRequired) as exc:
        client.pay_invoice(INVOICE, dry_run=False, confirm=True, fund=True)

    plan = getattr(exc.value, "plan", None)
    assert plan is not None, "poikkeuksesta puuttuu keskeneräinen tila"
    assert plan["transfer_id"] == 7001
    assert plan["recipient_id"] == 5001
    assert plan["funded"] is False


def test_sca_is_handled_on_every_step_not_only_funding():
    """Aiemmin vain fund_transfer allekirjoitti haasteen."""
    calls = []
    signed = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/v1/accounts" and "x-2fa-approval" not in request.headers:
            return httpx.Response(
                403, headers={"x-2fa-approval": "challenge-acct"}, json={}
            )
        return recording_handler([])(request)

    def fake_signer(challenge):
        signed.append(challenge)
        return "c2ln"

    client = make_client(handler, signer=fake_signer)
    assert client.create_recipient("Maventa Oy", "FI8380000710184188") == 5001
    assert signed == ["challenge-acct"]
