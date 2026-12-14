"""Non-string Maventa metadata must not abort the archive run (FIND-kirjanpito-112-1)."""
from types import SimpleNamespace

import retention


def test_nonstring_metadata_falls_back_and_later_invoices_are_archived(tmp_path):
    metas = [
        {'id': 'a1', 'number': 12345, 'date': '2025-03-01'},
        {'id': 'a2', 'number': 'B-2', 'date': '2025-04-01'},
    ]
    client = SimpleNamespace(
        list_incoming_invoices=lambda **kw: metas,
        download_finvoice=lambda *a, **kw: b'<Synthetic/>',
        download_pdf=lambda *a, **kw: None,
    )
    results = retention.archive_incoming(client, str(tmp_path), fallback_year='2026')
    assert [r.get('id') for r in results] == ['a1', 'a2']
    assert not any(r.get('error') for r in results)
    assert results[0]['year'] == '2026'
    assert results[1]['year'] == '2025'
    assert results[0]['sidecar']['maventa_metadata']['number'] == 12345
