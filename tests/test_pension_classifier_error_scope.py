"""A failed classifier must not silently select the default expense account."""
import pytest

import pdf_text_cache
import rebuild_accounting as rebuild


def test_internal_cache_load_error_propagates(tmp_path, monkeypatch):
    def broken():
        raise RuntimeError('synthetic cache bug')

    monkeypatch.setattr(pdf_text_cache, 'load', broken)
    with pytest.raises(RuntimeError, match='synthetic cache bug'):
        rebuild.check_pension_pdf_type(None, 100, 'Synthetic insurer', str(tmp_path))


def test_internal_pdf_error_propagates(tmp_path, monkeypatch):
    receipts = tmp_path / 'kuitit'
    receipts.mkdir()
    (receipts / 'synthetic.pdf').write_bytes(b'synthetic')
    monkeypatch.setattr(pdf_text_cache, 'load', dict)

    def broken(*args):
        raise RuntimeError('synthetic reader bug')

    monkeypatch.setattr(pdf_text_cache, 'text_of', broken)
    with pytest.raises(RuntimeError, match='synthetic reader bug'):
        rebuild.check_pension_pdf_type(None, 100, 'Synthetic insurer', str(tmp_path))
