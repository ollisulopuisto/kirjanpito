"""Missing statement template write failures must not be silent."""
import builtins

import pytest

import rebuild_accounting as rebuild


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(rebuild, 'root_dir', str(tmp_path))
    monkeypatch.setenv('KIRJANPITO_ROOT', str(tmp_path))
    (tmp_path / '2025').mkdir()
    (tmp_path / '2025/päiväkirja.csv').write_text('Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n')
    (tmp_path / 'rebuild_config.json').write_text('{}')
    return tmp_path


def fail_template_write(monkeypatch, error):
    original = builtins.open

    def opened(path, mode='r', *args, **kwargs):
        if str(path).endswith('tilinpaatos_pohja.txt') and 'w' in mode:
            raise error
        return original(path, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, 'open', opened)


def test_internal_template_error_surfaces(root, monkeypatch):
    fail_template_write(monkeypatch, RuntimeError('synthetic template bug'))
    with pytest.raises(RuntimeError, match='synthetic template bug'):
        rebuild.main('2025', finalize=True)
    assert not (root / '2025/locked').exists()


def test_template_storage_failure_reports_omission(root, monkeypatch, capsys):
    fail_template_write(monkeypatch, PermissionError('synthetic template storage'))
    rebuild.main('2025')
    assert 'synthetic template storage' in capsys.readouterr().out
    assert not (root / 'tilinpaatos_pohja.txt').exists()
