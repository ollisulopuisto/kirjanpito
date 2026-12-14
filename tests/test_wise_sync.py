"""Rajapinnasta noudettu tiliote pitää kelvata olemassa olevalle jäsentimelle.

Tärkein testi on kierros API-JSON -> CSV -> parsers.parse_wise: se todistaa
että nouto korvaa käsin lataamisen oikeasti eikä vain melkein.
"""

import os
import sys
from datetime import date
from decimal import Decimal
from typing import Any, ClassVar

import httpx
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from parsers import parse_wise
from wise_client import WiseClient
from wise_sync import (
    STATEMENT_COLUMNS,
    compare_to_existing,
    statement_filename,
    statement_rows,
    sync_year,
    write_statement_csv,
)

STATEMENT = {
    "transactions": [
        {
            "type": "DEBIT",
            "date": "2026-01-13T10:30:00.000Z",
            "amount": {"value": -44.30, "currency": "EUR"},
            "totalFees": {"value": 0.00, "currency": "EUR"},
            "runningBalance": {"value": 955.70, "currency": "EUR"},
            "referenceNumber": "CARD-0001",
            "details": {
                "type": "CARD",
                "description": "Card transaction of 44.30 EUR issued by Hsl Mobiili HSL",
                "merchant": {"name": "Hsl Mobiili HSL"},
                "cardLastFourDigits": "1234",
            },
        },
        {
            "type": "CREDIT",
            "date": "2026-01-20T08:00:00.000Z",
            "amount": {"value": 1000.00, "currency": "EUR"},
            "totalFees": {"value": 0.00, "currency": "EUR"},
            "runningBalance": {"value": 1955.70, "currency": "EUR"},
            "referenceNumber": "TRANSFER-0002",
            "details": {
                "type": "DEPOSIT",
                "description": "Received money from ACME OY",
                "senderName": "ACME OY",
                "paymentReference": "765090385083",
            },
        },
    ]
}

USD_STATEMENT = {
    "transactions": [
        {
            "type": "DEBIT",
            "date": "2026-02-02T12:00:00.000Z",
            "amount": {"value": -50.00, "currency": "USD"},
            "runningBalance": {"value": 0.00, "currency": "USD"},
            "referenceNumber": "FX-0003",
            "details": {"type": "CONVERSION", "description": "Converted"},
            "exchangeDetails": {
                "fromAmount": {"value": -50.00, "currency": "USD"},
                "toAmount": {"value": 46.10, "currency": "EUR"},
                "rate": 0.922,
            },
        }
    ]
}


def make_client(balances, statements):
    def handler(request):
        path = request.url.path
        if path.endswith("/balances"):
            return httpx.Response(200, json=balances)
        for bid, payload in statements.items():
            if f"/balance-statements/{bid}/" in path:
                return httpx.Response(200, json=payload)
        return httpx.Response(404, json={})

    return WiseClient(
        token="tok", profile_id=222, transport=httpx.MockTransport(handler)
    )


# --------------------------------------------------------------------------
# CSV-sopimus
# --------------------------------------------------------------------------


def test_columns_match_the_format_parse_wise_reads():
    rows = statement_rows(STATEMENT)
    assert rows
    for row in rows:
        assert list(row.keys()) == [c for c in STATEMENT_COLUMNS if c != "Kirjanpito Escaped"]


def test_round_trip_through_the_existing_parser(tmp_path):
    """API-JSON -> CSV -> parse_wise ilman että mikään kenttä katoaa."""
    path = tmp_path / "statement_100000002_EUR_2026-01-01_2026-12-31.csv"
    write_statement_csv(str(path), statement_rows(STATEMENT))

    with open(path, "r", encoding="utf-8") as f:
        parsed = parse_wise(f, account_id="1910")

    by_id = {p.id: p for p in parsed}
    assert set(by_id) == {"CARD-0001", "TRANSFER-0002"}

    card = by_id["CARD-0001"]
    assert card.date == date(2026, 1, 13)
    assert card.amount == Decimal("-44.30")
    assert card.currency == "EUR"
    assert "Hsl Mobiili" in card.description
    assert card.merchant == "Hsl Mobiili HSL"
    assert card.amount_eur == Decimal("-44.30")
    assert card.account_id == "1910"

    deposit = by_id["TRANSFER-0002"]
    assert deposit.amount == Decimal("1000.00")
    assert deposit.reference == "765090385083"


def test_currency_conversion_survives_the_round_trip(tmp_path):
    path = tmp_path / "statement_100000001_USD_2026-01-01_2026-12-31.csv"
    write_statement_csv(str(path), statement_rows(USD_STATEMENT))

    with open(path, "r", encoding="utf-8") as f:
        (parsed,) = parse_wise(f, account_id="1984")

    assert parsed.currency == "USD"
    assert parsed.amount == Decimal("-50.00")
    # parse_wise ottaa EUR-vasta-arvon Exchange To Amount -sarakkeesta.
    assert parsed.amount_eur == Decimal("46.10")


def test_date_is_written_in_the_format_parse_wise_expects():
    (row, _) = statement_rows(STATEMENT)[:2]
    assert row["Date"] == "13-01-2026"


def test_malformed_transactions_are_skipped_not_guessed():
    rows = statement_rows({"transactions": [None, "nope", {}]})
    assert len(rows) == 1  # tyhjä dict tuottaa tyhjän rivin, muut ohitetaan
    assert statement_rows(None) == []
    assert statement_rows({}) == []


# --------------------------------------------------------------------------
# Nouto
# --------------------------------------------------------------------------


def test_sync_writes_one_file_per_balance(tmp_path):
    client = make_client(
        [{"id": 100000002, "currency": "EUR"}, {"id": 100000001, "currency": "USD"}],
        {100000002: STATEMENT, 100000001: USD_STATEMENT},
    )
    results = sync_year(client, 2026, root=str(tmp_path), out=lambda *_: None)

    assert len(results) == 2
    assert all(r["written"] for r in results)
    written = sorted(os.listdir(tmp_path / "2026" / "tiliotteet" / "ajantasaiset"))
    assert written == [
        f for f in written if f.startswith("statement_") and f.endswith(".csv")
    ]
    assert any("100000002_EUR" in f for f in written)


def test_existing_statement_is_not_overwritten_by_default(tmp_path):
    """Käsin ladatut tiliotteet ovat lähdeaineistoa.

    Nimi on tarkoituksella eri kuin noudon tuottama: noudon aikaväli päättyy
    tähän päivään. Ohituksen pitää silti osua, koska tarkistus tehdään saldon
    eikä tiedostonimen perusteella.
    """
    directory = tmp_path / "2026" / "tiliotteet" / "ajantasaiset"
    os.makedirs(directory)
    name = statement_filename(100000002, "EUR", date(2026, 1, 1), date(2026, 12, 31))
    (directory / name).write_text("ALKUPERÄINEN", encoding="utf-8")

    client = make_client([{"id": 100000002, "currency": "EUR"}], {100000002: STATEMENT})
    results = sync_year(client, 2026, root=str(tmp_path), out=lambda *_: None)

    assert results[0]["written"] is False
    assert (directory / name).read_text(encoding="utf-8") == "ALKUPERÄINEN"


def test_overwrite_replaces_rather_than_adding_a_second_statement(tmp_path):
    """Kaksi tiliotetta samalle saldolle olisi vaarallista: rebuildin
    find_statement_file() ottaa niistä sen jonka sattuu löytämään ensin."""
    directory = tmp_path / "2026" / "tiliotteet" / "ajantasaiset"
    os.makedirs(directory)
    stale = statement_filename(100000002, "EUR", date(2026, 1, 1), date(2026, 12, 31))
    (directory / stale).write_text("ALKUPERÄINEN", encoding="utf-8")

    client = make_client([{"id": 100000002, "currency": "EUR"}], {100000002: STATEMENT})
    sync_year(client, 2026, root=str(tmp_path), overwrite=True, out=lambda *_: None)

    remaining = [f for f in os.listdir(directory) if "100000002" in f]
    assert len(remaining) == 1, f"saldolle jäi useampi tiliote: {remaining}"
    assert "ALKUPERÄINEN" not in (directory / remaining[0]).read_text(encoding="utf-8")


def test_verify_never_writes(tmp_path):
    client = make_client([{"id": 100000002, "currency": "EUR"}], {100000002: STATEMENT})
    sync_year(client, 2026, root=str(tmp_path), verify=True, out=lambda *_: None)

    assert not os.path.exists(tmp_path / "2026" / "tiliotteet" / "ajantasaiset")


# --------------------------------------------------------------------------
# Vertailu käsin ladattuun
# --------------------------------------------------------------------------


def test_comparison_surfaces_a_missing_transaction(tmp_path):
    """Väärin arvattu kenttä näkyy juuri tässä vertailussa."""
    path = tmp_path / "old.csv"
    rows = statement_rows(STATEMENT)
    write_statement_csv(str(path), rows)

    fewer = rows[:1]
    diff = compare_to_existing(str(path), fewer)

    assert diff["rows_existing"] == 2
    assert diff["rows_api"] == 1
    assert diff["only_in_existing"] == ["TRANSFER-0002"]
    assert diff["amount_existing"] != diff["amount_api"]


def test_comparison_is_quiet_when_they_agree(tmp_path):
    path = tmp_path / "old.csv"
    rows = statement_rows(STATEMENT)
    write_statement_csv(str(path), rows)

    diff = compare_to_existing(str(path), rows)
    assert diff["only_in_existing"] == []
    assert diff["only_in_api"] == []
    assert diff["amount_existing"] == diff["amount_api"]


def test_write_statement_csv_neutralises_formula_injection(tmp_path):
    """Kaavamerkit tekstikentissä suojataan, jottei taulukkolaskenta suorita niitä."""
    path = tmp_path / "statement_unsafe.csv"
    malicious_row = {
        "TransferWise ID": "=cmd|'/c calc'!A1",
        "Date": "01-01-2026",
        "Date Time": "2026-01-01T00:00:00.000Z",
        "Amount": "100.00",
        "Currency": "EUR",
        "Description": "=1+1",
        "Payment Reference": "+SUM(A1)",
        "Running Balance": "100.00",
        "Exchange From": "",
        "Exchange To": "",
        "Exchange Rate": "",
        "Payer Name": "@attacker",
        "Payee Name": "-cmd|' /c calc'!A1",
        "Payee Account Number": "",
        "Merchant": "=calc",
        "Card Last Four Digits": "",
        "Card Holder Full Name": "\tmalicious",
        "Attachment": "",
        "Note": "",
        "Total fees": "",
        "Exchange To Amount": "",
        "Transaction Type": "CREDIT",
        "Transaction Details Type": "DEPOSIT",
    }
    write_statement_csv(str(path), [malicious_row])

    content = path.read_text(encoding="utf-8")
    assert "'=cmd|'/c calc'!A1" in content
    assert "'=1+1" in content
    assert "'+SUM(A1)" in content
    assert "'@attacker" in content
    assert "'-cmd|' /c calc'!A1" in content

    # Vertailun pitää toimia oikein myös suojatun tiliotteen kanssa
    diff = compare_to_existing(str(path), [malicious_row])
    assert diff["only_in_existing"] == []
    assert diff["only_in_api"] == []


def test_compare_to_existing_handles_whitespace_prefixed_formula_ids(tmp_path):
    """Välilyönnillä ja kaavamerkillä alkavat ID:t eivät saa hajottaa vertailua."""
    path = tmp_path / "statement_ws.csv"
    row = {
        "TransferWise ID": " =123",
        "Date": "01-01-2026",
        "Date Time": "2026-01-01T00:00:00.000Z",
        "Amount": "10.00",
        "Currency": "EUR",
        "Description": "Test",
        "Payment Reference": "",
        "Running Balance": "10.00",
        "Exchange From": "",
        "Exchange To": "",
        "Exchange Rate": "",
        "Payer Name": "",
        "Payee Name": "",
        "Payee Account Number": "",
        "Merchant": "",
        "Card Last Four Digits": "",
        "Card Holder Full Name": "",
        "Attachment": "",
        "Note": "",
        "Total fees": "",
        "Exchange To Amount": "",
        "Transaction Type": "CREDIT",
        "Transaction Details Type": "DEPOSIT",
    }
    write_statement_csv(str(path), [row])

    # Written file should have safety apostrophe before leading space
    content = path.read_text(encoding="utf-8")
    assert "' =123" in content

    diff = compare_to_existing(str(path), [row])
    assert diff["only_in_existing"] == []
    assert diff["only_in_api"] == []


# -- SCA-allekirjoitus noudossa -------------------------------------------
#
# Tiliote vaatii vahvan tunnistautumisen myös lukuoikeuksin. Avain oli
# olemassa ja .env osoitti siihen, mutta main() rakensi WiseClientin ilman
# signeriä, joten nouto kaatui ScaRequirediin kuin avainta ei olisi.


class _FakeClient:
    """WiseClientin sijainen: tallentaa vain sen, saiko se signerin."""

    captured: ClassVar[dict[str, Any]] = {}

    def __init__(self, token, profile_id=None, signer=None, **kwargs):
        _FakeClient.captured = {"token": token, "signer": signer}
        self.profile_id = profile_id

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_balances(self):
        return []


def _settings(key_path):
    return lambda load=True: {
        "token": "tok",
        "profile_id": 1,
        "private_key_path": key_path,
    }


def test_main_passes_a_signer_when_a_key_is_configured(monkeypatch, tmp_path):
    import config
    import wise_client
    import wise_payments
    import wise_sync

    key = tmp_path / "avain.pem"
    key.write_text("-----BEGIN PRIVATE KEY-----\n")

    monkeypatch.setattr(config, "wise_settings", _settings(str(key)))
    monkeypatch.setattr(wise_payments, "make_signer", lambda p: ("allekirjoittaja", p))
    monkeypatch.setattr(wise_client, "WiseClient", _FakeClient)

    wise_sync.main(["--year", "2026", "--verify"])

    assert _FakeClient.captured["signer"] == ("allekirjoittaja", str(key))


def test_main_works_without_a_key(monkeypatch):
    """Ilman avainta nouto saa yhä yrittää: saldot eivät vaadi SCA:ta."""
    import config
    import wise_client
    import wise_sync

    monkeypatch.setattr(config, "wise_settings", _settings(None))
    monkeypatch.setattr(wise_client, "WiseClient", _FakeClient)

    wise_sync.main(["--year", "2026", "--verify"])

    assert _FakeClient.captured["signer"] is None


def test_main_refuses_a_key_path_that_points_nowhere(monkeypatch, tmp_path):
    """Väärä polku on virhe heti, ei vasta Wisen haasteen jälkeen.

    Muuten oire on ScaRequired ja viesti kehottaa asettamaan muuttujan, joka
    on jo asetettu - eli ohjaa korjaamaan väärää asiaa.
    """
    import config
    import wise_client
    import wise_sync

    missing = tmp_path / "ei-ole.pem"
    monkeypatch.setattr(config, "wise_settings", _settings(str(missing)))
    monkeypatch.setattr(wise_client, "WiseClient", _FakeClient)

    with pytest.raises(SystemExit) as e:
        wise_sync.main(["--year", "2026", "--verify"])

    assert str(missing) in str(e.value)


def test_interrupted_statement_write_leaves_old_statement_intact(tmp_path, monkeypatch):
    """Katkaistu tiliote näyttäisi seuraavalla ajolla jo olemassa olevalta."""
    import paths

    directory = tmp_path / "2026" / "tiliotteet" / "ajantasaiset"
    os.makedirs(directory)
    stale = statement_filename(100000002, "EUR", date(2026, 1, 1), date(2026, 12, 31))
    (directory / stale).write_text("ALKUPERÄINEN", encoding="utf-8")

    def broken(*args):
        raise OSError("virtakatko")

    monkeypatch.setattr(paths.os, "replace", broken)
    client = make_client([{"id": 100000002, "currency": "EUR"}], {100000002: STATEMENT})
    with pytest.raises(OSError):
        sync_year(client, 2026, root=str(tmp_path), overwrite=True, out=lambda *_: None)
    assert os.listdir(directory) == [stale]
    assert (directory / stale).read_text(encoding="utf-8") == "ALKUPERÄINEN"


def test_crash_between_write_and_rename_leaves_one_statement(tmp_path, monkeypatch):
    import paths

    directory = tmp_path / "2026" / "tiliotteet" / "ajantasaiset"
    os.makedirs(directory)
    stale = statement_filename(100000002, "EUR", date(2026, 1, 1), date(2026, 12, 31))
    (directory / stale).write_text("ALKUPERÄINEN", encoding="utf-8")

    real_replace = paths.os.replace
    calls = []

    def replace_then_crash(src, dst):
        calls.append(dst)
        if len(calls) == 1:
            return real_replace(src, dst)  # atomic_write onnistuu
        raise OSError("virtakatko ennen nimenvaihtoa")

    monkeypatch.setattr(paths.os, "replace", replace_then_crash)
    client = make_client([{"id": 100000002, "currency": "EUR"}], {100000002: STATEMENT})
    with pytest.raises(OSError):
        sync_year(client, 2026, root=str(tmp_path), overwrite=True, out=lambda *_: None)

    remaining = [f for f in os.listdir(directory) if "100000002" in f]
    assert remaining == [stale]
    assert "ALKUPERÄINEN" not in (directory / stale).read_text(encoding="utf-8")
