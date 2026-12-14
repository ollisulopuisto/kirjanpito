import csv
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from paths import normalize_path, project_root
from rebuild_accounting import format_amount, main, parse_date, parse_datetime

source_root = project_root()
source_year_dir = os.path.join(source_root, "2025")
raw_journal_path = normalize_path(os.path.join(source_year_dir, "päiväkirja.csv"))
has_raw_data = os.path.exists(raw_journal_path)


def make_sandbox():
    """Kopioi tilikauden 2025 lähdeaineiston väliaikaishakemistoon.

    Testit ajoivat aiemmin main("2025"):n suoraan oikeaan hakemistoon, jolloin
    jokainen pytest-ajo rakensi lukitun ja jo ilmoitetun tilikauden uudelleen
    ja ylikirjoitti sen raportit. Rakennus tehdään nyt kopiossa, joten oikea
    aineisto ei muutu ajon aikana.
    """
    tmp = tempfile.mkdtemp(prefix="kirjanpito-test-")
    shutil.copytree(
        source_year_dir, os.path.join(tmp, "2025"), symlinks=True, dirs_exist_ok=True
    )
    for name in ("tilikartta.csv", "rebuild_config.json"):
        src = os.path.join(source_root, name)
        if os.path.exists(src):
            shutil.copy(src, os.path.join(tmp, name))

    # Lukko ei kuulu hiekkalaatikkoon: testin pitää saada rakentaa vapaasti,
    # ja lukituksen noudattamista testataan erikseen tests/test_locking.py:ssä.
    lock_file = os.path.join(tmp, "2025", "locked")
    if os.path.exists(lock_file):
        os.remove(lock_file)
    return tmp


class TestAccountingInvariants(unittest.TestCase):
    def setUp(self):
        self.sandbox = None
        self._root_patch = None

    def use_sandbox(self):
        """Ottaa käyttöön kertakäyttöisen kopion tilikaudesta 2025.

        Kutsutaan vain testeistä, jotka oikeasti ajavat rakennuksen: kopio on
        kymmeniä megatavuja, eikä sitä kannata tehdä puhtaille yksikkötesteille.
        """
        self.sandbox = make_sandbox()
        year_dir = os.path.join(self.sandbox, "2025")
        self.journal_path = normalize_path(
            os.path.join(year_dir, "päiväkirja_cleaned.csv")
        )
        self.ledger_path = normalize_path(
            os.path.join(year_dir, "pääkirja_cleaned.csv")
        )
        self._root_patch = patch("rebuild_accounting.root_dir", self.sandbox)
        self._root_patch.start()

    def tearDown(self):
        if self._root_patch is not None:
            self._root_patch.stop()
        if self.sandbox is not None:
            shutil.rmtree(self.sandbox, ignore_errors=True)

    def test_parse_date(self):
        self.assertEqual(str(parse_date("10.09.2025")), "2025-09-10")
        self.assertEqual(str(parse_date("10-09-2025")), "2025-09-10")
        self.assertEqual(str(parse_date("2025-09-10")), "2025-09-10")
        with self.assertRaises(ValueError):
            parse_date("invalid-date")

    def test_parse_datetime(self):
        self.assertEqual(
            str(parse_datetime("10-09-2025 15:57:44.962")), "2025-09-10 15:57:44.962000"
        )
        self.assertEqual(
            str(parse_datetime("10-09-2025 15:57:44")), "2025-09-10 15:57:44"
        )
        self.assertEqual(
            str(parse_datetime("2025-09-10 15:57:44.123456")),
            "2025-09-10 15:57:44.123456",
        )
        self.assertEqual(
            str(parse_datetime("2025-09-10 15:57:44")), "2025-09-10 15:57:44"
        )
        self.assertEqual(str(parse_datetime("10.09.2025")), "2025-09-10 00:00:00")
        self.assertEqual(str(parse_datetime("10-09-2025")), "2025-09-10 00:00:00")
        self.assertEqual(str(parse_datetime("2025-09-10")), "2025-09-10 00:00:00")
        with self.assertRaises(ValueError):
            parse_datetime("invalid-datetime")

    def test_format_amount(self):
        self.assertEqual(format_amount(123.45), "123,45")
        self.assertEqual(format_amount(0.0), "")
        self.assertEqual(format_amount(-50.0), "-50,00")

    @unittest.skipIf(not has_raw_data, "Private 2025 raw data not present")
    def test_rebuild_execution_and_invariants(self):
        self.use_sandbox()

        # Run the full rebuild to generate clean CSV files
        main("2025")

        # Verify clean journal file exists
        self.assertTrue(os.path.exists(self.journal_path))
        self.assertTrue(os.path.exists(self.ledger_path))

        # Check Daybook (Päiväkirja) Invariants: Total Debet must equal Total Kredit
        total_debit = 0.0
        total_credit = 0.0

        with open(self.journal_path, mode="r", encoding="utf-8") as f:
            reader = csv.DictReader(f, delimiter=";")
            for row in reader:
                deb_str = row["Debet €"].replace(",", ".").replace(" ", "")
                kred_str = row["Kredit €"].replace(",", ".").replace(" ", "")
                total_debit += float(deb_str) if deb_str else 0.0
                total_credit += float(kred_str) if kred_str else 0.0

        # Assets = Liabilities + Equity check
        # Total debits must equal total credits in daybook
        self.assertAlmostEqual(total_debit, total_credit, places=2)
        print(
            f"\n[Test] Journal Balances Verified: Debet={total_debit:.2f} €, Kredit={total_credit:.2f} €"
        )

        # Check Ledger (Pääkirja) Balances and Reconciliations
        ledger_balances = {}
        with open(self.ledger_path, mode="r", encoding="utf-8") as f:
            reader = csv.DictReader(f, delimiter=";")
            for row in reader:
                acc_num = row["Tilin numero"]
                saldo_str = row["Saldo €"].replace(",", ".").replace(" ", "")
                ledger_balances[acc_num] = float(saldo_str) if saldo_str else 0.0

        # 1. Bank reconciliations (match running balance from statements)
        # Checking EUR (1910) bank statement final balance: 216.78 EUR
        self.assertAlmostEqual(ledger_balances.get("1910", 0.0), 216.78, places=2)
        # ALV savings (1911) bank statement final balance: 5063.07 EUR
        self.assertAlmostEqual(ledger_balances.get("1911", 0.0), 5063.07, places=2)
        # Bonus savings (1912) bank statement final balance: 0.00 EUR
        self.assertAlmostEqual(ledger_balances.get("1912", 0.0), 0.00, places=2)
        # USD account (1984) final balance in EUR should be 0.00
        self.assertAlmostEqual(ledger_balances.get("1984", 0.0), 0.00, places=2)

        print("[Test] All Bank accounts reconciled successfully!")

        # 2. Balance Sheet Assets vs Equity + Liabilities reconciliation
        assets = 0.0
        liabilities_equity = 0.0

        # Calculate Tilikauden tulos (Profit/Loss) to verify Tase
        revenue = 0.0
        expenses = 0.0
        financial = 0.0

        # Calculate from ledger accounts
        for acc_num, bal in ledger_balances.items():
            if acc_num.startswith("1"):
                assets += bal
            elif acc_num.startswith("2"):
                liabilities_equity += bal
            elif acc_num.startswith("3"):
                revenue += bal
            elif (
                acc_num.startswith(("4", "5", "6", "7", "8"))
            ):
                expenses += bal
            elif acc_num.startswith("9"):
                financial += bal

        net_profit = revenue - expenses + financial
        total_vastattavaa = liabilities_equity + net_profit

        self.assertAlmostEqual(assets, total_vastattavaa, places=2)
        print(
            f"[Test] Balance Sheet Verified: Vastaavaa (Assets)={assets:.2f} €, Vastattavaa (Equity & Liabilities)={total_vastattavaa:.2f} €"
        )

    @unittest.skipIf(not has_raw_data, "Private 2025 raw data not present")
    def test_no_entries_dated_outside_the_fiscal_year(self):
        """Tositteita ei saa päätyä väärälle tilikaudelle.

        Kertaluonteiset lisätositteet lisättiin aiemmin ilman
        vuositarkistusta jokaiseen rakennettavaan tilikauteen.
        """
        self.use_sandbox()
        main("2025", finalize=True)

        offenders = []
        with open(self.ledger_path, mode="r", encoding="utf-8") as f:
            reader = csv.DictReader(f, delimiter=";")
            for row in reader:
                pvm = (row.get("Pvm") or "").strip()
                if pvm and not pvm.endswith("2025"):
                    offenders.append(
                        f"{row.get('Tosite')} {pvm} tili {row.get('Tilin numero')}"
                    )

        self.assertEqual(
            offenders, [], f"vientejä tilikauden 2025 ulkopuolelta: {offenders}"
        )

    @unittest.skipIf(not has_raw_data, "Private 2025 raw data not present")
    def test_finalize_execution_and_invariants(self):
        self.use_sandbox()

        # Run with finalize=True
        main("2025", finalize=True)

        # Verify clean files exist
        self.assertTrue(os.path.exists(self.journal_path))
        self.assertTrue(os.path.exists(self.ledger_path))

        # Check Daybook: Total Debet must equal Total Kredit
        total_debit = 0.0
        total_credit = 0.0
        tositteet = []

        with open(self.journal_path, mode="r", encoding="utf-8") as f:
            reader = csv.DictReader(f, delimiter=";")
            for row in reader:
                deb_str = row["Debet €"].replace(",", ".").replace(" ", "")
                kred_str = row["Kredit €"].replace(",", ".").replace(" ", "")
                total_debit += float(deb_str) if deb_str else 0.0
                total_credit += float(kred_str) if kred_str else 0.0
                tositteet.append(row["Tosite"])

        # Total debits must equal total credits in daybook
        self.assertAlmostEqual(total_debit, total_credit, places=2)

        # Check that vouchers are sequentially numbered (e.g., "1/25", "2/25", "3/25"...)
        unique_tositteet = []
        seen = set()
        for t in tositteet:
            if t not in seen:
                seen.add(t)
                unique_tositteet.append(t)

        # Each voucher name should look like f"{index}/25"
        for idx, t in enumerate(unique_tositteet, start=1):
            self.assertEqual(t, f"{idx}/25")


if __name__ == "__main__":
    unittest.main()
