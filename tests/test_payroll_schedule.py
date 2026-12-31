"""Erillisilmoituksen automaattinen lähetys."""

import datetime as dt
from types import SimpleNamespace

import pytest

import payroll_schedule as ps
import tulorekisteri as tr


@pytest.fixture
def register(tmp_path, monkeypatch):
    monkeypatch.setattr(tr, "log_path", lambda year: str(tmp_path / f"{year}.json"))
    sent = []

    def send(year, month, sotu, _send):
        sent.append((year, month, str(sotu)))
        tr.append_log(year, {"type": "erillisilmoitus", "month": f"{year}-{month:02d}", "sotu": str(sotu), "sent": True})
        return sotu, SimpleNamespace(ok=True, status=3), ""

    return SimpleNamespace(send=send, sent=sent)


def wage(day, sotu="19.10", sent=True):
    tr.append_log(int(day[:4]), {"type": "palkka", "payment_date": day, "withholding": "65", "sotu": sotu, "sent": sent})


def run(register, day, check=lambda: None, send=None):
    return ps.run(dt.date.fromisoformat(day), send=send or register.send, check=check)


def test_december_is_sent_once_in_january_with_all_wages(register):
    wage("2026-12-07")
    wage("2026-12-31", "62.04")
    assert run(register, "2026-12-31") == []
    assert run(register, "2027-01-02") == []
    assert [ok for ok, _ in run(register, "2027-01-03")] == [True]
    assert run(register, "2027-01-04") == []
    assert register.sent == [(2026, 12, "81.14")]


def test_nothing_is_sent_without_reported_wages(register):
    assert run(register, "2027-02-03") == []
    wage("2027-01-15", sent=False)
    assert run(register, "2027-02-03") == []
    assert register.sent == []


def test_connection_failure_is_retried_but_unclear_send_is_not(register):
    wage("2027-01-15")

    def fail(*_args):
        raise tr.TulorekisteriError("aikakatkaisu")

    assert "huomenna" in run(register, "2027-02-03", check=fail)[0][1]
    assert run(register, "2027-02-04", send=fail)[0][0] is False
    assert "Tarkista" in run(register, "2027-02-05")[0][1]
    assert register.sent == []


def test_wage_reported_after_the_summary_raises_an_alert(register):
    wage("2027-01-15")
    run(register, "2027-02-03")
    wage("2027-01-31", "5.00")
    result = run(register, "2027-02-04")
    assert result[0][0] is False
    assert "24.10" in result[0][1]
    assert len(register.sent) == 1
