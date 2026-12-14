"""A rejected numeric line must not change invoice rows or positional keys."""
from decimal import Decimal
from types import SimpleNamespace

import pytest

import app
import models


def dialog(quantity='1', price='12.34'):
    messages, refreshes = [], []
    fields = {'#sales-item-select': 'synthetic', '#sales-item-quantity': quantity}
    row = {'id': 'synthetic', 'kuvaus': 'Synthetic', 'hinta': price, 'alv': '25.5'}
    subject = SimpleNamespace(registry={'items': [row]}, invoice_rows=[], next_line_key=7,
        query_one=lambda selector, kind: SimpleNamespace(value=fields.get(selector), update=messages.append),
        refresh_invoice_lines=lambda: refreshes.append(True))
    return subject, messages, refreshes


def test_internal_model_error_is_not_bad_input(monkeypatch):
    def broken(**kwargs):
        raise RuntimeError('synthetic model bug')

    monkeypatch.setattr(models, 'SalesInvoiceRow', broken)
    subject, messages, refreshes = dialog()
    with pytest.raises(RuntimeError, match='synthetic model bug'):
        app.SalesInvoiceModal.add_line_pressed(subject)
    assert not subject.invoice_rows and subject.next_line_key == 7
    assert not messages and not refreshes


@pytest.mark.parametrize('quantity,price', [('invalid', '1'), ('0', '1'), ('NaN', '1'), ('1', '1e999999')])
def test_invalid_numeric_line_has_no_side_effects(quantity, price):
    subject, messages, refreshes = dialog(quantity, price)
    app.SalesInvoiceModal.add_line_pressed(subject)
    assert messages and not subject.invoice_rows
    assert subject.next_line_key == 7 and not refreshes


def test_valid_line_flows_to_display_and_invoice_payload():
    subject, messages, refreshes = dialog('2', '12.34')
    app.SalesInvoiceModal.add_line_pressed(subject)
    assert subject.next_line_key == 8 and refreshes == [True]
    assert messages == ['']
    line, = subject.invoice_rows
    assert line['key'] == '7'
    assert line['yhteensa'] == Decimal('30.97')
    payload = {key: line[key] for key in ('kuvaus', 'maara', 'yksikko', 'hinta', 'alv')}
    assert payload == {'kuvaus': 'Synthetic', 'maara': '2', 'yksikko': 'kpl', 'hinta': '12.34', 'alv': '25.5'}
