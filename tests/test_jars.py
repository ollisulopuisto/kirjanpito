from decimal import Decimal

import bank_accounts
from jars import cost_center_result, jar_statuses

REGISTRY = bank_accounts.load({"bank_accounts": [
    {"ledger": "1910", "statement_id": "1"},
    {"ledger": "1911", "name": "ALV-tili", "statement_id": "2", "role": "savings", "sync": "alv"},
    {"ledger": "1912", "name": "Podcast", "statement_id": "3", "role": "savings",
     "sync": "kustannuspaikka", "cost_center": "Podcast"},
]})


def _journal(tmp_path, year, rows):
    d = tmp_path / str(year)
    d.mkdir()
    lines = ["Pvm;Tosite;Tili;Selite;Debet €;Kredit €;Kustannuspaikka"] + rows
    (d / "päiväkirja_cleaned.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_cost_center_result_spans_years_and_ignores_balance_sheet(tmp_path):
    _journal(tmp_path, 2025, ["1.1.2025;M1;3390 Myynti;Spotify;;400,00;Podcast"])
    _journal(tmp_path, 2026, [
        "1.1.2026;M2;3390 Myynti;Spotify;;584,88;Podcast",
        "2.1.2026;O1;7680 Laitteet;Mikki;100,00;;Podcast",
        "2.1.2026;O1;1910 Pankki;Mikki;;100,00;Podcast",
        "3.1.2026;O2;8560 Kulut;Muu;5,00;;",
    ])
    assert cost_center_result(str(tmp_path), "Podcast", 2026) == (Decimal("884.88"), 3)
    assert cost_center_result(str(tmp_path), "Podcast", 2025) == (Decimal("400.00"), 1)


def test_jar_statuses(tmp_path):
    _journal(tmp_path, 2026, ["1.1.2026;M2;3390 Myynti;Spotify;;584,88;Podcast"])
    balances = {"1911": Decimal("1923.15"), "1912": Decimal("584.00")}
    alv, pp = jar_statuses(REGISTRY, balances, Decimal("2272.12"), str(tmp_path), 2026)
    assert alv.difference == Decimal("348.97") and not alv.in_sync
    assert pp.target == Decimal("584.88") and pp.in_sync

    empty = tmp_path / "empty"
    empty.mkdir()
    _, pp_none = jar_statuses(REGISTRY, balances, Decimal(0), str(empty), 2026)
    assert pp_none.target is None and "ei ole kohdistettu" in pp_none.basis


def test_bank_vs_ledger_uses_ledger_at_snapshot_time():
    from datetime import date, datetime

    from jars import bank_vs_ledger

    D = Decimal
    dated = [(date(2026, 11, 16), D("1350")), (date(2026, 12, 2), D("661")), (date(2026, 12, 5), D("350"))]
    # Wise haettu 5.12. klo 12:23 ennen päivän 350 €:n siirtoa: ero on rahaston tuotto.
    assert bank_vs_ledger(D("2012.63"), datetime(2026, 12, 5, 12, 23), dated) == D("1.63")
    # Haettu siirron jälkeen.
    assert bank_vs_ledger(D("2362.63"), datetime(2026, 12, 5, 18, 0), dated) == D("1.63")
    # Vanha haku: myöhemmät kirjaukset eivät vaikuta.
    assert bank_vs_ledger(D("1350"), datetime(2026, 11, 20, 9, 0), dated) == D("0")
