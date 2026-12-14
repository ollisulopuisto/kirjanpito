import datetime as dt
from decimal import Decimal
from types import SimpleNamespace

import wise_drafts as wd
from wise_payments import derive_transaction_id

INVOICE = {"invoice_number": "A-17", "iban": "FI21 1234 5600 0007 85", "amount": Decimal("84.10"),
           "currency": "EUR", "status": "AVOIN"}


def ctid(item):
    return derive_transaction_id(SimpleNamespace(
        invoice_number=item["invoice_number"], iban=item["iban"],
        total_amount=item["amount"], currency=item["currency"]))


class FakeClient:
    def __init__(self, transfers):
        self.transfers = transfers
        self.calls = []

    def _require_profile(self):
        return 222

    def _get(self, path, params=None):
        self.calls.append((path, params))
        if path == "/v1/transfers":
            return self.transfers
        return {"accountHolderName": "Toimittaja Oy"}


def test_fetch_keeps_waiting_transfers_and_names_recipients():
    client = FakeClient([
        {"id": 1, "status": "incoming_payment_waiting", "created": "2026-12-07 10:00:00", "targetAccount": 9,
         "targetValue": 84.1, "targetCurrency": "EUR", "details": {"reference": "1009"},
         "customerTransactionId": "abc"},
        {"id": 2, "status": "cancelled", "targetAccount": 9},
    ])
    drafts = wd.fetch(client)
    assert [d["id"] for d in drafts] == [1]
    assert drafts[0]["recipient"] == "Toimittaja Oy"
    assert drafts[0]["reference"] == "1009"
    assert client.calls[0] == ("/v1/transfers", {"profile": 222, "status": "incoming_payment_waiting",
                                                 "limit": 100, "offset": 0})


def test_remember_then_match_invoice(tmp_path):
    path = str(tmp_path / "drafts.json")
    plan = {"transfer_id": 55, "amount": Decimal("84.10"), "currency": "EUR", "reference": "1232",
            "customer_transaction_id": ctid(INVOICE)}
    wd.remember(plan, "Toimittaja Oy", path)
    wd.remember(plan, "Toimittaja Oy", path)  # sama siirto ei tuplaannu
    drafts = wd.load(path)["drafts"]
    assert len(drafts) == 1
    index = wd.by_transaction_id(drafts)
    assert wd.draft_for_invoice(INVOICE, index)["id"] == 55
    assert wd.draft_for_invoice({**INVOICE, "amount": Decimal("84.11")}, index) is None


def test_expiry_and_age():
    assert wd.expires_on({"created": "2026-12-07T10:00:00+00:00"}) == dt.date(2026, 12, 21)
    assert wd.expires_on({"created": ""}) is None
    state = {"fetched": "2026-12-07T10:00:00"}
    assert wd.age_seconds(state, dt.datetime(2026, 12, 7, 11, 0)) == 3600
    assert wd.age_seconds({"fetched": None}) is None


def test_load_missing_file_is_empty(tmp_path):
    assert wd.load(str(tmp_path / "nope.json")) == {"fetched": None, "drafts": []}
