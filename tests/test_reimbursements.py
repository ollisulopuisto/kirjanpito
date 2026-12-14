import datetime as dt
from decimal import Decimal
from types import SimpleNamespace

import reimbursements as rb

D = Decimal


def e(day, voucher, account, debit="0", credit="0", text=""):
    return SimpleNamespace(date=dt.date(2026, 12, day), voucher_id=voucher, account_number=account,
                           debit=D(debit), credit=D(credit), description=text or voucher)


def receipt(day, voucher, amount, expense=8380):
    return [e(day, voucher, expense, debit=amount), e(day, voucher, 2941, credit=amount, text=f"kuitti {voucher}")]


LOAN = [e(1, "AS1/26", 1755, debit="1584.81")]


def test_receipts_are_offset_against_the_loan_first():
    entries = LOAN + receipt(3, "OL10/26", "120.00") + receipt(4, "OL11/26", "30.50")
    p = rb.plan(entries)
    assert (p.owed, p.offset, p.cash) == (D("150.50"), D("150.50"), D("0.00"))
    assert [r.voucher for r in p.receipts] == ["OL10/26", "OL11/26"]


def test_cash_only_for_what_exceeds_the_loan():
    entries = [e(1, "AS1/26", 1755, debit="100.00")] + receipt(3, "OL10/26", "300.00")
    p = rb.plan(entries)
    assert (p.offset, p.cash) == (D("100.00"), D("200.00"))


def test_overdraft_is_settled_by_receipts_before_anything_is_paid():
    # Osakas velkaa 2941:llä 158,31 (ylinosto); 100 € kuitti vain pienentää sitä.
    entries = LOAN + [e(2, "T5/26", 2941, debit="158.31"), e(2, "T5/26", 1910, credit="158.31")] + receipt(
        3, "OL10/26", "100.00")
    p = rb.plan(entries)
    assert p.owed == 0 and p.owner_debt_2941 == D("58.31")
    assert p.receipts == []  # kuitti kuittasi osakkaan omaa velkaa, se ei ole maksamatta
    assert rb.summary_lines(p) == []


def test_only_receipts_after_the_last_settled_day_are_listed():
    entries = LOAN + receipt(2, "OL1/26", "50.00") + [
        e(3, "T9/26", 2941, debit="50.00"), e(3, "T9/26", 1910, credit="50.00"),  # maksettu
    ] + receipt(5, "OL2/26", "20.00")
    p = rb.plan(entries)
    assert [r.voucher for r in p.receipts] == ["OL2/26"]
    assert p.owed == D("20.00")


def test_payroll_and_bank_vouchers_are_not_receipts():
    entries = LOAN + [
        e(7, "OL6/26", 5600, debit="1000"), e(7, "OL6/26", 2921, credit="65"), e(7, "OL6/26", 2941, credit="935"),
        e(8, "T20/26", 1910, debit="40"), e(8, "T20/26", 2941, credit="40"),  # osakas maksoi yhtiölle
    ]
    assert rb.plan(entries).receipts == []


def test_offset_voucher_balances_and_statement_pdf(tmp_path):
    entries = LOAN + receipt(3, "OL10/26", "120.00")
    p = rb.plan(entries)
    rows = rb.offset_rows(p, "OL12/26", dt.date(2026, 12, 7))
    assert [r["Tili"][:4] for r in rows] == ["2941", "1755"]
    assert rows[0]["Debet €"] == rows[1]["Kredit €"] == D("120.00")
    out = rb.statement_pdf(str(tmp_path / "k.pdf"), p, dt.date(2026, 12, 7), "OL12/26", None, "Yhtiö Oy", "Osakas")
    assert (tmp_path / "k.pdf").stat().st_size > 1000 and out.endswith("k.pdf")


def test_nothing_to_show_without_receipts_or_debt():
    assert rb.summary_lines(rb.plan(LOAN)) == []
