"""Internal report failures must prevent final locking, not look successful."""
import pytest

import rebuild_accounting as rebuild
import reports


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(rebuild, 'root_dir', str(tmp_path))
    monkeypatch.setenv('KIRJANPITO_ROOT', str(tmp_path))
    monkeypatch.setattr(rebuild, 'resolve_previous_period', lambda *args: (None, False))
    (tmp_path / '2025').mkdir()
    (tmp_path / '2024').mkdir()
    (tmp_path / '2024/pääkirja_cleaned.csv').write_text('synthetic')
    (tmp_path / '2025/päiväkirja.csv').write_text('Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n')
    (tmp_path / 'rebuild_config.json').write_text('{}')
    return tmp_path


@pytest.mark.parametrize('stage', ['read_prior_ledger', 'generate_statement', 'calculate_tax_report', 'export_missing_receipts_report'])
def test_internal_report_failure_surfaces_before_lock(root, monkeypatch, stage):
    monkeypatch.setattr(rebuild, 'read_prior_ledger', lambda *a: [])

    def broken(*args, **kwargs):
        raise RuntimeError('synthetic report bug')

    monkeypatch.setattr(reports if stage == 'export_missing_receipts_report' else rebuild, stage, broken)
    with pytest.raises(RuntimeError, match='synthetic report bug'):
        rebuild.main('2025', finalize=True)
    assert not (root / '2025/locked').exists()


@pytest.mark.parametrize('stage', ['generate_statement', 'calculate_tax_report', 'export_missing_receipts_report'])
def test_expected_report_storage_error_warns(root, monkeypatch, capsys, stage):
    monkeypatch.setattr(rebuild, 'read_prior_ledger', lambda *a: [])

    def broken(*args, **kwargs):
        raise OSError('synthetic report storage')

    monkeypatch.setattr(reports if stage == 'export_missing_receipts_report' else rebuild, stage, broken)
    rebuild.main('2025')
    assert 'synthetic report storage' in capsys.readouterr().out
