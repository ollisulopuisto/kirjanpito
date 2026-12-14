"""An internal metadata failure must not silently file in the fallback year."""
from types import SimpleNamespace

import pytest

import maventa_client
import retention


def test_internal_metadata_failure_never_falls_back_to_other_year(tmp_path, monkeypatch):
    def broken(meta):
        raise RuntimeError('synthetic metadata bug')

    monkeypatch.setattr(maventa_client, 'invoice_from_metadata', broken)
    client = SimpleNamespace(
        list_incoming_invoices=lambda **kw: [{'id': 'synthetic', 'date': '2025-01-01'}],
        download_finvoice=lambda *a, **kw: b'<Synthetic/>',
        download_pdf=lambda *a, **kw: None,
    )
    with pytest.raises(RuntimeError, match='synthetic metadata bug'):
        retention.archive_incoming(client, str(tmp_path), fallback_year='2026')
    assert list(tmp_path.iterdir()) == []
