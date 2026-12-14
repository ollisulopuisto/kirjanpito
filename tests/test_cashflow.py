from datetime import date
from decimal import Decimal

from cashflow import (
    bank_holidays,
    build_forecast,
    is_banking_day,
    next_banking_day,
    previous_banking_day,
)


def test_finnish_bank_holidays_2026():
    h = bank_holidays(2026)
    assert date(2026, 4, 3) in h  # pitkäperjantai
    assert date(2026, 4, 6) in h  # 2. pääsiäispäivä
    assert date(2026, 5, 14) in h  # helatorstai
    assert date(2026, 6, 19) in h  # juhannusaatto
    assert date(2026, 12, 24) in h and date(2026, 12, 26) in h
    assert not is_banking_day(date(2026, 12, 6))
    assert is_banking_day(date(2026, 12, 4))


def test_banking_day_shifts():
    # La 19.12. -> ma 21.12.; to 24.12. jouluaatto -> ma 28.12.
    assert next_banking_day(date(2026, 12, 19)) == date(2026, 12, 21)
    assert next_banking_day(date(2026, 12, 24)) == date(2026, 12, 28)
    # Su 20.12. -> pe 18.12.
    assert previous_banking_day(date(2026, 12, 20)) == date(2026, 12, 18)


def test_forecast_flags_shortfall_and_is_conservative():
    today = date(2026, 12, 4)
    purchases = [
        {"supplier": "Varma", "amount": Decimal("203.38"), "due_date": date(2026, 12, 20), "status": "AVOIN"},
        {"supplier": "Myöhässä", "amount": Decimal("10.00"), "due_date": date(2026, 11, 1), "status": "MYÖHÄSSÄ"},
        {"supplier": "DNA", "amount": Decimal("19.99"), "due_date": date(2026, 12, 18), "status": "AJASTETTU",
         "scheduled": date(2026, 12, 15)},
    ]
    sales = [
        # Eräpäivä su 20.12. -> raha ma 21.12., Varman maksu jo pe 18.12.
        {"buyer": "Demos", "amount": Decimal("500.00"), "due_date": date(2026, 12, 20), "status": "AVOIN"},
        {"buyer": "Vanha", "amount": Decimal("999.00"), "due_date": date(2026, 11, 1), "status": "MYÖHÄSSÄ"},
    ]
    f = build_forecast(Decimal("200.00"), sales, purchases, today)
    assert [(e.day, e.amount) for e in f.events] == [
        (date(2026, 12, 4), Decimal("-10.00")),
        (date(2026, 12, 15), Decimal("-19.99")),
        (date(2026, 12, 18), Decimal("-203.38")),
        (date(2026, 12, 21), Decimal("500.00")),
    ]
    assert f.lowest == Decimal("-33.37") and f.lowest_day == date(2026, 12, 18)
    assert f.first_below(Decimal(0)).day == date(2026, 12, 18)
    assert [s["buyer"] for s in f.skipped_receivables] == ["Vanha"]


def _e(acc, d, debit="0", credit="0", voucher="T1/26"):
    from types import SimpleNamespace

    return SimpleNamespace(account_number=acc, date=d, debit=Decimal(debit), credit=Decimal(credit),
                           voucher_id=voucher)


def test_vat_due_dates():
    from cashflow import vat_due_date

    assert vat_due_date("vuosi", date(2026, 12, 31)) == date(2027, 3, 1)  # 28.2.2027 on sunnuntai
    assert vat_due_date("neljannes", date(2026, 12, 31)) == date(2027, 2, 12)
    assert vat_due_date("kuukausi", date(2026, 11, 30)) == date(2027, 1, 12)
    assert vat_due_date("kuukausi", date(2026, 3, 31)) == date(2026, 5, 12)


def test_vat_status_annual_period_and_limit_warning():
    from cashflow import vat_status

    entries = [
        _e(2939, date(2026, 1, 1), credit="6753.38", voucher="AS1/26"),  # avaava saldo ei kuulu kauteen
        _e(2939, date(2026, 3, 1), credit="2500.00"),
        _e(1763, date(2026, 3, 1), debit="500.00"),
        _e(3000, date(2026, 3, 1), credit="25000.00"),
    ]
    st = vat_status(entries, Decimal("2100.00"), date(2026, 12, 4), date(2027, 3, 4), "vuosi")
    assert st.period == "vuosi" and st.configured
    assert [(e.day, e.amount) for e in st.events] == [(date(2027, 3, 1), Decimal("-2000.00"))]
    assert st.overdue == Decimal("100.00")
    assert st.near_limit and not st.over_limit

    over = vat_status(entries + [_e(3000, date(2026, 11, 1), credit="6000")], Decimal(0),
                      date(2026, 12, 4), date(2027, 3, 4), "vuosi")
    assert over.over_limit


def test_vat_period_inferred_from_turnover_when_not_configured():
    from cashflow import vat_period_for_turnover

    assert vat_period_for_turnover(Decimal("13912.60")) == "vuosi"
    assert vat_period_for_turnover(Decimal("30000.01")) == "neljannes"
    assert vat_period_for_turnover(Decimal("100000.01")) == "kuukausi"


def test_vat_events_not_reduced_by_unexplained_tax_account_payments():
    """Verotilille maksettu ilman kirjattua velkaa ei ole ylijäämää (OmaVero saldo 0)."""
    from cashflow import vat_status

    entries = [_e(2939, date(2026, 3, 1), credit="2272.58")]
    st = vat_status(entries, Decimal("2011.94"), date(2026, 12, 4), date(2027, 3, 4), "vuosi")
    assert [e.amount for e in st.events] == [Decimal("-2272.58")]
    assert st.overdue == 0
