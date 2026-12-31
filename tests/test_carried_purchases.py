"""Siirtyvä osto: tilauksesta kirjattu kulu ei tuplaudu maksusta eikä laskusta."""

import csv
import json
import os
import shutil
import sys
from datetime import date
from decimal import Decimal
from unittest.mock import patch

import pytest
from textual.app import App
from textual.widgets import Button, Input

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as A
import carried_purchases as cp
from rebuild_accounting import main as rebuild_main

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAY = date(2026, 12, 31)
CONFIG = {
    "bank_accounts": [
        {"ledger": "1910", "name": "Pankkitili 1", "statement_id": "111", "role": "checking",
         "voucher_prefix": "T", "bank": "wise"},
    ],
    "outgoing_rules": [
        {"keywords": ["Amazon", "Amzn"], "account": "7680 Atk-laitehankinnat", "vat_type": "none"},
    ],
}


def register(root, **kw):
    args = {"keywords": ["Amazon", "Amzn"], "order_number": "302-1234567-7654321", **kw}
    return cp.register(str(root), "2026", "OL1/26", DAY, Decimal("100.00"), "2871 Ostovelat", **args)


def statement(root, year, rows):
    folder = root / year / "tiliotteet" / "ajantasaiset"
    os.makedirs(folder, exist_ok=True)
    with open(folder / f"statement_111_EUR_{year}-01-01_{year}-12-31.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["TransferWise ID", "Date", "Date Time", "Amount", "Currency", "Description", "Payment Reference",
                    "Running Balance", "Total fees"])
        for tx, day, amount, desc in rows:
            w.writerow([tx, day, f"{day} 12:00:00.000", amount, "EUR", desc, "", "0.00", "0.00"])


@pytest.fixture
def root(tmp_path):
    shutil.copy(os.path.join(PROJECT_ROOT, "tilikartta.csv"), tmp_path / "tilikartta.csv")
    (tmp_path / "rebuild_config.json").write_text(json.dumps(CONFIG), encoding="utf-8")
    for year in ("2026", "2027"):
        os.makedirs(tmp_path / year)
    (tmp_path / "2026" / "päiväkirja.csv").write_text(
        "Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n"
        "31.12.2026;OL1/26;7690 Pienhankinnat;Amazon.de, tilaus 302-1234567-7654321;100,00;\n"
        "31.12.2026;OL1/26;2871 Ostovelat;Amazon.de, tilaus 302-1234567-7654321;;100,00\n",
        encoding="utf-8",
    )
    (tmp_path / "2027" / "päiväkirja.csv").write_text(
        "Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n", encoding="utf-8")
    return tmp_path


def rebuild(root, year):
    with patch("rebuild_accounting.root_dir", str(root)):
        rebuild_main(year=year)
    with open(root / year / "päiväkirja_cleaned.csv", encoding="utf-8") as f:
        return list(csv.DictReader(f, delimiter=";"))


def debits(rows, account):
    return [r["Debet €"] for r in rows if r["Tili"].startswith(account) and r["Debet €"]]


def test_split_payments_over_the_year_end_settle_the_debt_only_once(root):
    register(root)
    statement(root, "2026", [("CARD-1", "31-12-2026", "-30.00", "Card transaction issued by Amzn Mktp De")])
    statement(root, "2027", [
        ("CARD-2", "03-01-2027", "-50.00", "Card transaction issued by Amzn Mktp De"),
        ("CARD-3", "05-01-2027", "-20.00", "Card transaction issued by Amazon.de"),
        ("CARD-4", "06-01-2027", "-15.00", "Card transaction issued by Amazon.de"),
    ])

    first = rebuild(root, "2026")
    assert debits(first, "7690") == ["100,00"]
    assert debits(first, "7680") == []
    assert debits(first, "2871") == ["30,00"]

    second = rebuild(root, "2027")
    assert debits(second, "2871") == ["50,00", "20,00"]
    # Velka on kuitattu, joten seuraava ostos on tavallinen uusi kulu.
    assert debits(second, "7680") == ["15,00"]
    assert rebuild(root, "2027") == second


def test_unrelated_payment_does_not_settle_a_carried_purchase(root):
    register(root)
    statement(root, "2026", [("CARD-9", "31-12-2026", "-99.00", "Card transaction issued by Kahvila")])
    assert debits(rebuild(root, "2026"), "2871") == []


def test_match_respects_dates_amount_and_skip_list(root):
    register(root, valid_until=date(2027, 1, 31))
    entries = cp.load(root)
    entries[0]["ohita"] = ["CARD-X"]
    cp._save(str(root), entries)
    s = cp.Settler(str(root), "2027")
    assert s.match(date(2026, 12, 30), Decimal(10), "Amazon") is None
    assert s.match(date(2027, 2, 1), Decimal(10), "Amazon") is None
    assert s.match(date(2027, 1, 2), Decimal("100.01"), "Amazon") is None
    assert s.match(date(2027, 1, 2), Decimal(10), "Amazon", "CARD-X") is None
    assert s.match(date(2027, 1, 2), Decimal(10), "AMAZON", "CARD-Y")
    assert any("VAROITUS" in line and "90.00" in line for line in s.report(today=date(2027, 2, 1)))


def test_invoice_is_recognised_by_order_number_or_supplier(root):
    entries = [register(root)]
    assert cp.matches_invoice(entries, "Bestellnummer 302-1234567-7654321", "Myyjä", Decimal(5), None) == ["OL1/26"]
    assert cp.matches_invoice(entries, "", "Amazon EU", Decimal(20), date(2027, 1, 5)) == ["OL1/26"]
    assert cp.matches_invoice(entries, "9302-1234567-76543210", "Myyjä", Decimal(5), None) == []


def test_broken_registry_is_an_error(root):
    (root / cp.REGISTRY_FILE).write_text('[{"hakusanat": ["x"], "tosite": "OL1/26"}]', encoding="utf-8")
    with pytest.raises(ValueError, match="OL1/26"):
        cp.Settler(str(root), "2027")


def test_register_replaces_and_unregister_removes(root):
    register(root)
    register(root, keywords=["Amazon"])
    assert [e["hakusanat"] for e in cp.load(root)] == [["Amazon"]]
    with pytest.raises(ValueError, match="hakusana"):
        register(root, keywords=[" "])
    cp.unregister(str(root), "2026", "OL1/26")
    assert cp.load(root) == []


def test_suggestions_and_liability_come_from_the_voucher():
    rows = [
        {"Tili": "7690 X", "Selite": "Esimerkki Oy / Kauppa, tilaus 123456 (kaiuttimet)", "Debet €": "10,00", "Kredit €": ""},
        {"Tili": "2871 Ostovelat", "Selite": "", "Debet €": "", "Kredit €": "10,00"},
    ]
    assert cp.suggest(rows) == (["Esimerkki"], "123456")
    assert cp.liability_of(rows) == ("2871 Ostovelat", Decimal("10.00"))
    assert cp.liability_of([*rows, {"Tili": "1910 Pankki"}]) is None


@pytest.mark.asyncio
async def test_modal_returns_the_fields():
    class Host(App):
        result = "unset"

        def on_mount(self):
            self.push_screen(
                A.CarriedPurchaseModal("OL1/26", Decimal(100), ["Amazon", "Amzn"], "305", "01.03.2027", False),
                lambda r: setattr(self, "result", r),
            )

    async with Host().run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        pilot.app.screen.query_one("#cp-until", Input).value = "virhe"
        pilot.app.screen.query_one("#cp-save", Button).press()
        await pilot.pause()
        assert pilot.app.result == "unset"
        pilot.app.screen.query_one("#cp-until", Input).value = "15.02.2027"
        pilot.app.screen.query_one("#cp-save", Button).press()
        await pilot.pause()
        await pilot.pause()
        assert pilot.app.result["valid_until"] == date(2027, 2, 15)
        assert pilot.app.result["order_number"] == "305"


def test_rebuild_script_is_found_outside_the_data_directory():
    assert os.path.isfile(A.REBUILD_SCRIPT)
