"""An invalid config must not reach receipt booking."""
from types import SimpleNamespace

import pytest

import app


@pytest.mark.parametrize('content', ['{broken', 'null', '[]'])
def test_invalid_config_never_opens_receipt_modal(tmp_path, monkeypatch, content):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    (tmp_path / 'rebuild_config.json').write_text(content)
    opened, notices = [], []
    subject = SimpleNamespace(push_screen=lambda *a: opened.append(a),
        notify=lambda *a, **kw: notices.append((a, kw)), selected_year='2025',
        journal_path=lambda: 'synthetic.csv', browser_vouchers=[])
    app.BookkeepingApp.show_receipt_modal(subject, 'synthetic.pdf', SimpleNamespace())
    assert not opened and notices[-1][1]['severity'] == 'error'


def test_internal_reader_error_surfaces(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    (tmp_path / 'rebuild_config.json').write_text('{}')

    def broken(*args):
        raise RuntimeError('synthetic config bug')

    monkeypatch.setattr(app.json, 'load', broken)
    subject = SimpleNamespace(notify=lambda *a, **kw: None)
    with pytest.raises(RuntimeError, match='synthetic config bug'):
        app.BookkeepingApp.show_receipt_modal(subject, 'synthetic.pdf', None)
