"""Kaikki tuloslaskelmanäkymät käyttävät samoja tilivälejä kuin reports.py.

Tilit 9700-9899 (tilinpäätössiirrot) ja 9900- (tuloverot) olivat eri
näkymissä eri tavoin: kuukausitaulukko pudotti tuloverot, osa luki kaiken
9-alkuisen rahoitukseksi, ja veroilmoituksen tulos ohitti siirrot.
"""

import os
import sys
from decimal import Decimal
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from financial_statement import format_pl_table_text
from reports import calculate_pl_from_journal_rows

ENTRIES = [
    ("3000", "Myynti", "0,00", "10000,00"),
    ("4000", "Ostot", "1000,00", "0,00"),
    ("9220", "Korkotuotot", "0,00", "100,00"),
    ("9460", "Korkokulut", "400,00", "0,00"),
    ("9750", "Poistoeron muutos", "300,00", "0,00"),
    ("9900", "Ennakkoverot", "1000,00", "0,00"),
]
EXPECTED = Decimal("7400.00")  # 10000-1000+100-400-300-1000 = 7400


def ledger_rows():
    return [
        {"Tilin numero": n, "Tilin nimi": name, "Debet €": d, "Kredit €": k,
         "Saldo €": "0,00", "Pvm": "01.06.2026", "Tosite": "T1/26"}
        for n, name, d, k in ENTRIES
    ]


def test_reports_result():
    rows = [
        {"Tili": f"{n} {name}", "Debet €": d, "Kredit €": k}
        for n, name, d, k in ENTRIES
    ]
    assert calculate_pl_from_journal_rows(rows)["tulos"] == EXPECTED


def test_financial_statement_splits_ranges_and_total_matches():
    text = format_pl_table_text(ledger_rows(), {})
    assert "TILINPÄÄTÖSSIIRROT:" in text
    assert "TULOVEROT:" in text
    assert "RAHOITUSTUOTOT JA -KULUT:" in text
    last = [ln for ln in text.splitlines() if ln.strip().startswith("TILIKAUDEN TULOS")][-1]
    digits = last.split(":")[1].replace("€", "").replace("\xa0", "").replace(" ", "").replace(",", ".")
    assert Decimal(digits) == EXPECTED


def test_tax_report_includes_tilinpaatossiirrot():
    from tax_report import calculate_tax_report

    rows = [
        {"Tili": f"{n} {name}", "Debet €": d, "Kredit €": k}
        for n, name, d, k in ENTRIES
    ]
    pl = calculate_pl_from_journal_rows(rows)
    bs = {"assets": {}, "liabilities": {}, "total_assets": Decimal(0), "total_liabilities": Decimal(0)}
    report = calculate_tax_report(pl, bs)
    assert report["tilinpaatossiirrot"] == Decimal("300.00")
    # Tuotot 10100, kulut 1000 + 400 + 300 (tuloverot eivät ole vähennyskelpoisia)
    assert report["tulos"] == Decimal("8400.00")


def test_monthly_table_total_matches_reports(monkeypatch):
    import app as app_module

    account_rows = {}
    for n, name, d, k in ENTRIES:
        account_rows[n] = [{"Pvm": "01.06.2026", "Debet €": d, "Kredit €": k}]
    fake = SimpleNamespace(
        account_rows=account_rows,
        chart={n: name for n, name, _, _ in ENTRIES},
        selected_year="2026",
    )
    table = app_module.BookkeepingApp.generate_profit_loss_statement(fake)
    table = getattr(table, "renderables", [table])[-1]
    cells = list(table.columns[0]._cells)
    assert any("TILINPÄÄTÖSSIIRROT" in str(c) for c in cells)
    assert any("TULOVEROT" in str(c) for c in cells)
    idx = next(i for i, c in enumerate(cells) if "TILIKAUDEN TULOS" in str(c))
    june = list(table.columns[6]._cells)[idx]  # sarake 0 = tili, 1..12 = kuukaudet
    assert Decimal(str(june).replace(" ", "")) == EXPECTED


def _tax(entries):
    from tax_report import calculate_tax_report

    rows = [{"Tili": f"{n} {name}", "Debet €": d, "Kredit €": k} for n, name, d, k in entries]
    pl = calculate_pl_from_journal_rows(rows)
    bs = {"assets": {}, "liabilities": {}, "total_assets": Decimal(0), "total_liabilities": Decimal(0)}
    return calculate_tax_report(pl, bs)


def test_tax_report_shows_group_contributions_separately_without_changing_result():
    entries = [
        ("3000", "Myynti", "0,00", "10000,00"),
        ("9750", "Poistoeron muutos", "300,00", "0,00"),
        ("9880", "Saadut konserniavustukset", "0,00", "500,00"),
        ("9890", "Annetut konserniavustukset", "200,00", "0,00"),
    ]
    report = _tax(entries)
    assert report["saadut_konserniavustukset"] == Decimal("500.00")
    assert report["annetut_konserniavustukset"] == Decimal("200.00")
    assert report["tilinpaatossiirrot"] == Decimal("300.00")
    assert report["tuotot_yhteensa"] == Decimal("10500.00")
    assert report["kulut_yhteensa"] == Decimal("500.00")
    # Sama tulos kuin reports.py: 10000 - 300 + 500 - 200
    assert report["tulos"] == Decimal("10000.00")
    assert report["tarkista_siirrot"] is True


def test_tax_report_flags_siirrot_only_when_present_and_writes_note(tmp_path):
    from tax_report import SIIRTO_HUOMAUTUS, generate_tax_report_csv

    plain = _tax([("3000", "Myynti", "0,00", "100,00")])
    assert plain["tarkista_siirrot"] is False

    with_siirrot = _tax([("3000", "Myynti", "0,00", "100,00"), ("9750", "Poistoero", "10,00", "0,00")])
    out = tmp_path / "6b.csv"
    generate_tax_report_csv(with_siirrot, str(out))
    text = out.read_text(encoding="utf-8")
    assert SIIRTO_HUOMAUTUS in text
    assert "Rahoituskulut" in text and "Annetut konserniavustukset" in text
