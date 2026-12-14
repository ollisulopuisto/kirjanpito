import datetime as dt
from decimal import Decimal
from types import SimpleNamespace

import pytest

import cashflow
import payroll_taxes as pt
import vero_payment as vp

D = Decimal

IBAN = "FI56 8919 9710 0007 24"
REF = "RF55 1001 2345 678"
CFG = {"verohallinto": {"iban": IBAN, "reference": REF}, "alv_kausi": "vuosi"}


def salary(day, withholding="65.00", sotu="19.10", sent=True):
    return {"type": "palkka", "payment_date": day, "withholding": withholding, "sotu": sotu, "sent": sent}


def bank_payment(day, voucher, debit, account=2920):
    return SimpleNamespace(account_number=account, date=day, voucher_id=voucher, debit=D(debit), credit=D(0))


def vat_entries(year, sales_vat="2500.00", purchase_vat="235.54"):
    day = dt.date(year, 6, 15)
    return [
        SimpleNamespace(account_number=3000, date=day, voucher_id="M1", debit=D(0), credit=D("10000.00")),
        SimpleNamespace(account_number=2939, date=day, voucher_id="M1", debit=D(0), credit=D(sales_vat)),
        SimpleNamespace(account_number=1763, date=day, voucher_id="O1", debit=D(purchase_vat), credit=D(0)),
    ]


def test_default_plan_skips_covered_due_date_and_nets_remaining_credit():
    """0,98 € hyvitys kattaa 14.12. sotun (0,38 €), ja loput 0,60 € vähennetään 12.1. erästä."""
    vero_status = {
        "year": 2026,
        "fetched": "2026-12-07T21:27:49",
        "total_debt": 0.38,
        "due_on_forecast": 0.0,
        "unused_payments": 0.98,
        "upcoming": [{"tax_type": "SOC", "due": "2026-12-14", "period": "2026-11-30", "amount": 0.38}],
    }
    months = pt.months([salary("2026-12-07")])
    p = vp.plan(
        today=dt.date(2026, 12, 7),
        vero_status=vero_status,
        payroll_months=months,
        entries=vat_entries(2026),
        configured_vat_period="vuosi",
    )
    assert p is not None
    assert p.due_date == dt.date(2027, 1, 12)
    assert p.gross == D("84.48")
    assert p.unused_credit == D("0.98")
    assert p.amount == D("83.50")
    assert p.invoice_number == "VERO-2027-01-12"


def test_payroll_already_in_omavero_is_not_counted_twice():
    vero_status = {
        "year": 2027,
        "fetched": "2027-01-07T09:00:00",
        "total_debt": 84.10,
        "due_on_forecast": 0.0,
        "unused_payments": 0.60,
        "upcoming": [
            {"tax_type": "WTH", "due": "2027-01-12", "period": "2026-12-31", "amount": 65.00},
            {"tax_type": "SOC", "due": "2027-01-12", "period": "2026-12-31", "amount": 19.10},
        ],
    }
    months = pt.months([salary("2026-12-07")])
    p = vp.plan(today=dt.date(2027, 1, 7), vero_status=vero_status, payroll_months=months)
    assert p is not None
    assert p.due_date == dt.date(2027, 1, 12)
    assert p.amount == D("83.50")


def test_partial_omavero_posting_keeps_unposted_sotu():
    """Ennakonpidätys jo OmaVerossa, mutta erillisilmoituksen sotu vasta tulorekisterilokissa."""
    vero_status = {
        "year": 2027,
        "fetched": "2027-01-04T09:00:00",
        "total_debt": 65.00,
        "unused_payments": 0.0,
        "upcoming": [{"tax_type": "WTH", "due": "2027-01-12", "period": "2026-12-31", "amount": 65.00}],
    }
    months = pt.months([salary("2026-12-07")])
    p = vp.plan(today=dt.date(2027, 1, 4), vero_status=vero_status, payroll_months=months)
    assert p is not None and p.amount == D("84.10")


def test_overdue_and_unitemized_omavero_debt_are_due_today():
    vero_status = {
        "year": 2026,
        "fetched": "2026-12-07T10:00:00",
        "total_debt": 125.00,
        "unused_payments": 5.00,
        "upcoming": [{"tax_type": "CIT", "due": "2026-11-03", "amount": 100.00}],
    }
    p = vp.plan(today=dt.date(2026, 12, 7), vero_status=vero_status, payroll_months=[])
    assert p is not None
    assert p.due_date == dt.date(2026, 12, 7)
    assert p.amount == D("120.00")


def test_vat_is_included_only_after_vat_period_ends_and_not_double_counted():
    entries = vat_entries(2026)  # 2500.00 - 235.54 = 2264.46, erä 1.3.2027
    # Kausi 2026 on vielä kesken -> ei ehdoteta keskeneräisen vuoden ALV-maksua.
    assert vp.plan(
        today=dt.date(2026, 12, 20),
        vero_status=None,
        payroll_months=[],
        entries=entries,
        configured_vat_period="vuosi",
    ) is None

    # Vuosi 2026 on päättynyt -> ehdotetaan ALV 2026 eräpäivälle 1.3.2027.
    p = vp.plan(
        today=dt.date(2027, 1, 20),
        vero_status={"unused_payments": 0.0, "total_debt": 0.0, "upcoming": []},
        payroll_months=[],
        entries=entries,
        configured_vat_period="vuosi",
    )
    assert p is not None
    assert p.due_date == cashflow.vat_due_date("vuosi", dt.date(2026, 12, 31))
    assert p.amount == D("2264.46")

    # Kun ALV-ilmoitus on annettu ja OmaVero näyttää sen, ei lasketa kahteen kertaan.
    with_api = {
        "unused_payments": 0.0,
        "total_debt": 2270.00,
        "upcoming": [{"tax_type": "VAT", "due": "2027-03-01", "period": "2026-12-31", "amount": 2270.00}],
    }
    p2 = vp.plan(
        today=dt.date(2027, 2, 15),
        vero_status=with_api,
        payroll_months=[],
        entries=entries,
        configured_vat_period="vuosi",
    )
    assert p2 is not None and p2.amount == D("2270.00")


def test_resolve_account_validates_config_and_falls_back_to_finvoice(tmp_path):
    iban, ref = vp.resolve_account(CFG, str(tmp_path))
    assert iban == "FI5689199710000724"
    assert ref == "RF5510012345678"

    with pytest.raises(ValueError, match="IBAN"):
        vp.resolve_account({"verohallinto": {"iban": "FI001234", "reference": REF}}, str(tmp_path))
    with pytest.raises(ValueError, match="viite"):
        vp.resolve_account({"verohallinto": {"iban": IBAN, "reference": "RF00 1003 4357 9253"}}, str(tmp_path))


def test_pending_draft_matches_verohallinto_reference():
    drafts = [
        {"id": 10, "recipient": "DNA Oyj", "reference": "1234561", "amount": "19.99"},
        {"id": 11, "recipient": "Verohallinto", "reference": "RF55 1001 2345 678", "amount": "83.50"},
    ]
    found = vp.pending_draft(drafts, "RF5510012345678")
    assert found is not None and found["id"] == 11
    assert vp.pending_draft(drafts[:1], "RF5510012345678") is None


def test_payroll_mark_paid_with_omavero_credit_across_lifecycle():
    # Vaihe 1: maksettu Wisessä 83,50 €, OmaVeron tilassa vielä vanha 0,60 € vapaa hyvitys.
    m1 = pt.months([salary("2026-12-07")])
    vero_before = {
        "fetched": "2026-12-07T21:27:49",
        "total_debt": 0.38,
        "unused_payments": 0.98,
        "upcoming": [{"tax_type": "SOC", "due": "2026-12-14", "period": "2026-11-30", "amount": 0.38}],
    }
    pt.mark_paid(m1, [bank_payment(dt.date(2026, 12, 8), "T350/26", "83.50")], vero_status=vero_before)
    assert m1[0].paid_on == dt.date(2026, 12, 8)

    # Vaihe 2: OmaVero on kirjannut maksun käyttämättömiin (0,98 + 83,50 = 84,48 €).
    m2 = pt.months([salary("2026-12-07")])
    vero_after = {
        "fetched": "2026-12-09T10:00:00",
        "total_debt": 0.38,
        "unused_payments": 84.48,
        "upcoming": [{"tax_type": "SOC", "due": "2026-12-14", "period": "2026-11-30", "amount": 0.38}],
    }
    pt.mark_paid(m2, [bank_payment(dt.date(2026, 12, 8), "T350/26", "83.50")], vero_status=vero_after)
    assert m2[0].paid_on is not None

    # Vaihe 3: eräpäivän 12.1.2027 jälkeen OmaVero on kuitannut veloituksen, saldo 0 €.
    m3 = pt.months([salary("2026-12-07")])
    vero_cleared = {"fetched": "2027-01-13T09:00:00", "total_debt": 0.0, "unused_payments": 0.0, "upcoming": []}
    pt.mark_paid(m3, [bank_payment(dt.date(2026, 12, 8), "T350/26", "83.50")], vero_status=vero_cleared)
    assert m3[0].paid_on == dt.date(2027, 1, 12)


def test_tui_action_pay_taxes_opens_existing_draft(monkeypatch):
    import webbrowser

    import app as app_module
    import wise_drafts

    opened = []
    notified = []
    monkeypatch.setattr(
        wise_drafts,
        "load",
        lambda: {"fetched": "2026-12-07T21:00:00", "drafts": [{"id": 999, "reference": REF, "amount": "83.50"}]},
    )
    monkeypatch.setattr(vp, "load_config_account", lambda root: ("FI5689199710000724", "RF5510012345678"))
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url))

    fake = SimpleNamespace(
        selected_year="2026",
        tasmauttaja=SimpleNamespace(paakirja=[]),
        notify=lambda msg, **kw: notified.append(msg),
    )
    app_module.BookkeepingApp.action_pay_taxes(fake)
    assert opened == ["https://wise.com/transactions/activities/by-resource/TRANSFER/999"]
    assert notified and "odottaa" in notified[0]


def test_tui_action_pay_taxes_confirms_and_executes_wise_draft(monkeypatch, tmp_path):
    from textual.content import Content

    import app as app_module
    import wise_drafts
    import wise_payments

    draft_file = str(tmp_path / "drafts.json")
    monkeypatch.setattr(wise_drafts, "_path", lambda: draft_file)
    monkeypatch.setattr(vp, "load_config_account", lambda root: ("FI5689199710000724", "RF5510012345678"))

    sample_plan = vp.Plan(
        due_date=dt.date(2027, 1, 12),
        items=[
            vp.Item(dt.date(2026, 12, 14), "Työnantajan sairausvakuutusmaksu 11/2026 (OmaVero)", D("0.38"), "omavero"),
            vp.Item(dt.date(2027, 1, 12), "Ennakonpidätys 12/2026", D("65.00"), "palkka"),
            vp.Item(dt.date(2027, 1, 12), "Työnantajan sairausvakuutusmaksu 12/2026", D("19.10"), "palkka"),
        ],
        gross=D("84.48"),
        unused_credit=D("0.98"),
        amount=D("83.50"),
    )

    pushed = []
    created_calls = []

    def fake_create_draft(supplier, iban, amount, reference, invoice_number="", currency="EUR"):
        created_calls.append((supplier, iban, amount, reference, invoice_number, currency))
        return {
            "transfer_id": 777123,
            "amount": amount,
            "currency": currency,
            "reference": reference,
            "customer_transaction_id": "ctid-777",
            "review_url": "https://wise.com/transactions/activities/by-resource/TRANSFER/777123",
        }

    monkeypatch.setattr(wise_payments, "create_draft", fake_create_draft)

    fake = SimpleNamespace(
        selected_year="2026",
        tasmauttaja=SimpleNamespace(paakirja=[]),
        notify=lambda msg, **kw: None,
        _build_tax_payment_plan=lambda: sample_plan,
        push_screen=lambda modal, cb: pushed.append((modal, cb)),
    )
    fake._create_tax_draft = lambda p, i, r: app_module.BookkeepingApp._execute_tax_draft(fake, p, i, r)

    # Vihjerivin markup kelpaa ennen ja jälkeen luonnoksen.
    for line in app_module.BookkeepingApp._tax_payment_hint_lines(fake, lambda v: f"{v:.2f} €"):
        Content.from_markup(line)

    app_module.BookkeepingApp.action_pay_taxes(fake)
    assert len(pushed) == 1
    modal, callback = pushed[0]
    assert "83,50 €" in modal.body and "RF55 1001 2345 678" in modal.body
    callback(True)

    assert created_calls == [
        ("Verohallinto", "FI5689199710000724", D("83.50"), "RF5510012345678", "VERO-2027-01-12", "EUR")
    ]
    saved = wise_drafts.load(draft_file)["drafts"]
    assert len(saved) == 1 and saved[0]["id"] == 777123 and saved[0]["recipient"] == "Verohallinto"
    hint_after = app_module.BookkeepingApp._tax_payment_hint_lines(fake, lambda v: f"{v:.2f} €")
    assert hint_after and "odottaa Wisessä" in hint_after[0]
    for line in hint_after:
        Content.from_markup(line)
