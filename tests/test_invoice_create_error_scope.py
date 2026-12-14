"""Internal create failures are not a promise that no invoice was written."""
from decimal import InvalidOperation
from types import SimpleNamespace

import pytest

import app
import sales_invoice


def dialog():
    messages, dismissed = [], []
    fields = {'#sales-client-select': 'synthetic', '#sales-invoice-due-days': '14',
        '#sales-invoice-date': '2025-03-01', '#sales-invoice-note': ''}
    fake = SimpleNamespace(draft_id=None, registry={'clients': [{'id': 'synthetic', 'nimi': 'Synthetic'}]},
        invoice_rows=[{'kuvaus': 'Synthetic', 'maara': '1', 'yksikko': 'kpl', 'hinta': '1', 'alv': '25.5'}],
        query_one=lambda selector, kind: SimpleNamespace(value=fields.get(selector), update=messages.append),
        dismiss=dismissed.append)
    return fake, messages, dismissed


def pipeline(monkeypatch):
    invoice = object()
    monkeypatch.setattr(sales_invoice, 'build_invoice', lambda *a, **kw: invoice)
    monkeypatch.setattr(sales_invoice, 'validate', lambda inv: ['synthetic warning'])
    monkeypatch.setattr(sales_invoice, 'save_invoice', lambda *a, **kw: {'pdf_path': 'synthetic.pdf'})
    return invoice


@pytest.mark.parametrize('stage', ['build_invoice', 'validate', 'save_invoice'])
def test_internal_create_error_surfaces(monkeypatch, stage):
    pipeline(monkeypatch)

    def broken(*args, **kwargs):
        raise RuntimeError('synthetic create bug')

    monkeypatch.setattr(sales_invoice, stage, broken)
    fake, messages, dismissed = dialog()
    with pytest.raises(RuntimeError, match='synthetic create bug'):
        app.SalesInvoiceModal.create_pressed(fake)
    assert not messages and not dismissed


@pytest.mark.parametrize('error', [ValueError('synthetic input'), OSError('synthetic storage'), InvalidOperation('synthetic numeric')])
def test_expected_create_failure_does_not_dismiss(monkeypatch, error):
    pipeline(monkeypatch)

    def broken(*args, **kwargs):
        raise error

    monkeypatch.setattr(sales_invoice, 'save_invoice', broken)
    fake, messages, dismissed = dialog()
    app.SalesInvoiceModal.create_pressed(fake)
    assert 'synthetic' in messages[-1] and not dismissed


def test_success_returns_same_invoice_artifacts_and_warnings(monkeypatch):
    invoice = pipeline(monkeypatch)
    fake, messages, dismissed = dialog()
    app.SalesInvoiceModal.create_pressed(fake)
    assert not messages
    assert dismissed == [{'invoice': invoice, 'result': {'pdf_path': 'synthetic.pdf'}, 'warnings': ['synthetic warning']}]
