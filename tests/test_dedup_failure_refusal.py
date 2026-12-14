"""Deduplication must not continue after a failed date/impact calculation."""
import pytest

import rebuild_accounting as rebuild


@pytest.mark.parametrize('error', [RuntimeError('synthetic date bug'), ValueError('synthetic bad date')])
def test_dedup_date_failure_stops_before_current_outputs(tmp_path, monkeypatch, error):
    monkeypatch.setattr(rebuild, 'root_dir', str(tmp_path))
    monkeypatch.setenv('KIRJANPITO_ROOT', str(tmp_path))
    year = tmp_path / '2025'
    year.mkdir()
    (tmp_path / 'rebuild_config.json').write_text('{}')
    (year / 'päiväkirja.csv').write_text(
        'Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n'
        '01.03.2025;SYN/25;4000 Synthetic;Synthetic;10,00;\n'
        '01.03.2025;SYN/25;2871 Synthetic;Synthetic;;10,00\n')
    original = rebuild.parse_date
    calls = []

    def parsed(value):
        calls.append(value)
        if len(calls) == 1:
            raise error
        return original(value)

    monkeypatch.setattr(rebuild, 'parse_date', parsed)
    with pytest.raises(type(error), match='synthetic'):
        rebuild.main('2025', finalize=True)
    assert len(calls) == 1
    assert not (year / 'päiväkirja_cleaned.csv').exists()
    assert not (tmp_path / 'accounting.db').exists()
    assert not (year / 'locked').exists()
