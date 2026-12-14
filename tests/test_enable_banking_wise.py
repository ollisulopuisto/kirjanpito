import csv
import os
from datetime import date
from decimal import Decimal

from enable_banking_wise import api_rows, merge_statement, sync_statements, to_wise_row


def tx(ref, amount, indicator, day, code, info, debtor=None, creditor=None, status="BOOK"):
    return {
        "entry_reference": ref,
        "transaction_amount": {"currency": "EUR", "amount": amount},
        "credit_debit_indicator": indicator,
        "booking_date": day,
        "bank_transaction_code": {"code": code},
        "remittance_information": info,
        "debtor": {"name": debtor} if debtor else None,
        "creditor": {"name": creditor} if creditor else None,
        "status": status,
    }


CARD_FX = tx(
    "100000002.CARD-1", "81.63", "DBIT", "2026-11-01", "CARD",
    ["CARD-1", "Card transaction of 95.88 USD issued by Readwise READWISE.IO (fee: 0.37 EUR)"],
)
CARD_FEE = tx(
    "100000002.FEE-CARD-1", "0.37", "DBIT", "2026-11-01", "CARD",
    ["FEE-CARD-1", "Wise Charges for: CARD-1"],
)
DEPOSIT = tx(
    "100000002.TRANSFER-2", "74.18", "CRDT", "2026-11-02", "DEPOSIT",
    ["TRANSFER-2", "STRIPE/STRIPE-X"], debtor="STRIPE",
)
PAYMENT = tx(
    "100000002.TRANSFER-3", "19.99", "DBIT", "2026-11-03", "TRANSFER",
    ["TRANSFER-3", "12614 28114"], creditor="DNA Oyj",
)


def test_card_row_matches_wise_csv_format():
    balance_id, row = to_wise_row(CARD_FX)
    assert balance_id == "100000002"
    assert row["TransferWise ID"] == "CARD-1"
    assert row["Date"] == "01-11-2026"
    assert row["Amount"] == "-81.63"
    assert row["Description"].startswith("Card transaction of 95.88 USD")
    assert row["Merchant"] == "Readwise READWISE.IO"
    assert row["Total fees"] == "0.37"
    assert (row["Exchange To"], row["Exchange To Amount"]) == ("USD", "95.88")


def test_transfers_use_wise_csv_wording():
    _, dep = to_wise_row(DEPOSIT)
    assert dep["Description"] == "Received money from STRIPE with reference STRIPE/STRIPE-X"
    assert dep["Payer Name"] == "STRIPE" and dep["Payment Reference"] == "STRIPE/STRIPE-X"
    _, pay = to_wise_row(PAYMENT)
    assert pay["Description"] == "Sent money to DNA Oyj"
    assert pay["Payee Name"] == "DNA Oyj" and pay["Payment Reference"] == "12614 28114"
    assert pay["Amount"] == "-19.99"


def test_fee_row_inherits_merchant_and_pending_is_skipped():
    pending = dict(PAYMENT, entry_reference="100000002.TRANSFER-9", status="PDNG")
    rows = api_rows([CARD_FEE, CARD_FX, pending])["100000002"]
    assert [r["TransferWise ID"] for r in rows] == ["FEE-CARD-1", "CARD-1"]
    assert rows[0]["Merchant"] == "Readwise READWISE.IO"
    assert rows[0]["Total fees"] == "0"


def test_merge_keeps_prior_rows_and_continues_running_balance():
    prior = [
        {"TransferWise ID": "CARD-1", "Date": "01-11-2026", "Date Time": "01-11-2026 11:53:39.921",
         "Amount": "-81.63", "Running Balance": "100.00", "Exchange Rate": "1.17"},
        # Peruutettu katevaraus: PSD2 ei anna tätä, mutta sen on säilyttävä.
        {"TransferWise ID": "CARD-0", "Date": "01-11-2026", "Date Time": "01-11-2026 09:00:00.000",
         "Amount": "-7.70", "Running Balance": "181.63"},
    ]
    new = api_rows([CARD_FX, DEPOSIT, PAYMENT])["100000002"]
    merged, added = merge_statement(prior, new, opening=None)
    assert added == 2
    assert [r["TransferWise ID"] for r in merged] == ["TRANSFER-3", "TRANSFER-2", "CARD-1", "CARD-0"]
    assert merged[2]["Exchange Rate"] == "1.17"  # aiempi rivi sellaisenaan
    assert merged[1]["Running Balance"] == "174.18"
    assert merged[0]["Running Balance"] == "154.19"


class FakeClient:
    def __init__(self, by_uid):
        self.by_uid = by_uid

    def get_transactions(self, uid, date_from=None, date_to=None):
        return self.by_uid.get(uid, [])


def _rows(path):
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def test_sync_archives_manual_statement_and_preserves_extra_columns(tmp_path, monkeypatch):
    monkeypatch.setattr("fiscal_year.period_for_label", _period)
    directory = tmp_path / "2026" / "tiliotteet" / "ajantasaiset"
    directory.mkdir(parents=True)
    manual = directory / "statement_100000002_EUR_2026-01-01_2026-11-01.csv"
    manual.write_text(
        '"TransferWise ID",Date,"Date Time",Amount,Currency,Description,"Running Balance","Traded Units-0"\n'
        'CARD-1,01-11-2026,"01-11-2026 11:53:39.921",-81.63,EUR,"Card",100.00,0.5\n',
        encoding="utf-8",
    )
    client = FakeClient({"u1": [CARD_FX, DEPOSIT]})
    results = sync_statements(client, [{"uid": "u1", "currency": "EUR", "name": "Main"}],
                              "2026", root=str(tmp_path), out=lambda *_: None,
                              today=date(2026, 11, 2))

    assert results[0]["added"] == 1
    files = os.listdir(directory)
    assert files == ["statement_100000002_EUR_2026-01-01_2026-11-02.csv"]
    assert os.listdir(tmp_path / "2026" / "tiliotteet" / "arkisto") == [manual.name]
    rows = _rows(directory / files[0])
    assert [r["TransferWise ID"] for r in rows] == ["TRANSFER-2", "CARD-1"]
    assert rows[1]["Traded Units-0"] == "0.5"
    assert rows[0]["Running Balance"] == "174.18"

    # Toinen ajo: ei mitään uutta, tiedosto ennallaan.
    again = sync_statements(client, [{"uid": "u1", "currency": "EUR", "name": "Main"}],
                            "2026", root=str(tmp_path), out=lambda *_: None,
                            today=date(2026, 11, 2))
    assert again[0]["added"] == 0


def test_new_year_opens_from_previous_year_closing(tmp_path, monkeypatch):
    monkeypatch.setattr("fiscal_year.period_for_label", _period)
    prev = tmp_path / "2025" / "tiliotteet" / "ajantasaiset"
    prev.mkdir(parents=True)
    (prev / "statement_100000002_EUR_2025-01-01_2025-12-31.csv").write_text(
        '"TransferWise ID",Date,"Date Time",Amount,"Running Balance"\n'
        'X-2,31-12-2025,"31-12-2025 10:00:00.000",-1.00,500.00\n'
        'X-1,30-12-2025,"30-12-2025 10:00:00.000",-1.00,501.00\n',
        encoding="utf-8",
    )
    sync_statements(FakeClient({"u1": [DEPOSIT]}), [{"uid": "u1", "currency": "EUR"}],
                    "2026", root=str(tmp_path), out=lambda *_: None, today=date(2026, 11, 2))
    (path,) = (tmp_path / "2026" / "tiliotteet" / "ajantasaiset").iterdir()
    assert Decimal(_rows(path)[0]["Running Balance"]) == Decimal("574.18")


def _period(label):
    from types import SimpleNamespace

    y = int(label)
    return SimpleNamespace(start=date(y, 1, 1), end=date(y, 12, 31))


def test_same_day_additions_sort_after_downloaded_rows():
    prior = [{"TransferWise ID": "CARD-0", "Date": "02-11-2026",
              "Date Time": "02-11-2026 14:25:28.497", "Amount": "-5.00", "Running Balance": "100.00"}]
    merged, added = merge_statement(prior, api_rows([DEPOSIT])["100000002"], opening=None)
    assert added == 1
    assert [r["TransferWise ID"] for r in merged] == ["TRANSFER-2", "CARD-0"]
    assert merged[0]["Date Time"] == "02-11-2026 23:59:59.000"


def test_locked_year_is_not_touched(tmp_path, monkeypatch):
    import pytest

    from enable_banking_wise import SyncError

    monkeypatch.setattr("fiscal_year.period_for_label", _period)
    (tmp_path / "2025").mkdir()
    (tmp_path / "2025" / "locked").write_text("2026-06-17", encoding="utf-8")
    with pytest.raises(SyncError, match="lukittu"):
        sync_statements(FakeClient({"u1": [DEPOSIT]}), [{"uid": "u1"}], "2025",
                        root=str(tmp_path), out=lambda *_: None)
    assert not (tmp_path / "2025" / "tiliotteet").exists()


HOLVI_OUT = {
    "entry_reference": "d9c4cbfa", "transaction_amount": {"currency": "EUR", "amount": "584.00"},
    "creditor": {"name": "Esimerkki oy"}, "creditor_account": {"iban": "BE79905000012333"},
    "credit_debit_indicator": "DBIT", "status": "BOOK", "booking_date": "2026-11-23",
    "remittance_information": ["Spotify payout"],
}
HOLVI_IN = {
    "entry_reference": "788519ae", "transaction_amount": {"currency": "EUR", "amount": "582.08"},
    "debtor": {"name": "PayPal (Europe) Sarl et CIE SCA"}, "credit_debit_indicator": "CRDT",
    "status": "BOOK", "booking_date": "2026-11-20",
    "remittance_information": ["Spotify S4P Payouts for November 2026"],
}


def test_other_bank_rows_get_account_key_and_wise_wording():
    rows = api_rows([HOLVI_OUT, HOLVI_IN], default_key="79977000012349")["79977000012349"]
    incoming, outgoing = rows
    assert incoming["Description"] == (
        "Received money from PayPal (Europe) Sarl et CIE SCA with reference Spotify S4P Payouts for November 2026"
    )
    assert outgoing["Description"] == "Sent money to Esimerkki oy"
    assert outgoing["Payee Account Number"] == "BE79 9050 0001 2333"
    assert outgoing["TransferWise ID"] == "d9c4cbfa"
    # Ilman avainta rivi ei kuulu mihinkään tiliotteeseen.
    assert api_rows([HOLVI_OUT]) == {}


def test_sync_names_other_bank_statement_by_iban(tmp_path, monkeypatch):
    monkeypatch.setattr("fiscal_year.period_for_label", _period)
    account = {"uid": "h1", "currency": "EUR", "name": "Esimerkki Oy",
               "account_id": {"iban": "FI9579977000012349"}}
    sync_statements(FakeClient({"h1": [HOLVI_IN, HOLVI_OUT]}), [account], "2026",
                    root=str(tmp_path), out=lambda *_: None, today=date(2026, 12, 4))
    (path,) = (tmp_path / "2026" / "tiliotteet" / "ajantasaiset").iterdir()
    assert path.name == "statement_79977000012349_EUR_2026-01-01_2026-12-04.csv"
    assert _rows(path)[0]["Running Balance"] == "-1.92"


def test_relative_age_and_colour(tmp_path):
    from datetime import datetime

    from enable_banking_wise import (
        age_colour,
        record_sync,
        relative_age,
        seconds_since_sync,
    )

    assert relative_age(None) == "ei haettu" and age_colour(None) == "red"
    assert relative_age(30) == "juuri nyt" and age_colour(30) == "green"
    assert relative_age(5 * 60) == "5 min sitten"
    assert relative_age(3 * 3600) == "3 h sitten" and age_colour(3 * 3600) == ""
    assert relative_age(26 * 3600) == "eilen" and age_colour(26 * 3600) == "yellow"
    assert relative_age(9 * 86400) == "9 pv sitten" and age_colour(9 * 86400) == "red"

    path = str(tmp_path / "haettu.json")
    assert seconds_since_sync(path=path) is None
    record_sync(datetime(2026, 12, 4, 12, 0), path=path)
    assert seconds_since_sync(datetime(2026, 12, 4, 12, 5), path=path) == 300
