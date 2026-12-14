"""Present order details cannot silently disappear from the revenue split."""
import pytest

import parsers
import rebuild_accounting as rebuild


@pytest.mark.parametrize('error', [RuntimeError('synthetic parser bug'), ValueError('synthetic date error'), OSError('synthetic read failure')])
def test_failed_order_details_stop_before_accounting_output(tmp_path, monkeypatch, error):
    monkeypatch.setattr(rebuild, 'root_dir', str(tmp_path))
    monkeypatch.setenv('KIRJANPITO_ROOT', str(tmp_path))
    year = tmp_path / '2025'
    year.mkdir()
    (tmp_path / 'rebuild_config.json').write_text('{}')
    (year / 'päiväkirja.csv').write_text('Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n')
    (year / 'sc-synthetic.csv').write_text('synthetic')

    def broken(path):
        raise error

    monkeypatch.setattr(parsers, 'parse_supporting_cast_orders', broken)
    with pytest.raises(type(error), match='synthetic'):
        rebuild.main('2025', finalize=True)
    assert not (year / 'päiväkirja_cleaned.csv').exists()
    assert not (tmp_path / 'accounting.db').exists()
    assert not (year / 'locked').exists()
