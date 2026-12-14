"""Unreadable PDFs are row errors; internal parser bugs must stay visible."""
from types import SimpleNamespace

import pytest
from pdfminer.psexceptions import PSException
from pdfplumber.utils.exceptions import PdfminerException
from pypdfium2 import PdfiumError

import app
import pdf_parser
import receipt_cache
import receipt_ledger


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    monkeypatch.setenv('KIRJANPITO_ROOT', str(tmp_path))
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    monkeypatch.setattr(receipt_ledger, 'load_skips', dict)
    monkeypatch.setattr(receipt_ledger, 'load_ledger_entries', list)
    monkeypatch.setattr(receipt_cache, 'load', dict)
    monkeypatch.setattr(receipt_cache, 'save', lambda *a: None)


@pytest.mark.parametrize('mode', ['scan', 'open'])
def test_internal_parser_bug_surfaces(tmp_path, monkeypatch, mode):
    (tmp_path / 'synthetic.pdf').write_bytes(b'synthetic')

    def broken(*args, **kwargs):
        raise RuntimeError('synthetic parser bug')

    monkeypatch.setattr(pdf_parser, 'parse_pdf_invoice', broken)
    notices = []
    fake = SimpleNamespace(notify=lambda *a, **kw: notices.append(a),
        call_from_thread=lambda f, *a, **kw: f(*a, **kw),
        show_receipt_modal=lambda *a: pytest.fail('invalid invoice opened'))
    with pytest.raises(RuntimeError, match='synthetic parser bug'):
        if mode == 'scan':
            app.scan_receipt_folder(str(tmp_path), str(tmp_path / 'missing.csv'))
        else:
            app.BookkeepingApp.open_receipt.__wrapped__(fake, 'synthetic.pdf')
    assert not notices


@pytest.mark.parametrize('error', [OSError('synthetic I/O'), ValueError('synthetic input'), PSException('synthetic PDF'), PdfminerException('synthetic wrapped PDF'), PdfiumError('synthetic render')])
@pytest.mark.parametrize('mode', ['scan', 'open'])
def test_expected_pdf_error_is_refused(tmp_path, monkeypatch, error, mode):
    (tmp_path / 'synthetic.pdf').write_bytes(b'synthetic')

    def broken(*args, **kwargs):
        raise error

    monkeypatch.setattr(pdf_parser, 'parse_pdf_invoice', broken)
    if mode == 'scan':
        rows = app.scan_receipt_folder(str(tmp_path), str(tmp_path / 'missing.csv'))
        assert len(rows) == 1 and 'lukuvirhe' in rows[0]['status']
    else:
        notices = []
        fake = SimpleNamespace(notify=lambda *a, **kw: notices.append(kw),
            call_from_thread=lambda f, *a, **kw: f(*a, **kw),
            show_receipt_modal=lambda *a: pytest.fail('invalid invoice opened'))
        app.BookkeepingApp.open_receipt.__wrapped__(fake, 'synthetic.pdf')
        assert notices[-1]['severity'] == 'error'
