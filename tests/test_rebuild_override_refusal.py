"""A rebuild may not silently omit a user's saved account corrections."""
import json

import pytest

import rebuild_accounting as rebuild


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(rebuild, 'root_dir', str(tmp_path))
    monkeypatch.setenv('KIRJANPITO_ROOT', str(tmp_path))
    year = tmp_path / '2025'
    year.mkdir()
    (year / 'päiväkirja.csv').write_text('Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n')
    (tmp_path / 'rebuild_config.json').write_text('{}')
    return year


@pytest.mark.parametrize('content,error', [('{broken', ValueError), ('null', TypeError),
    ('[]', TypeError), ('{"SYN-1":"invalid"}', TypeError)])
def test_bad_overrides_stop_before_journal_database_or_lock(root, content, error):
    path = root / 'rebuild_overrides.json'
    path.write_text(content)
    with pytest.raises(error):
        rebuild.main('2025', finalize=True)
    assert path.read_text() == content
    assert not (root / 'päiväkirja_cleaned.csv').exists()
    assert not (root.parent / 'accounting.db').exists()
    assert not (root / 'locked').exists()


def test_internal_override_read_bug_surfaces_before_output(root, monkeypatch):
    (root / 'rebuild_overrides.json').write_text('{}')
    original = json.load

    def load(handle, *args, **kwargs):
        if str(handle.name).endswith('rebuild_overrides.json'):
            raise RuntimeError('synthetic override bug')
        return original(handle, *args, **kwargs)

    monkeypatch.setattr(rebuild.json, 'load', load)
    with pytest.raises(RuntimeError, match='synthetic override bug'):
        rebuild.main('2025')
    assert not (root / 'päiväkirja_cleaned.csv').exists()
    assert not (root.parent / 'accounting.db').exists()
