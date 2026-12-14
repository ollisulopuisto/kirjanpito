"""diagnostics.py: pääkirjan bugitarkistukset (vain lukeva skripti)."""

import os
import sys
from decimal import Decimal

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import diagnostics

HEADER = "Tilin numero;Tilin nimi;Pvm;Tosite;Selite;Debet €;Kredit €\n"


def _write_ledger(tmp_path, rows):
    path = tmp_path / "pääkirja.csv"
    path.write_text(HEADER + "".join(rows), encoding="utf-8")
    return str(path)


def _row(num, name, pvm, tosite, selite, debet="", kredit=""):
    return f"{num};{name};{pvm};{tosite};{selite};{debet};{kredit}\n"


def _balanced_rows():
    return [
        _row("1910", "Pankki", "15.01.2025", "T1/25", "Myynti", "100,00"),
        _row("3000", "Myynti", "15.01.2025", "T1/25", "Myynti", "", "100,00"),
        _row("7660", "Toimistokulut", "20.01.2025", "T2/25", "Osto", "25,00"),
        _row("1910", "Pankki", "20.01.2025", "T2/25", "Osto", "", "25,00"),
    ]


def _run_main(monkeypatch, capsys, argv):
    monkeypatch.setattr(sys, "argv", argv)
    diagnostics.main()
    return capsys.readouterr().out


# ---- parse_amount ----

def test_parse_amount_comma_decimal():
    assert diagnostics.parse_amount("1 234,56")[0] == Decimal("1234.56")


def test_parse_amount_flags_digit_separating_whitespace():
    _, suspicious = diagnostics.parse_amount("1 234,56")
    assert suspicious


def test_parse_amount_flags_non_breaking_space():
    _, suspicious = diagnostics.parse_amount("1\xa0234,56")
    assert suspicious


def test_parse_amount_plain_value_is_not_suspicious():
    amount, suspicious = diagnostics.parse_amount("12,50")
    assert amount == Decimal("12.50")
    assert not suspicious


def test_parse_amount_empty_is_zero():
    assert diagnostics.parse_amount("")[0] == Decimal("0.00")


def test_parse_amount_invalid_is_none():
    assert diagnostics.parse_amount("ei numero")[0] is None


# ---- load ----

def test_load_skips_non_numeric_accounts(tmp_path):
    path = _write_ledger(
        tmp_path, _balanced_rows() + [_row("YHTEENSÄ", "", "", "", "", "1", "1")]
    )

    rows, problems = diagnostics.load(path)

    assert len(rows) == 4
    assert problems == []
    assert all(isinstance(r["num"], int) for r in rows)


def test_load_collects_unparseable_amounts(tmp_path):
    path = _write_ledger(
        tmp_path, [_row("1910", "Pankki", "15.01.2025", "T1/25", "Rikki", "abc")]
    )

    rows, problems = diagnostics.load(path)

    assert rows == []
    assert len(problems) == 1


def test_load_exits_on_unknown_columns(tmp_path):
    path = tmp_path / "pääkirja.csv"
    path.write_text("A;B;C\n1;2;3\n", encoding="utf-8")

    with pytest.raises(SystemExit):
        diagnostics.load(str(path))


# ---- main ----

def test_main_balanced_ledger_finds_nothing(tmp_path, monkeypatch, capsys):
    path = _write_ledger(tmp_path, _balanced_rows())

    out = _run_main(monkeypatch, capsys, ["diagnostics.py", path])

    assert "jokainen tosite tasapainossa" in out
    assert "Yksikään tunnetuista bugeista ei osu tähän aineistoon." in out


def test_main_flags_unbalanced_voucher(tmp_path, monkeypatch, capsys):
    rows = _balanced_rows() + [
        _row("1910", "Pankki", "22.01.2025", "T3/25", "Kulu", "50,00"),
    ]
    path = _write_ledger(tmp_path, rows)

    out = _run_main(monkeypatch, capsys, ["diagnostics.py", path])

    assert "epätasapainoista tositetta" in out
    assert "T3/25" in out


def test_main_flags_income_tax_accounts(tmp_path, monkeypatch, capsys):
    rows = _balanced_rows() + [
        _row("9950", "Tuloverot", "31.12.2025", "T9/25", "Verot", "10,00"),
        _row("1910", "Pankki", "31.12.2025", "T9/25", "Verot", "", "10,00"),
    ]
    path = _write_ledger(tmp_path, rows)

    out = _run_main(monkeypatch, capsys, ["diagnostics.py", path])

    assert "TULOVEROT 9900-9999" in out
    assert "9950" in out


def test_main_flags_suspicious_whitespace(tmp_path, monkeypatch, capsys):
    rows = [
        _row("1910", "Pankki", "15.01.2025", "T1/25", "Myynti", "1 000,00"),
        _row("3000", "Myynti", "15.01.2025", "T1/25", "Myynti", "", "1000,00"),
    ]
    path = _write_ledger(tmp_path, rows)

    out = _run_main(monkeypatch, capsys, ["diagnostics.py", path])

    assert "epäilyttävällä välilyönnillä" in out


def test_main_flags_negative_amounts(tmp_path, monkeypatch, capsys):
    rows = [
        _row("1910", "Pankki", "15.01.2025", "T1/25", "Tasaus", "-5,00"),
        _row("3000", "Myynti", "15.01.2025", "T1/25", "Tasaus", "", "-5,00"),
    ]
    path = _write_ledger(tmp_path, rows)

    out = _run_main(monkeypatch, capsys, ["diagnostics.py", path])

    assert "negatiivista debet/kredit-arvoa" in out


def test_main_year_check_flags_out_of_period_dates(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("fiscal_year.load_periods", list)
    rows = _balanced_rows() + [
        _row("1910", "Pankki", "15.01.2030", "T8/25", "Tuleva", "1,00"),
        _row("3000", "Myynti", "15.01.2030", "T8/25", "Tuleva", "", "1,00"),
    ]
    path = _write_ledger(tmp_path, rows)

    out = _run_main(monkeypatch, capsys, ["diagnostics.py", path, "--year", "2025"])

    assert "ulkopuolelta" in out
    assert "T8/25" in out


def test_main_exits_on_empty_ledger(tmp_path, monkeypatch):
    path = tmp_path / "pääkirja.csv"
    path.write_text(HEADER, encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["diagnostics.py", str(path)])

    with pytest.raises(SystemExit):
        diagnostics.main()
