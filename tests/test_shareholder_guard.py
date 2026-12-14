import datetime as dt
from decimal import Decimal

import shareholder_guard as g

CONFIG = {"tilinpaatokset_vahvistettu": {"2025": "2026-06-17"}}


def row(pvm, voucher, account, desc, debit=0, credit=0):
    return (pvm, voucher, account, desc, Decimal(str(debit)), Decimal(str(credit)))


def test_svop_purku_before_confirmed_tp_is_flagged_once_per_voucher():
    rows = [
        row("21.03.2025", "60/25", "1755 Saamiset osakkailta", "SVOP-purkua", 454.95),
        row("21.03.2025", "60/25", "1910 Pankki", "SVOP-purkua", 0, 454.95),
        row("24.04.2025", "135/25", "1755 Saamiset osakkailta", "Tiliote", 30),
    ]
    found = g.premature_distributions(rows, g.confirmed_dates(CONFIG))
    assert [p.voucher for p in found] == ["60/25"]
    assert found[0].amount == Decimal("454.95")


def test_svop_debit_flagged_without_keyword_and_allowed_after_confirmation():
    rows = [
        row("01.05.2026", "X1", "2061 SVOP", "kuittaus", 100),
        row("20.12.2026", "OL5/26", "2061 SVOP", "SVOP-palautus kuittaamalla", 2841.27),
    ]
    found = g.premature_distributions(rows, g.confirmed_dates(CONFIG))
    assert [p.voucher for p in found] == ["X1"]


def test_without_confirmed_tp_every_distribution_is_flagged():
    rows = [row("20.12.2026", "OL5/26", "2061 SVOP", "osingonjako", 10)]
    assert len(g.premature_distributions(rows, [])) == 1
    assert "tilinpaatokset_vahvistettu" in g.warnings(rows, 2026, {}, dt.date(2026, 6, 1))[0]


def test_opening_balances_are_not_distributions():
    rows = [row("01.01.2026", "AS1/26", "2061 SVOP", "Alkusaldot", 0, 4108.10)]
    assert g.premature_distributions(rows, []) == []


def _year_rows():
    return [
        row("01.01.2026", "AS1/26", "1755 Saamiset osakkailta", "Alkusaldot", 4426.08),
        row("01.01.2026", "AS1/26", "2941 Velat osakkaille", "Alkusaldot", 0, 100),
        row("03.01.2026", "T1", "2941 Velat osakkaille", "Sent money", 345.75),
    ]


def test_owner_debt_counts_overdraft_as_loan():
    opening, current = g.owner_debt(_year_rows())
    assert opening == Decimal("4426.08")
    assert current == Decimal("4671.83")


def test_december_warning_only_for_new_loans():
    msgs = g.warnings(_year_rows(), 2026, CONFIG, dt.date(2026, 12, 5))
    assert len(msgs) == 1 and "245.75" in msgs[0]
    assert g.warnings(_year_rows(), 2026, CONFIG, dt.date(2026, 11, 30)) == []
    only_old = _year_rows()[:1]
    assert g.warnings(only_old, 2026, CONFIG, dt.date(2026, 12, 5)) == []


def test_january_reminder_for_7851():
    msgs = g.warnings(_year_rows(), 2026, CONFIG, dt.date(2027, 1, 10))
    assert "7851" in msgs[0] and "24.2." in msgs[0]
    assert g.warnings(_year_rows(), 2026, CONFIG, dt.date(2027, 3, 1)) == []


def test_journal_rows_from_rebuild_dicts():
    rows = g.journal_rows([{"Pvm": "21.03.2025", "Tosite": "60/25", "Tili": "1755 X", "Selite": "SVOP-purku", "Debet": Decimal("1.00"), "Kredit": Decimal("0")}])
    assert rows[0][4] == Decimal("1.00")


def test_repaying_old_loan_does_not_hide_new_overdraft():
    rows = _year_rows() + [row("06.12.2026", "OL5/26", "1755 Saamiset osakkailta", "SVOP-kuittaus", 0, 2841.27)]
    msgs = g.warnings(rows, 2026, CONFIG, dt.date(2026, 12, 6))
    assert len(msgs) == 1 and "245.75" in msgs[0]
