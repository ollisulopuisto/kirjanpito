"""CSV-solujen suojaus kaavatulkinnalta.

Selite tulee laskun lähettäjältä ja päätyy sellaisenaan päiväkirjaan, jonka
tilintarkastaja avaa Excelissä. Merkillä = alkava solu on siellä kaava, ei
teksti, joten nimi voi olla suoritettava komento.
"""

import datetime
import os
import sys
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import invoice_booking as ib
from csv_safety import escape_cell, escape_row, unescape_cell, unescape_row
from models import IncomingInvoice

CONFIG = {
    "outgoing_rules": [],
    "default_outgoing_account": "8560 Rahaliikenteen kulut",
    "vat_rates": {"after_2024_09_01": {"standard": 0.255, "none": 0.0}},
}


def test_formula_prefixes_are_neutralised():
    for value in ("=1+1", "+SUM(A1)", "@SUM(A1)", "=cmd|' /c calc'!A1", "-2+3*A1"):
        assert escape_cell(value).startswith("'")


def test_formula_prefixes_with_leading_whitespace_are_neutralised():
    """Välilyönnit alussa eivät saa ohittaa suojausta, koska Excel sivuuttaa ne."""
    for value in (
        "   =1+1",
        "  +SUM(A1)",
        " \t@SUM(A1)",
        "   =cmd|' /c calc'!A1",
        "  -2+3*A1",
        "\xa0=1+1",
        "\xa0@SUM(A1)",
        "\x0b=cmd",
        "\x0c+SUM(A1)",
        " \xa0 =cmd",
        "\u2000=1+1",
        "\u2002=SUM(A1)",
        "\u2003@cmd",
        "\u2009=cmd",
        "\u202f-2+3*A1",
        "\u3000=1+1",
        "\u1680=1+1",
        "\u205f+calc",
        "\ufeff=1+1",
        "\ufeff@SUM(A1)",
        "\u200b=cmd",
        "\u200c+SUM(A1)",
        "\u200d-2+3*A1",
        "\u2060=1+1",
        " \ufeff =1+1",
        "\u200b \ufeff =cmd",
    ):
        assert escape_cell(value).startswith("'")


def test_ordinary_text_is_untouched():
    assert escape_cell("Maventa Oy") == "Maventa Oy"
    assert escape_cell("Lasku 12345") == "Lasku 12345"


def test_negative_amounts_stay_numbers():
    """Rahamäärä alkaa miinuksella eikä sitä saa muuttaa tekstiksi."""
    assert escape_cell("-12,50") == "-12,50"
    assert escape_cell("\xa0-12,50") == "\xa0-12,50"
    assert escape_cell("-1 234,56") == "-1 234,56"
    assert escape_cell("+358 40 1234567") == "+358 40 1234567"


def test_control_characters_are_neutralised():
    assert escape_cell("\tsarkain").startswith("'")


def test_non_strings_pass_through():
    assert escape_cell(None) is None
    assert escape_cell(Decimal("1.5")) == Decimal("1.5")
    assert escape_row(["=A1", "teksti"]) == ["'=A1", "teksti"]


def test_journal_row_is_written_escaped(tmp_path):
    """Kirjattu lasku ei saa viedä kaavaa päiväkirjaan."""
    invoice = IncomingInvoice(
        supplier_name="=cmd|' /c calc'!A1",
        invoice_number="12345",
        invoice_date=datetime.date(2026, 6, 30),
        total_amount=Decimal("10.00"),
    )
    journal = tmp_path / "päiväkirja.csv"
    proposal = ib.propose_voucher(
        invoice, CONFIG, year="2026", tosite="OL1/26", journal_path=str(journal)
    )
    proposal.set_expense_account("8560 Rahaliikenteen kulut", vat_rate=0.0)
    ib.append_voucher(str(journal), proposal)

    written = journal.read_text(encoding="utf-8")
    assert "'=cmd" in written
    assert ";=cmd" not in written


def test_unescape_cell_restores_escaped_values():
    assert unescape_cell("'-ABC") == "-ABC"
    assert unescape_cell("'=Invoice") == "=Invoice"
    assert unescape_cell("'+SUM(A1)") == "+SUM(A1)"
    assert unescape_cell("'@attacker") == "@attacker"
    assert unescape_cell("' =123") == " =123"
    assert unescape_cell("'\xa0=123") == "\xa0=123"
    assert unescape_cell("'\ufeff=cmd") == "\ufeff=cmd"
    assert unescape_cell("'\tcmd") == "\tcmd"


def test_unescape_cell_preserves_genuine_apostrophes():
    assert unescape_cell("'O'Reilly") == "'O'Reilly"
    assert unescape_cell("'Hello") == "'Hello"
    assert unescape_cell("'-12,50") == "'-12,50"


def test_unescape_cell_passthrough():
    assert unescape_cell("Maventa Oy") == "Maventa Oy"
    assert unescape_cell(None) is None
    assert unescape_cell(Decimal("1.5")) == Decimal("1.5")
    assert unescape_row(["'=A1", "teksti"]) == ["=A1", "teksti"]


def test_pipe_prefix_is_neutralised():
    """|-alkuinen solu: putki on DDE-komennon osa, eikä sitä saa jättää
    suojaamatta vaikka se ei yksinään ole kaavan alku."""
    for value in ("|cmd", "| /c calc", "|=SUM(A1)"):
        assert escape_cell(value).startswith("'")


def test_pipe_prefix_with_leading_whitespace_is_neutralised():
    for value in ("  |cmd", "\xa0|cmd", "\ufeff|cmd"):
        assert escape_cell(value).startswith("'")


def test_pipe_inside_text_is_untouched():
    assert escape_cell("putki | erotin") == "putki | erotin"
    assert escape_cell("Oy | Ab") == "Oy | Ab"


def test_unescape_cell_restores_pipe_escaped_values():
    assert unescape_cell("'|cmd") == "|cmd"
    assert unescape_cell("' |cmd") == " |cmd"


def test_escape_unescape_round_trip_is_unambiguous():
    """Jokaisen arvon pitää palata täsmälleen ennalleen, myös aito '|ref
    (heittomerkki + putki), joka ei saa sulautua suojattuun |ref-arvoon."""
    values = [
        "|ref", "'|ref", "''|ref", "=SUM(A1)", "'=SUM(A1)", "''=SUM(A1)",
        "+1 vendor", "'+1 vendor", "@user", "'@user", "\t x", "'\t x",
        "O'Connor", "'Vendor", "''Vendor", "'", "''", "-12,50", "'-12,50",
        "plain", "", "|", "'|", " |ref", "' |ref",
    ]
    for v in values:
        assert unescape_cell(escape_cell(v)) == v, repr(v)


def test_pipe_ids_with_and_without_apostrophe_stay_distinct():
    a, b = "|ref", "'|ref"
    assert escape_cell(a) != escape_cell(b)
    assert unescape_cell(escape_cell(a)) == a
    assert unescape_cell(escape_cell(b)) == b


def test_escaped_output_is_never_formula_risky():
    for v in ["|ref", "'|ref", "=1+1", "'=1+1"]:
        out = escape_cell(v)
        assert out[0] == "'", repr(v)


def test_marker_column_gates_unescaping():
    from csv_safety import MARKER_COLUMN, is_marked, unescape_if_marked

    assert is_marked(["A", MARKER_COLUMN])
    assert not is_marked(["A", "B"])
    assert not is_marked(None)
    assert unescape_if_marked("'=x", True) == "=x"
    assert unescape_if_marked("'=x", False) == "'=x"


def test_rebuild_accounting_unescapes_journal_and_ledger_csv_boundaries(tmp_path):
    """Test that rebuild_accounting unescapes formula-escaped cells at CSV ingestion boundaries."""
    import csv
    import shutil
    from unittest.mock import patch

    from paths import project_root
    from rebuild_accounting import main

    y25 = tmp_path / "2025"
    y25.mkdir()
    shutil.copy(os.path.join(project_root(), "tilikartta.csv"), os.path.join(tmp_path, "tilikartta.csv"))

    daybook = y25 / "päiväkirja.csv"
    with open(daybook, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["Pvm", "Tosite", "Tili", "Selite", "Debet €", "Kredit €", "Kirjanpito Escaped"])
        w.writerow(["01.01.2025", "'=T100/25", "1201 Kalusto", "'+Osto", "100,00", "0,00", "v1"])
        w.writerow(["01.01.2025", "'=T100/25", "2871 Ostovelat", "'=Selite", "0,00", "100,00", "v1"])

    with patch("rebuild_accounting.root_dir", str(tmp_path)):
        main(year="2025", finalize=False)

    cleaned_daybook = y25 / "päiväkirja_cleaned.csv"
    assert cleaned_daybook.exists()
    with open(cleaned_daybook, "r", encoding="utf-8") as f:
        reader = list(csv.DictReader(f, delimiter=";"))

    assert len(reader) == 2
    row1 = reader[0]
    # Check that Tosite was unescaped upon read (was '=T100/25, unescaped to =T100/25)
    assert unescape_cell(row1["Tosite"]) == "=T100/25"
    # Check that 1201 Kalusto was reclassified to 7680
    assert row1["Tili"].startswith("7680")
    # Check that Selite was unescaped to +Osto
    assert unescape_cell(row1["Selite"]) == "+Osto"


def _write(path, header, rows):
    import csv

    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(header)
        w.writerows(rows)


def test_prior_journal_unescapes_only_marked_files(tmp_path):
    from rebuild_accounting import read_prior_journal

    head = ["Pvm", "Tosite", "Tili", "Selite", "Debet €", "Kredit €"]
    row = ["01.01.2025", "T1", "4000 X", "'=Osto", "1,00", "0,00"]
    _write(tmp_path / "marked.csv", head + ["Kirjanpito Escaped"], [row + ["v1"]])
    _write(tmp_path / "plain.csv", head, [row])
    assert read_prior_journal(str(tmp_path / "marked.csv"))[0]["Selite"] == "=Osto"
    # Käsin tehty tiedosto: aito heittomerkki säilyy.
    assert read_prior_journal(str(tmp_path / "plain.csv"))[0]["Selite"] == "'=Osto"


def test_prior_ledger_unescapes_only_marked_files(tmp_path):
    from decimal import Decimal

    from rebuild_accounting import read_prior_ledger

    head = ["Tilin numero", "Tilin nimi", "Pvm", "Tosite", "Selite", "Debet €", "Kredit €", "Saldo €"]
    row = ["1910", "Pankki", "01.01.2025", "T1", "'=Osto", "5,00", "0,00", "5,00"]
    _write(tmp_path / "marked.csv", head + ["Kirjanpito Escaped"], [row + ["v1"]])
    _write(tmp_path / "plain.csv", head, [row])
    m = read_prior_ledger(str(tmp_path / "marked.csv"))[0]
    assert m["Selite"] == "=Osto" and m["Debet"] == Decimal("5.00")
    assert read_prior_ledger(str(tmp_path / "plain.csv"))[0]["Selite"] == "'=Osto"


def test_prior_ledger_missing_required_columns_raises(tmp_path):
    import pytest

    from rebuild_accounting import read_prior_ledger

    _write(
        tmp_path / "bad.csv",
        ["Tilin numero", "Tilin nimi", "Pvm", "Tosite", "Selite", "Saldo €"],
        [["1910", "Pankki", "01.01.2025", "T1", "x", "5,00"]],
    )
    with pytest.raises(ValueError, match="Debet €"):
        read_prior_ledger(str(tmp_path / "bad.csv"))


def test_prior_ledger_requires_the_balance_column(tmp_path):
    import pytest

    from rebuild_accounting import read_prior_ledger

    _write(
        tmp_path / "bad.csv",
        ["Tilin numero", "Tilin nimi", "Pvm", "Tosite", "Selite", "Debet €", "Kredit €"],
        [["1910", "Pankki", "01.01.2025", "T1", "x", "5,00", "0,00"]],
    )
    with pytest.raises(ValueError, match="Saldo €"):
        read_prior_ledger(str(tmp_path / "bad.csv"))
