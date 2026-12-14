"""Vientien järjestys suomalaisilla päivämäärillä ja tositenumeroilla."""

import datetime
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db
from journal_order import date_key, entry_key, finnish_key, voucher_key


def test_finnish_dates_sort_by_calendar_not_by_day_of_month():
    """Tekstinä pp.kk.vvvv lajittelee kuukauden päivän mukaan: 01.02 < 15.01."""
    dates = ["15.01.2026", "01.02.2026", "02.01.2026", "31.12.2025"]

    assert sorted(dates, key=date_key) == [
        "31.12.2025", "02.01.2026", "15.01.2026", "01.02.2026",
    ]


def test_iso_dates_are_understood_too():
    assert date_key("2026-03-04") == datetime.date(2026, 3, 4)


def test_an_unreadable_date_goes_last_instead_of_raising():
    assert sorted(["xx", "01.01.2026"], key=date_key) == ["01.01.2026", "xx"]


def test_voucher_numbers_sort_as_numbers():
    """Tekstinä "ML12/26" tulisi ennen "ML3/26"."""
    assert sorted(["ML12/26", "ML3/26", "ML1/26"], key=voucher_key) == [
        "ML1/26", "ML3/26", "ML12/26",
    ]


def test_series_without_a_prefix_sort_as_numbers():
    assert sorted(["10/25", "9/25", "100/25"], key=voucher_key) == [
        "9/25", "10/25", "100/25",
    ]


def test_finnish_letters_follow_z_in_finnish_order():
    """Merkkikoodien järjestys olisi Ä, Å, Ö; suomeksi Å, Ä, Ö."""
    words = ["Ö", "Ä", "Å", "Z", "A"]

    assert sorted(words, key=finnish_key) == ["A", "Z", "Å", "Ä", "Ö"]


def test_same_day_orders_by_series_then_number():
    rows = [
        ("01.01.2026", "T002/26"),
        ("01.01.2026", "AS1/26"),
        ("01.01.2026", "T001/26"),
    ]

    assert [t for _, t in sorted(rows, key=lambda r: entry_key(*r))] == [
        "AS1/26", "T001/26", "T002/26",
    ]


def _db_with(tmp_path, entries):
    path = str(tmp_path / "accounting.db")
    db.init_db(path)
    conn = sqlite3.connect(path)
    for tosite, pvm, debet, kredit in entries:
        conn.execute(
            "INSERT OR IGNORE INTO vouchers (year, tosite, deleted) VALUES ('2025', ?, 0)",
            (tosite,),
        )
        conn.execute(
            "INSERT INTO journal_entries (year, tosite, pvm, tili, selite, debet, kredit)"
            " VALUES ('2025', ?, ?, '1910 Pankkitili', '', ?, ?)",
            (tosite, pvm, debet, kredit),
        )
    conn.commit()
    conn.close()
    return path


def test_the_database_returns_entries_in_calendar_order(tmp_path):
    path = _db_with(tmp_path, [
        ("1/25", "15.01.2025", 100, 0),
        ("2/25", "01.02.2025", 0, 50),
        ("3/25", "02.01.2025", 10, 0),
    ])

    order = [r["tosite"] for r in db.get_active_journal_entries(path, "2025")]

    assert order == ["3/25", "1/25", "2/25"]


def test_the_running_balance_is_computed_in_calendar_order(tmp_path):
    """Juokseva saldo laskettiin ennen tekstijärjestyksessä.

    Vuoden 2025 pankkitilin 164 "negatiivista saldoa" olivat kaikki tämän
    tuotetta: 1.2. otto laskettiin ennen 15.1. talletusta.
    """
    path = _db_with(tmp_path, [
        ("1/25", "15.01.2025", 100, 0),
        ("2/25", "01.02.2025", 0, 50),
    ])

    ledger = db.get_active_ledger_entries(path, "2025", {"1910": "Pankkitili"})

    assert [str(e["balance"]) for e in ledger] == ["100.00", "50.00"]
    assert all(e["balance"] >= 0 for e in ledger)
