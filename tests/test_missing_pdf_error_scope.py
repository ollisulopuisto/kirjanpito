"""PDF I/O may fail independently, internal generator bugs must surface."""
import pytest
from reportlab.platypus import SimpleDocTemplate

import reports


def test_internal_pdf_build_error_surfaces_after_csv(tmp_path, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError('synthetic PDF bug')

    monkeypatch.setattr(SimpleDocTemplate, 'build', broken)
    csv_path = tmp_path / 'missing.csv'
    with pytest.raises(RuntimeError, match='synthetic PDF bug'):
        reports.export_missing_receipts_report([], csv_path, tmp_path / 'missing.pdf', '2025', 'Synthetic')
    assert csv_path.exists()


def test_pdf_storage_error_keeps_csv_and_reports_failure(tmp_path, monkeypatch, capsys):
    def broken(*args, **kwargs):
        raise OSError('synthetic PDF storage')

    monkeypatch.setattr(SimpleDocTemplate, 'build', broken)
    csv_path = tmp_path / 'missing.csv'
    reports.export_missing_receipts_report([], csv_path, tmp_path / 'missing.pdf', '2025', 'Synthetic')
    assert csv_path.exists()
    assert 'synthetic PDF storage' in capsys.readouterr().out
