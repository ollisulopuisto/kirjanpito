import os
import sqlite3
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from journal_order import date_key, entry_key


def init_db(db_path: str | None = None) -> None:
    if db_path is None:
        db_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "accounting.db"
        )

    conn = sqlite3.connect(db_path)
    try:
        with conn:
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS vouchers (
                    year TEXT,
                    tosite TEXT,
                    deleted INTEGER DEFAULT 0,
                    PRIMARY KEY (year, tosite)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS journal_entries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    year TEXT,
                    tosite TEXT,
                    pvm TEXT,
                    tili TEXT,
                    selite TEXT,
                    debet REAL,
                    kredit REAL,
                    FOREIGN KEY (year, tosite) REFERENCES vouchers(year, tosite) ON DELETE CASCADE
                )
                """
            )
            # Index on (year, tosite) eliminates table scans when querying voucher entries
            # or executing cascading deletes.
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_journal_entries_year_tosite
                ON journal_entries (year, tosite)
                """
            )
            cols = {
                r[1]
                for r in conn.execute("PRAGMA table_info(journal_entries)").fetchall()
            }
            if "kustannuspaikka" not in cols:
                conn.execute(
                    "ALTER TABLE journal_entries ADD COLUMN kustannuspaikka TEXT DEFAULT ''"
                )
    finally:
        conn.close()


def insert_voucher_and_entries(
    db_path: str, year: str, tosite: str, entries: list[dict[str, Any]]
) -> None:
    if db_path is None:
        db_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "accounting.db"
        )

    conn = sqlite3.connect(db_path)
    try:
        with conn:
            # Ensure voucher exists in vouchers
            conn.execute(
                "INSERT OR IGNORE INTO vouchers (year, tosite, deleted) VALUES (?, ?, 0)",
                (year, tosite),
            )
            # Delete old journal entries for this voucher
            conn.execute(
                "DELETE FROM journal_entries WHERE year = ? AND tosite = ?",
                (year, tosite),
            )
            # Insert new journal entries
            for entry in entries:
                debit = float(entry.get("Debet", 0.0))
                credit = float(entry.get("Kredit", 0.0))
                conn.execute(
                    """
                    INSERT INTO journal_entries (
                        year, tosite, pvm, tili, selite, debet, kredit, kustannuspaikka
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        year,
                        tosite,
                        entry.get("Pvm"),
                        entry.get("Tili"),
                        entry.get("Selite"),
                        debit,
                        credit,
                        entry.get("Kustannuspaikka", "") or "",
                    ),
                )
    finally:
        conn.close()


def get_active_journal_entries(db_path: str, year: str) -> list[dict[str, Any]]:
    if db_path is None:
        db_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "accounting.db"
        )

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT j.id, j.year, j.tosite, j.pvm, j.tili, j.selite, j.debet, j.kredit,
                   COALESCE(j.kustannuspaikka, '') AS kustannuspaikka
            FROM journal_entries j
            JOIN vouchers v ON j.year = v.year AND j.tosite = v.tosite
            WHERE v.year = ? AND v.deleted = 0
            """,
            (year,),
        )
        rows = [dict(row) for row in cursor.fetchall()]
        # Järjestys Pythonissa eikä SQL:ssä. pvm on tekstiä muodossa
        # pp.kk.vvvv, joten ORDER BY pvm lajitteli kuukauden päivän mukaan,
        # ja tämän funktion järjestyksessä lasketaan myös tilien juokseva
        # saldo. Ks. journal_order.
        rows.sort(key=lambda r: entry_key(r["pvm"], r["tosite"], r["id"]))
        for r in rows:
            del r["id"]
        return rows
    finally:
        conn.close()


def soft_delete_voucher(db_path: str, year: str, tosite: str) -> None:
    if db_path is None:
        db_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "accounting.db"
        )

    conn = sqlite3.connect(db_path)
    try:
        with conn:
            conn.execute(
                "INSERT OR IGNORE INTO vouchers (year, tosite, deleted) VALUES (?, ?, 0)",
                (year, tosite),
            )
            conn.execute(
                "UPDATE vouchers SET deleted = 1 WHERE year = ? AND tosite = ?",
                (year, tosite),
            )
    finally:
        conn.close()


def restore_voucher(db_path: str, year: str, tosite: str) -> None:
    if db_path is None:
        db_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "accounting.db"
        )

    conn = sqlite3.connect(db_path)
    try:
        with conn:
            conn.execute(
                "UPDATE vouchers SET deleted = 0 WHERE year = ? AND tosite = ?",
                (year, tosite),
            )
    finally:
        conn.close()


def get_deleted_vouchers(db_path: str, year: str) -> list[dict[str, Any]]:
    if db_path is None:
        db_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "accounting.db"
        )

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT year, tosite, deleted FROM vouchers WHERE year = ? AND deleted = 1 ORDER BY tosite",
            (year,),
        )
        rows = cursor.fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def get_active_ledger_entries(
    db_path: str, year: str, chart_of_accounts: dict[str, str]
) -> list[dict[str, Any]]:
    active_entries = get_active_journal_entries(db_path, year)

    by_account = {}
    for entry in active_entries:
        tili = entry["tili"]
        parts = tili.split()
        acc_num = parts[0] if parts else ""
        if not acc_num:
            continue
        by_account.setdefault(acc_num, []).append(entry)

    ledger_entries = []
    for acc_num in sorted(by_account.keys()):
        acc_name = chart_of_accounts.get(acc_num, "Tuntematon tili")
        rows = by_account[acc_num]

        balance = Decimal("0.00")
        for r in rows:
            deb_val = Decimal(str(r["debet"] or 0.0))
            kred_val = Decimal(str(r["kredit"] or 0.0))

            if (
                acc_num.startswith(("1", "7", "8", "4", "5", "6"))
            ):
                balance += deb_val - kred_val
            else:
                balance += kred_val - deb_val

            # Fast-path date parsing via date_key avoids expensive strptime regex
            # and ValueError unwinding on Finnish DD.MM.YYYY dates.
            dt = date_key(r["pvm"])
            if dt == date.max:
                dt = datetime.now().date()

            ledger_entries.append(
                {
                    "account_number": int(acc_num),
                    "account_name": acc_name,
                    "date": dt,
                    "voucher_id": r["tosite"],
                    "partner": None,
                    "description": r["selite"],
                    "debet": deb_val,
                    "credit": kred_val,
                    "balance": balance,
                }
            )

    return ledger_entries


def get_voucher_entries(db_path: str, year: str, tosite: str) -> list[dict[str, Any]]:
    if db_path is None:
        db_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "accounting.db"
        )

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT year, tosite, pvm, tili, selite, debet, kredit
            FROM journal_entries
            WHERE year = ? AND tosite = ?
            ORDER BY id
            """,
            (year, tosite),
        )
        return [dict(row) for row in cursor.fetchall()]
    finally:
        conn.close()
