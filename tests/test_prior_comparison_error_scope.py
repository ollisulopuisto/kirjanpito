"""Prior comparison inputs may be unavailable, but internal errors must surface."""
import csv

import pytest

import rebuild_accounting as rebuild


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(rebuild, 'root_dir', str(tmp_path))
    monkeypatch.setenv('KIRJANPITO_ROOT', str(tmp_path))
    monkeypatch.setattr(rebuild, 'resolve_previous_period', lambda *args: (None, False))
    (tmp_path / '2025').mkdir()
    (tmp_path / '2024').mkdir()
    (tmp_path / '2024/päiväkirja.csv').write_text('synthetic')
    (tmp_path / '2025/päiväkirja.csv').write_text(
        'Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n'
        '01.03.2025;SYN/25;4000 Synthetic;Synthetic;10,00;\n'
        '01.03.2025;SYN/25;2871 Synthetic;Synthetic;;10,00\n')
    (tmp_path / 'rebuild_config.json').write_text('{}')
    return tmp_path


def test_internal_prior_journal_reader_error_surfaces(root, monkeypatch):
    def broken(path):
        raise RuntimeError('synthetic reader bug')

    monkeypatch.setattr(rebuild, 'read_prior_journal', broken)
    with pytest.raises(RuntimeError, match='synthetic reader bug'):
        rebuild.main('2025', finalize=True)
    assert not (root / '2025/locked').exists()


@pytest.mark.parametrize('error', [OSError('synthetic storage'), csv.Error('synthetic CSV')])
def test_expected_prior_read_failure_warns(root, monkeypatch, capsys, error):
    def broken(path):
        raise error

    monkeypatch.setattr(rebuild, 'read_prior_journal', broken)
    rebuild.main('2025')
    assert 'synthetic' in capsys.readouterr().out


def test_internal_prior_date_error_not_silently_omitted_from_ytd(root, monkeypatch):
    monkeypatch.setattr(rebuild, 'read_prior_journal', lambda path:
        [{'Pvm': 'synthetic prior date', 'Tili': '3000 Synthetic', 'Kredit €': '10,00'}])
    original = rebuild.parse_date

    def parsed(value):
        if value == 'synthetic prior date':
            raise RuntimeError('synthetic date bug')
        return original(value)

    monkeypatch.setattr(rebuild, 'parse_date', parsed)
    with pytest.raises(RuntimeError, match='synthetic date bug'):
        rebuild.main('2025', finalize=True)
    assert not (root / '2025/locked').exists()
