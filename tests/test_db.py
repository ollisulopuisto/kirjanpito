import os
import sqlite3
from decimal import Decimal

import pytest

from db import (
    get_active_journal_entries,
    get_deleted_vouchers,
    init_db,
    insert_voucher_and_entries,
    restore_voucher,
    soft_delete_voucher,
)


@pytest.fixture
def db_path():
    # Keep the test database file in the workspace root directory where we have read/write access
    db_file = os.path.join(
        os.path.dirname(os.path.dirname(__file__)), "test_accounting.db"
    )
    if os.path.exists(db_file):
        try:
            os.remove(db_file)
        except OSError:
            pass
    yield db_file
    if os.path.exists(db_file):
        try:
            os.remove(db_file)
        except OSError:
            pass


def test_init_db(db_path):
    init_db(db_path)
    assert os.path.exists(db_path)

    # Check that tables exist
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table';")
    tables = [row[0] for row in cursor.fetchall()]
    conn.close()

    assert "vouchers" in tables
    assert "journal_entries" in tables


def test_init_db_creates_journal_entries_index(db_path):
    init_db(db_path)
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT name, tbl_name FROM sqlite_master WHERE type='index' AND name='idx_journal_entries_year_tosite';"
    )
    row = cursor.fetchone()
    conn.close()

    assert row is not None
    assert row[0] == "idx_journal_entries_year_tosite"
    assert row[1] == "journal_entries"


def test_insert_and_get_active_entries(db_path):
    init_db(db_path)

    # Insert a voucher with multiple entries
    entries = [
        {
            "Pvm": "2025-01-15",
            "Tili": "1910 Pankkitili",
            "Selite": "Testi debit",
            "Debet": Decimal("100.00"),
            "Kredit": Decimal("0.00"),
        },
        {
            "Pvm": "2025-01-15",
            "Tili": "3000 Myynti",
            "Selite": "Testi kredit",
            "Debet": Decimal("0.00"),
            "Kredit": Decimal("100.00"),
        },
    ]

    insert_voucher_and_entries(db_path, "2025", "1/25", entries)

    active = get_active_journal_entries(db_path, "2025")
    assert len(active) == 2

    # Check details of first entry
    assert active[0]["year"] == "2025"
    assert active[0]["tosite"] == "1/25"
    assert active[0]["pvm"] == "2025-01-15"
    assert active[0]["tili"] == "1910 Pankkitili"
    assert active[0]["selite"] == "Testi debit"
    assert active[0]["debet"] == 100.0
    assert active[0]["kredit"] == 0.0


def test_soft_delete_and_restore(db_path):
    init_db(db_path)

    entries_1 = [
        {
            "Pvm": "2025-01-15",
            "Tili": "1910",
            "Selite": "V1",
            "Debet": Decimal("10.0"),
            "Kredit": Decimal("0.0"),
        },
        {
            "Pvm": "2025-01-15",
            "Tili": "3000",
            "Selite": "V1",
            "Debet": Decimal("0.0"),
            "Kredit": Decimal("10.0"),
        },
    ]
    entries_2 = [
        {
            "Pvm": "2025-01-16",
            "Tili": "1910",
            "Selite": "V2",
            "Debet": Decimal("20.0"),
            "Kredit": Decimal("0.0"),
        },
        {
            "Pvm": "2025-01-16",
            "Tili": "3000",
            "Selite": "V2",
            "Debet": Decimal("0.0"),
            "Kredit": Decimal("20.0"),
        },
    ]

    insert_voucher_and_entries(db_path, "2025", "1/25", entries_1)
    insert_voucher_and_entries(db_path, "2025", "2/25", entries_2)

    # Check both are active
    assert len(get_active_journal_entries(db_path, "2025")) == 4
    assert len(get_deleted_vouchers(db_path, "2025")) == 0

    # Soft delete first voucher
    soft_delete_voucher(db_path, "2025", "1/25")

    # Check only second is active
    active = get_active_journal_entries(db_path, "2025")
    assert len(active) == 2
    assert active[0]["tosite"] == "2/25"

    # Check first is in deleted list
    deleted = get_deleted_vouchers(db_path, "2025")
    assert len(deleted) == 1
    assert deleted[0]["tosite"] == "1/25"

    # Restore the voucher
    restore_voucher(db_path, "2025", "1/25")

    # Check both active again
    assert len(get_active_journal_entries(db_path, "2025")) == 4
    assert len(get_deleted_vouchers(db_path, "2025")) == 0


def test_get_active_ledger_entries(db_path):
    from db import get_active_ledger_entries

    init_db(db_path)

    entries = [
        {
            "Pvm": "2025-01-15",
            "Tili": "1910 Pankkitili",
            "Selite": "Eka",
            "Debet": Decimal("100.0"),
            "Kredit": Decimal("0.0"),
        },
        {
            "Pvm": "2025-01-15",
            "Tili": "3000 Myynti",
            "Selite": "Eka",
            "Debet": Decimal("0.0"),
            "Kredit": Decimal("100.0"),
        },
        {
            "Pvm": "2025-01-16",
            "Tili": "1910 Pankkitili",
            "Selite": "Toka",
            "Debet": Decimal("50.0"),
            "Kredit": Decimal("0.0"),
        },
        {
            "Pvm": "2025-01-16",
            "Tili": "3000 Myynti",
            "Selite": "Toka",
            "Debet": Decimal("0.0"),
            "Kredit": Decimal("50.0"),
        },
    ]

    insert_voucher_and_entries(db_path, "2025", "1/25", entries[:2])
    insert_voucher_and_entries(db_path, "2025", "2/25", entries[2:])

    chart = {"1910": "Pankkitili", "3000": "Myynti"}
    ledger = get_active_ledger_entries(db_path, "2025", chart)

    # Filter for account 1910
    ledger_1910 = [e for e in ledger if e["account_number"] == 1910]
    assert len(ledger_1910) == 2
    assert ledger_1910[0]["balance"] == Decimal("100.00")
    assert ledger_1910[1]["balance"] == Decimal("150.00")

    # Soft delete first voucher
    soft_delete_voucher(db_path, "2025", "1/25")

    # Recalculate
    ledger = get_active_ledger_entries(db_path, "2025", chart)
    ledger_1910 = [e for e in ledger if e["account_number"] == 1910]
    assert len(ledger_1910) == 1
    assert ledger_1910[0]["balance"] == Decimal("50.00")


def test_get_voucher_entries(db_path):
    from db import get_voucher_entries

    init_db(db_path)

    entries = [
        {
            "Pvm": "2025-01-15",
            "Tili": "1910 Pankkitili",
            "Selite": "Eka",
            "Debet": Decimal("100.0"),
            "Kredit": Decimal("0.0"),
        },
        {
            "Pvm": "2025-01-15",
            "Tili": "3000 Myynti",
            "Selite": "Eka",
            "Debet": Decimal("0.0"),
            "Kredit": Decimal("100.0"),
        },
    ]

    insert_voucher_and_entries(db_path, "2025", "1/25", entries)

    rows = get_voucher_entries(db_path, "2025", "1/25")
    assert len(rows) == 2
    assert rows[0]["selite"] == "Eka"
    assert rows[0]["debet"] == 100.0
