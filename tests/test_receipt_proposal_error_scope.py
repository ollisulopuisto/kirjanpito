"""Failed proposal refresh must never retain the previously bookable proposal."""
from decimal import InvalidOperation
from types import SimpleNamespace

import pytest

import app
import invoice_booking


def dialog():
    messages = []
    fake = SimpleNamespace(proposal=object(), config={}, year='2025', journal_path='synthetic.csv',
        ledger_warning='old warning', query_one=lambda *a: object(), _value=lambda field: '',
        _invoice_from_fields=lambda: object(), _liability=lambda: '2871 Synthetic',
        _show_preview=lambda widget, text: messages.append(text),
        _ledger_warning=lambda invoice: '', _render_proposal=lambda p: 'synthetic preview')
    return fake, messages


def test_internal_proposal_bug_surfaces_with_stale_proposal_cleared(monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError('synthetic proposal bug')

    monkeypatch.setattr(invoice_booking, 'propose_voucher', broken)
    fake, messages = dialog()
    with pytest.raises(RuntimeError, match='synthetic proposal bug'):
        app.BookReceiptModal._rebuild(fake)
    assert fake.proposal is None and not messages


@pytest.mark.parametrize('error', [ValueError('synthetic input'), OSError('synthetic storage'), InvalidOperation('synthetic number')])
def test_expected_proposal_failure_clears_bookable_state(monkeypatch, error):
    def broken(*args, **kwargs):
        raise error

    monkeypatch.setattr(invoice_booking, 'propose_voucher', broken)
    fake, messages = dialog()
    app.BookReceiptModal._rebuild(fake)
    assert fake.proposal is None and messages


def test_internal_warning_error_cannot_leave_old_proposal(monkeypatch):
    monkeypatch.setattr(invoice_booking, 'propose_voucher', lambda *a, **kw: object())
    fake, messages = dialog()

    def broken(invoice):
        raise RuntimeError('synthetic warning bug')

    fake._ledger_warning = broken
    with pytest.raises(RuntimeError, match='synthetic warning bug'):
        app.BookReceiptModal._rebuild(fake)
    assert fake.proposal is None and not messages


def test_success_replaces_proposal_only_after_preflight(monkeypatch):
    proposal = object()
    monkeypatch.setattr(invoice_booking, 'propose_voucher', lambda *a, **kw: proposal)
    fake, messages = dialog()
    app.BookReceiptModal._rebuild(fake)
    assert fake.proposal is proposal and messages == ['synthetic preview']
