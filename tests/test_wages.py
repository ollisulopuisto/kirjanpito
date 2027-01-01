"""Palkanmaksu käyttöliittymästä."""

import json
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from textual.app import App
from textual.widgets import Input

import app as A
import invoice_booking as ib
import tulorekisteri as tr
import wages


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(tr, "log_path", lambda year: str(tmp_path / f"{year}.json"))
    monkeypatch.setattr(
        tr, "_config",
        lambda: (tr.Party("1234567-1", "Testi", "0401234567"), tr.Earner("010190-123A"), ("cert", "key")),
    )


def a_form(**kw):
    base = {
        "payment_date": date(2027, 1, 29), "start": date(2027, 1, 1), "end": date(2027, 1, 31),
        "amount": Decimal("1000.00"), "percent": Decimal("6.5"),
    }
    return wages.WageForm(**{**base, **kw})


def test_voucher_balances_and_nets_the_loan(tmp_path):
    form = a_form(phone_benefit=Decimal("20.00"), loan_offset=Decimal("300.00"))
    slip = wages.prepare(form, Decimal(500))
    journal = str(tmp_path / "päiväkirja.csv")
    tosite = wages.book(journal, "2027", form, slip, "PT-1", "Matti Esimerkki")
    rows = ib.read_journal(journal)
    assert tosite == "OL1/27"

    def total(account):
        return sum(
            ((ib.parse_amount(r["Debet €"]) or 0) - (ib.parse_amount(r["Kredit €"]) or 0))
            for r in rows if r["Tili"].startswith(account)
        )

    assert total("5600") == Decimal(1000)
    assert total("2921") == Decimal("-66.30")
    assert total("6300") == Decimal("19.07")
    assert total("5730") + total("5990") == 0
    assert total("1755") == Decimal(-300)
    # Tilille maksettava jää velaksi, jonka tiliotteen maksu kuittaa.
    assert total("2941") == Decimal("-633.70")
    assert "633,70" in wages.summary(form, slip)


@pytest.mark.parametrize("offset, loan", [("501", "500"), ("950", "2000")])
def test_offset_cannot_exceed_the_loan_or_net_pay(offset, loan):
    with pytest.raises(tr.TulorekisteriError):
        wages.prepare(a_form(loan_offset=Decimal(offset)), Decimal(loan))


def test_repeated_or_unclear_report_is_warned_about(tmp_path):
    slip = wages.prepare(a_form(), Decimal(0))
    assert wages.warnings_for(slip) == []
    entry = {"type": "palkka", "payment_date": "2027-01-29", "start": "2027-01-01", "end": "2027-01-31", "cash": "1000.00"}
    tr.append_log(2027, {**entry, "sent": False, "error": "aikakatkaisu"})
    assert "epäselväksi" in wages.warnings_for(slip)[0]
    tr.append_log(2027, {**entry, "sent": True})
    tr.append_log(2027, {"type": "erillisilmoitus", "month": "2027-01", "sent": True})
    assert len(wages.warnings_for(slip)) == 3


def test_interrupted_send_leaves_an_unsent_log_entry(monkeypatch):
    class Broken:
        def __init__(self, *_args):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            pass

        def send_wage_report(self, _root):
            raise tr.TulorekisteriError("aikakatkaisu")

    monkeypatch.setattr(tr, "Client", Broken)
    slip = wages.prepare(a_form(), Decimal(0))
    with pytest.raises(tr.TulorekisteriError):
        tr.send_wage(slip, send=True)
    log = tr.load_log(2027)
    assert [(e["sent"], e["error"]) for e in log] == [(False, "aikakatkaisu")]


@pytest.mark.asyncio
async def test_form_validates_and_returns_the_wage():
    class Host(App):
        result = "unset"

        def on_mount(self):
            self.push_screen(A.WageModal("2027", "Matti", Decimal("12.50")), lambda r: setattr(self, "result", r))

    async with Host().run_test(size=(120, 45)) as pilot:
        await pilot.pause()
        form = pilot.app.screen

        def put(**values):
            for key, value in values.items():
                form.query_one(f"#wage-{key}", Input).value = value

        put(date="31.12.2026", start="01.01.2027", end="31.01.2027", gross="1000")
        await pilot.press("ctrl+s")
        assert pilot.app.result == "unset"
        put(date="29.01.2027", percent="6,5", offset="12,50")
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert pilot.app.result == a_form(loan_offset=Decimal("12.50"))


class FlowHost(App):
    """Lähetysvaihe oikealla sovelluskoodilla ilman koko sovellusta."""

    _run_wage = A.BookkeepingApp._run_wage
    selected_year = "2027"
    tasmauttaja = None

    def __init__(self):
        super().__init__()
        self.messages, self.rebuilds = [], 0

    def notify(self, message, **_kw):
        self.messages.append(message)

    def run_rebuild(self):
        self.rebuilds += 1


@pytest.mark.asyncio
@pytest.mark.parametrize("accepted", [True, False])
async def test_wage_is_booked_and_drafted_only_after_acceptance(tmp_path, monkeypatch, accepted):
    import webbrowser

    import wise_drafts
    import wise_payments

    (tmp_path / "2027").mkdir()
    drafts = []
    status = SimpleNamespace(ok=accepted, unclear=False, status=3, errors=["virhe"], invalid=[])
    monkeypatch.setattr(A, "dir_path", str(tmp_path))
    monkeypatch.setattr(tr, "send_wage", lambda slip, send: ({"report_id": "PT-1"}, status, ""))
    monkeypatch.setattr(wise_payments, "create_owner_draft",
                        lambda amount, *a: drafts.append(amount) or {"review_url": "x"})
    monkeypatch.setattr(wise_drafts, "remember", lambda *a: None)
    monkeypatch.setattr(webbrowser, "open", lambda url: None)

    form = a_form(loan_offset=Decimal("35.00"))
    slip = wages.prepare(form, Decimal(35))
    async with FlowHost().run_test() as pilot:
        pilot.app._run_wage(form, slip, "2027", "Matti")
        await pilot.app.workers.wait_for_complete()
        await pilot.pause()
        assert pilot.app.rebuilds == (1 if accepted else 0)
    assert drafts == ([Decimal("900.00")] if accepted else [])
    assert len(ib.read_journal(str(tmp_path / "2027" / "päiväkirja.csv"))) == (7 if accepted else 0)
    assert json.dumps(tr.load_log(2027)) == "[]"


@pytest.mark.parametrize("basis, measure", [("net", lambda s: s.net_pay), ("cost", wages.company_cost)])
@pytest.mark.parametrize("phone", ["0", "20"])
def test_wage_is_solved_from_net_or_total_cost(basis, measure, phone):
    target = Decimal("3310.35")
    slip = wages.prepare(a_form(basis=basis, amount=target, phone_benefit=Decimal(phone)), Decimal(0))
    assert Decimal(0) <= target - measure(slip) <= Decimal("0.01")
    assert measure(wages._with_gross(slip, slip.cash + Decimal("0.01"))) > target


def test_net_target_works_over_the_tax_card_income_limit(monkeypatch):
    card = {"percent": Decimal("6.5"), "income_limit": Decimal(1000), "additional_percent": Decimal(35), "valid_from": None}
    monkeypatch.setattr(tr, "fetch_tax_card", lambda *_a: card)
    slip = wages.prepare(a_form(percent=None, basis="net", amount=Decimal("1585.00")), Decimal(0))
    assert (slip.cash, slip.net_pay) == (Decimal("2000.00"), Decimal("1585.00"))


def test_profit_effect_uses_the_tax_rate_of_the_year():
    slip = wages.prepare(a_form(), Decimal(0))
    position = {"profit": Decimal(2000), "taxable": Decimal(2500)}
    text = wages.profit_effect(slip, position, 2027).replace("\u00a0", " ")
    assert "18 %" in text
    assert "450,00" in text  # 2500 x 18 %
    assert "981,30" in text  # 2000 - 1000 - 18,70
    assert "20 %" in wages.profit_effect(slip, position, 2026)
    assert "tappiolle" in wages.profit_effect(slip, {"profit": Decimal(5), "taxable": Decimal(5)}, 2027)


NO_RESULT = b"<r><StatusResponse><DeliveryDataStatus>1</DeliveryDataStatus></StatusResponse></r>"


@pytest.mark.parametrize("answer", [b"<html><br>huolto", NO_RESULT])
def test_unreadable_or_missing_result_warns_on_the_next_try(monkeypatch, answer):
    class Fake:
        last_signed = tr.etree.Element("x")

        def __init__(self, *_args):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            pass

        def send_wage_report(self, _root):
            return tr.parse_status(answer)

    monkeypatch.setattr(tr, "Client", Fake)
    slip = wages.prepare(a_form(), Decimal(0))
    try:
        _, status, _ = tr.send_wage(slip, send=True)
        assert status.unclear and not status.ok
    except tr.TulorekisteriError:
        pass
    assert "epäselväksi" in wages.warnings_for(slip)[0]


@pytest.mark.asyncio
async def test_h_flow_shows_the_calculation_and_sends_nothing_when_declined(tmp_path, monkeypatch):
    sent = []

    class Host(FlowHost):
        action_pay_wage = A.BookkeepingApp.action_pay_wage
        _prepare_wage = A.BookkeepingApp._prepare_wage
        _wage_context = A.BookkeepingApp._wage_context
        _run_wage = lambda self, *a: sent.append(a)

    monkeypatch.setattr(A, "dir_path", str(tmp_path))
    async with Host().run_test(size=(120, 50)) as pilot:
        pilot.app.action_pay_wage(a_form())
        await pilot.pause()
        assert isinstance(pilot.app.screen, A.WageModal)
        await pilot.press("ctrl+s")
        await pilot.app.workers.wait_for_complete()
        await pilot.pause()
        assert isinstance(pilot.app.screen, A.ConfirmSendModal)
        pilot.app.screen.dismiss(False)
        await pilot.pause()
        form = pilot.app.screen
        assert isinstance(form, A.WageModal)
        assert form.query_one("#wage-gross", Input).value == "1000,00"
    assert sent == []
