"""Register dialogs refuse expected input/I/O errors, not internal failures."""
from types import SimpleNamespace

import pytest

import app
import sales_invoice_registry as registry

CASES = [
    (app.SalesClientModal.save_pressed, 'add_client', '#sales-client-status'),
    (app.SalesCatalogItemModal.on_save, 'add_item', '#sales-item-status'),
]


def dialog(values=None):
    messages, dismissed = [], []
    fields = {'#client-name': 'Synthetic', '#item-description': 'Synthetic',
              '#item-price': '12.34', '#item-vat': '25.5', '#item-unit': 'kpl'}
    fields.update(values or {})

    def query(selector, kind):
        return SimpleNamespace(value=fields.get(selector, ''), update=messages.append)

    return SimpleNamespace(query_one=query, dismiss=dismissed.append, FIELDS=app.SalesClientModal.FIELDS,
                           client=None, item=None), messages, dismissed


@pytest.mark.parametrize('handler,method,status', CASES)
def test_internal_register_error_surfaces(monkeypatch, handler, method, status):
    def broken(*args, **kwargs):
        raise RuntimeError('synthetic register bug')

    monkeypatch.setattr(registry, method, broken)
    subject, messages, dismissed = dialog()
    with pytest.raises(RuntimeError, match='synthetic register bug'):
        handler(subject)
    assert not messages and not dismissed


@pytest.mark.parametrize('handler,method,status', CASES)
@pytest.mark.parametrize('error', [ValueError('synthetic validation'), OSError('synthetic storage')])
def test_expected_register_error_never_dismisses(monkeypatch, handler, method, status, error):
    def broken(*args, **kwargs):
        raise error

    monkeypatch.setattr(registry, method, broken)
    subject, messages, dismissed = dialog()
    handler(subject)
    assert 'synthetic' in messages[-1]
    assert not dismissed


@pytest.mark.parametrize('value', ['invalid', 'NaN', '-1'])
def test_bad_price_never_reaches_register(monkeypatch, value):
    saved = []
    monkeypatch.setattr(registry, 'add_item', lambda *a, **kw: saved.append(a))
    subject, messages, dismissed = dialog({'#item-price': value})
    app.SalesCatalogItemModal.on_save(subject)
    assert messages and not saved and not dismissed


@pytest.mark.parametrize('handler,method,status', CASES)
def test_synthetic_register_save_and_callback(tmp_path, monkeypatch, handler, method, status):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    subject, messages, dismissed = dialog()
    handler(subject)
    assert not messages and len(dismissed) == 1
    result = registry.load_registry(tmp_path)
    group = 'clients' if method == 'add_client' else 'items'
    assert result[group] == dismissed
