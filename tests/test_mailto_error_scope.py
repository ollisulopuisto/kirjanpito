"""Only desktop-handler launch failures should become a mailto refusal."""
import datetime
import webbrowser
from decimal import Decimal
from types import SimpleNamespace

import pytest

import app


def subject(update):
    invoice = SimpleNamespace(invoice_number='SYN-1', seller_name='Synthetic',
        buyer_name='Example', total=Decimal('12.34'), currency='EUR',
        due_date=datetime.date(2025, 3, 1), reference_number='123',
        buyer_email='synthetic@example.invalid')
    return SimpleNamespace(invoice=invoice, pdf_path='synthetic.pdf',
        query_one=lambda *args: SimpleNamespace(update=update))


def test_browser_internal_error_surfaces(monkeypatch):
    def broken(url):
        raise RuntimeError('synthetic browser bug')

    monkeypatch.setattr(webbrowser, 'open', broken)
    with pytest.raises(RuntimeError, match='synthetic browser bug'):
        app.SalesInvoiceCreatedModal.open_mailto(subject(lambda text: None))


def test_status_widget_error_is_not_a_launch_failure(monkeypatch):
    calls = []

    def update(text):
        calls.append(text)
        if len(calls) == 1:
            raise RuntimeError('synthetic widget bug')

    monkeypatch.setattr(webbrowser, 'open', lambda url: True)
    with pytest.raises(RuntimeError, match='synthetic widget bug'):
        app.SalesInvoiceCreatedModal.open_mailto(subject(update))
    assert len(calls) == 1


@pytest.mark.parametrize('error', [OSError('synthetic launch'), webbrowser.Error('synthetic launch')])
def test_expected_launch_error_keeps_draft_link(monkeypatch, error):
    def broken(url):
        raise error

    messages = []
    monkeypatch.setattr(webbrowser, 'open', broken)
    app.SalesInvoiceCreatedModal.open_mailto(subject(messages.append))
    assert 'synthetic launch' in str(messages[-1])
    assert 'mailto:synthetic@example.invalid?' in str(messages[-1])


@pytest.mark.parametrize('opened', [False, True])
def test_launch_result_is_reported_without_sending(monkeypatch, opened):
    urls, messages = [], []

    def launch(url):
        urls.append(url)
        return opened

    monkeypatch.setattr(webbrowser, 'open', launch)
    app.SalesInvoiceCreatedModal.open_mailto(subject(messages.append))
    assert len(urls) == len(messages) == 1
    assert urls[0].startswith('mailto:synthetic@example.invalid?')
    assert ('Mailto-linkki' in str(messages[0])) is (not opened)
