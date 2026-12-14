import csv

import pytest

from csv_safety import is_marked
from migrate_legacy_csv import main, migrate_file
from parsers import parse_wise

HEADER = (
    '"TransferWise ID",Date,"Date Time",Amount,Currency,Description,"Payment Reference",'
    '"Running Balance","Exchange From","Exchange To","Exchange Rate","Payer Name","Payee Name",'
    '"Payee Account Number",Merchant,"Card Last Four Digits","Card Holder Full Name",Attachment,'
    'Note,"Total fees","Exchange To Amount","Transaction Type","Transaction Details Type"'
)
ROW = (
    "'=TX-1,31-12-2025,\"31-12-2025 20:09:08.357\",100.00,EUR,'=Invoice,'+REF,216.78,,,,"
    "'O'Payer,'-Payee,,'=Shop,9010,MATTI,,,0.00,,CREDIT,DEPOSIT"
)


def _legacy(tmp_path, name="statement_1_EUR_2025-01-01_2025-12-31.csv"):
    p = tmp_path / name
    p.write_text(HEADER + "\n" + ROW + "\n", encoding="utf-8")
    return p


def test_legacy_export_without_marker_keeps_apostrophes_when_read(tmp_path):
    # The red state: before migration a legacy export reads back altered.
    with open(_legacy(tmp_path), encoding="utf-8") as f:
        tx = parse_wise(f)[0]
    assert tx.id == "'=TX-1" and tx.description == "'=Invoice"


def test_migration_marks_and_keeps_a_backup(tmp_path):
    p = _legacy(tmp_path)
    original = p.read_text(encoding="utf-8")
    assert migrate_file(str(p)) == "migrated"
    assert (tmp_path / (p.name + ".bak")).read_text(encoding="utf-8") == original
    with open(p, encoding="utf-8", newline="") as f:
        assert is_marked(next(csv.reader(f)))
    with open(p, encoding="utf-8") as f:
        tx = parse_wise(f)[0]
    assert tx.id == "=TX-1"
    assert tx.description == "=Invoice"
    # On disk the cells stay escaped: the marker tells readers to unescape.
    assert "'=TX-1" in p.read_text(encoding="utf-8")
    assert tx.reference == "+REF"
    assert tx.payee_name == "-Payee"
    assert tx.merchant == "=Shop"


def test_migration_is_idempotent_and_refuses_marked_files(tmp_path):
    p = _legacy(tmp_path)
    assert migrate_file(str(p)) == "migrated"
    once = p.read_text(encoding="utf-8")
    assert migrate_file(str(p)) == "already-marked"
    assert p.read_text(encoding="utf-8") == once


def test_existing_backup_blocks_migration(tmp_path):
    p = _legacy(tmp_path)
    (tmp_path / (p.name + ".bak")).write_text("x")
    with pytest.raises(FileExistsError):
        migrate_file(str(p))
    assert p.read_text(encoding="utf-8").startswith('"TransferWise ID"')


def test_directory_mode_only_touches_generated_file_names(tmp_path):
    stmt = _legacy(tmp_path)
    other = tmp_path / "bank_download.csv"
    other.write_text(HEADER + "\n" + ROW + "\n", encoding="utf-8")
    ledger = tmp_path / "pääkirja_cleaned.csv"
    ledger.write_text(
        "Tilin numero;Tilin nimi;Pvm;Tosite;Selite;Debet €;Kredit €;Saldo €\r\n"
        "1910;Pankki;01.01.2025;'=T1;'=Osto;5,00;0,00;5,00\r\n",
        encoding="utf-8",
    )
    assert main(["--migrate-legacy", str(tmp_path)]) == 0
    assert (tmp_path / (stmt.name + ".bak")).exists()
    assert not (tmp_path / "bank_download.csv.bak").exists()
    assert other.read_text(encoding="utf-8").startswith('"TransferWise ID"')
    rows = list(csv.reader(ledger.open(encoding="utf-8", newline=""), delimiter=";"))
    assert rows[0][-1] == "Kirjanpito Escaped"
    assert rows[1][3] == "'=T1" and rows[1][4] == "'=Osto" and rows[1][-1] == "v1"


def test_migration_never_writes_an_executable_formula(tmp_path):
    p = tmp_path / "statement_2_EUR_2025-01-01_2025-12-31.csv"
    payload = "'=cmd|'/c calc'!A1"
    p.write_text(
        HEADER + "\n" + ROW.replace("'=Invoice", '"' + payload + '"') + "\n",
        encoding="utf-8",
    )
    migrate_file(str(p))
    with open(p, encoding="utf-8", newline="") as f:
        cells = [c for row in csv.reader(f) for c in row]
    assert payload in cells
    assert not any(c.startswith("=") for c in cells)
    with open(p, encoding="utf-8") as f:
        assert parse_wise(f)[0].description == "=cmd|'/c calc'!A1"


def test_migration_preserves_blank_rows_and_ignores_reports(tmp_path):
    p = tmp_path / "päiväkirja_cleaned.csv"
    p.write_text(
        "Pvm;Tosite;Tili;Selite;Debet €;Kredit €\r\n"
        "01.01.2025;T1;4000 X;'+Osto;1,00;0,00\r\n"
        "\r\n"
        "02.01.2025;T2;4000 X;Y;2,00;0,00\r\n",
        encoding="utf-8",
    )
    report = tmp_path / "tuloslaskelma_cleaned.csv"
    report.write_text("Tuloslaskelma\r\n\r\nLiikevaihto;1 000,00\r\n", encoding="utf-8")
    assert main(["--migrate-legacy", str(tmp_path)]) == 0
    lines = p.read_bytes().decode("utf-8").split("\r\n")
    assert lines[2] == ""  # the separator row survives
    assert lines[1].endswith(";v1") and lines[3].endswith(";v1")
    assert report.read_bytes().decode("utf-8").startswith("Tuloslaskelma\r\n\r\n")
    assert not (tmp_path / "tuloslaskelma_cleaned.csv.bak").exists()


def test_journal_migration_marks_only_rows_that_look_escaped(tmp_path):
    from invoice_booking import JOURNAL_FIELDS  # noqa: F401
    from migrate_legacy_csv import migrate_journal
    from rebuild_accounting import read_prior_journal

    j = tmp_path / "päiväkirja.csv"
    j.write_text(
        "Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n"
        "01.01.2026;OL1/26;8380 Palvelut;'=Acme - lasku 123;5,00;\n"
        "02.01.2026;ML2/26;1910 Pankki;'Vendor literal;6,00;\n"
        '03.01.2026;ML3/26;1910 Pankki;"rivi yksi\nrivi kaksi";7,00;\n',
        encoding="utf-8",
    )
    # Red state: before migration the escaped row reads back with its apostrophe.
    assert read_prior_journal(str(j))[0]["Selite"] == "'=Acme - lasku 123"
    assert migrate_journal(str(j)) == "migrated"
    assert (tmp_path / "päiväkirja.csv.bak").exists()
    rows = read_prior_journal(str(j))
    assert rows[0]["Selite"] == "=Acme - lasku 123"
    assert rows[1]["Selite"] == "'Vendor literal"  # genuine apostrophe stays
    assert rows[2]["Selite"] == "rivi yksi\nrivi kaksi"
    assert [r["Kirjanpito Escaped"] for r in rows] == ["v1", "", ""]
    # On disk the cell is still escaped.
    assert "'=Acme - lasku 123" in j.read_text(encoding="utf-8")


def test_journal_migration_is_idempotent_and_keeps_appended_rows(tmp_path):
    from migrate_legacy_csv import migrate_journal

    j = tmp_path / "päiväkirja.csv"
    j.write_text(
        "Pvm;Tosite;Tili;Selite;Debet €;Kredit €;Kirjanpito Escaped\n"
        "01.01.2026;OL1/26;8380 Palvelut;'=Acme;5,00;;v1\n"
        "02.01.2026;ML2/26;1910 Pankki;'+vanha;6,00;;\n",
        encoding="utf-8",
    )
    assert migrate_journal(str(j)) == "migrated"  # marks the second row
    once = j.read_text(encoding="utf-8")
    (tmp_path / "päiväkirja.csv.bak").unlink()
    assert migrate_journal(str(j)) == "unchanged"
    assert j.read_text(encoding="utf-8") == once
    assert not (tmp_path / "päiväkirja.csv.bak").exists()
    assert once.count(";v1") == 2


def _six_column_journal(tmp_path):
    j = tmp_path / "päiväkirja.csv"
    j.write_text(
        "Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n"
        "01.01.2026;OL1/26;8380 Palvelut;'=Acme - lasku 123;5,00;\n",
        encoding="utf-8",
    )
    return j


def _append_a_voucher(journal):
    import datetime
    from decimal import Decimal

    import invoice_booking as ib
    from tests.test_csv_safety import CONFIG, IncomingInvoice

    invoice = IncomingInvoice(
        supplier_name="Uusi Oy",
        invoice_number="999",
        invoice_date=datetime.date(2026, 6, 30),
        total_amount=Decimal("10.00"),
    )
    proposal = ib.propose_voucher(
        invoice, CONFIG, year="2026", tosite="OL2/26", journal_path=str(journal)
    )
    proposal.set_expense_account("8560 Rahaliikenteen kulut", vat_rate=0.0)
    ib.append_voucher(str(journal), proposal)


def test_journal_migration_reuses_the_backup_append_voucher_made(tmp_path):
    from migrate_legacy_csv import migrate_journal
    from rebuild_accounting import read_prior_journal

    j = _six_column_journal(tmp_path)
    original = j.read_text(encoding="utf-8")
    _append_a_voucher(j)  # adds the marker column and writes the .bak
    bak = tmp_path / "päiväkirja.csv.bak"
    assert bak.read_text(encoding="utf-8") == original
    # The old escaped row is still unmarked, so it reads back with its apostrophe.
    assert read_prior_journal(str(j))[0]["Selite"] == "'=Acme - lasku 123"
    assert migrate_journal(str(j)) == "migrated"
    assert read_prior_journal(str(j))[0]["Selite"] == "=Acme - lasku 123"
    assert bak.read_text(encoding="utf-8") == original  # the original is kept


def test_journal_migration_still_refuses_an_unrelated_backup(tmp_path):
    from migrate_legacy_csv import migrate_journal

    j = _six_column_journal(tmp_path)
    _append_a_voucher(j)
    bak = tmp_path / "päiväkirja.csv.bak"
    bak.write_text("jokin muu varmuuskopio\n", encoding="utf-8")
    before = j.read_text(encoding="utf-8")
    with pytest.raises(FileExistsError):
        migrate_journal(str(j))
    assert bak.read_text(encoding="utf-8") == "jokin muu varmuuskopio\n"
    assert j.read_text(encoding="utf-8") == before
