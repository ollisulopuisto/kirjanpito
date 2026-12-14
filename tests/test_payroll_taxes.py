import datetime as dt
from decimal import Decimal
from types import SimpleNamespace

import payroll_taxes as pt

D = Decimal


def salary(day, withholding="65.00", sotu="19.10", sent=True):
    return {"type": "palkka", "payment_date": day, "withholding": withholding, "sotu": sotu, "sent": sent}


def entry(day, voucher, debit, account=2920):
    return SimpleNamespace(account_number=account, date=day, voucher_id=voucher, debit=D(debit))


def test_months_sum_salaries_and_due_dates():
    items = pt.months([salary("2026-12-07"), salary("2026-12-29", "260.00", "76.40"), salary("2026-11-01", sent=False)])
    assert len(items) == 1
    m = items[0]
    assert (m.withholding, m.sotu, m.total) == (D("325.00"), D("95.50"), D("420.50"))
    assert m.report_due == dt.date(2027, 1, 5)
    assert m.pay_due == dt.date(2027, 1, 12)
    assert not m.report_sent


def test_due_date_on_weekend_moves_to_monday():
    m = pt.PayrollMonth(2026, 8)  # 12.9.2026 on lauantai
    assert m.pay_due == dt.date(2026, 9, 14)


def test_due_date_skips_finnish_bank_holidays():
    # 5.1.2025 sunnuntai -> 6.1.2025 maanantai on loppiainen -> tiistai 7.1.2025
    assert pt.PayrollMonth(2024, 12).report_due == dt.date(2025, 1, 7)
    # 5.4.2026 pääsiäissunnuntai -> 6.4.2026 2. pääsiäispäivä -> tiistai 7.4.2026
    assert pt.PayrollMonth(2026, 3).report_due == dt.date(2026, 4, 7)
    # 5.5.2016 torstai on helatorstai (arkipyhä ilman viikonloppua) -> perjantai 6.5.2016
    assert pt.PayrollMonth(2016, 4).report_due == dt.date(2016, 5, 6)
    # 12.4.2020 pääsiäissunnuntai -> 13.4.2020 2. pääsiäispäivä -> tiistai 14.4.2020
    m = pt.months([salary("2020-03-15")])
    assert m[0].pay_due == dt.date(2020, 4, 14)
    assert pt.clearing_vouchers(m, 2020, dt.date(2020, 4, 13)) == []
    assert {r["Pvm"] for r in pt.clearing_vouchers(m, 2020, dt.date(2020, 4, 14))} == {"14.04.2020"}


def test_payer_summary_marks_month_reported():
    items = pt.months([salary("2026-12-07"), {"type": "erillisilmoitus", "month": "2026-12", "sent": True}])
    assert items[0].report_sent
    assert pt.next_report(items) is None


def test_status_lines_during_open_month_and_after():
    items = pt.months([salary("2026-12-07")])
    lines = pt.status_lines(items, dt.date(2026, 12, 8))
    assert [c for c, _ in lines] == ["dim", "yellow"]
    assert "84,10 €" in lines[1][1]
    assert [c for c, _ in pt.status_lines(items, dt.date(2027, 1, 3))] == ["red", "yellow"]
    assert [c for c, _ in pt.status_lines(items, dt.date(2027, 1, 13))] == ["red", "red"]


def test_exact_payment_to_tax_account_marks_month_paid():
    items = pt.months([salary("2026-12-07")])
    pt.mark_paid(items, [
        entry(dt.date(2026, 12, 20), "T400/26", "84.00"),  # eri summa
        entry(dt.date(2026, 12, 21), "OL9/26", "84.10"),  # ei pankkitosite
        entry(dt.date(2027, 1, 9), "T3/27", "84.10"),
    ])
    assert items[0].paid_on == dt.date(2027, 1, 9)
    lines = pt.status_lines(items, dt.date(2027, 1, 10))
    assert len(lines) == 1 and "erillisilmoitus" in lines[0][1]  # vain ilmoitus jäljellä


def test_one_payment_is_not_used_for_two_months():
    items = pt.months([salary("2027-01-15"), salary("2027-02-15")])
    pt.mark_paid(items, [entry(dt.date(2027, 2, 10), "T50/27", "84.10")])
    assert [m.paid_on for m in items] == [dt.date(2027, 2, 10), None]


def test_clearing_voucher_on_due_date_only_when_due():
    items = pt.months([salary("2026-12-07")])
    assert pt.clearing_vouchers(items, 2026, dt.date(2026, 12, 31)) == []
    assert pt.clearing_vouchers(items, 2027, dt.date(2027, 1, 11)) == []
    rows = pt.clearing_vouchers(items, 2027, dt.date(2027, 1, 12))
    assert {r["Tosite"] for r in rows} == {"TR1/27"}
    assert {r["Pvm"] for r in rows} == {"12.01.2027"}
    debit = {r["Tili"][:4]: r["Debet"] for r in rows if r["Debet"]}
    assert debit == {"2921": D("65.00"), "2923": D("19.10")}
    assert sum(r["Debet"] for r in rows) == sum(r["Kredit"] for r in rows) == D("84.10")
    assert [r["Tili"][:4] for r in rows if r["Kredit"]] == ["2920"]
