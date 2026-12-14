"""Run the annual VAT export against a synthetic, isolated accounting root."""
import csv
import json
import shutil
from pathlib import Path

import pytest

import rebuild_accounting as rebuild


def csv_by_key(path):
    with path.open(encoding='utf-8', newline='') as handle:
        return {row[0]: row[1:] for row in list(csv.reader(handle, delimiter=';'))[1:]}


@pytest.mark.parametrize('finalize', [False, True])
def test_annual_vat_review_keeps_booked_amounts(tmp_path, monkeypatch, finalize):
    monkeypatch.setenv('KIRJANPITO_ROOT', str(tmp_path))
    monkeypatch.setattr(rebuild, 'root_dir', str(tmp_path))
    shutil.copy(Path(rebuild.__file__).with_name('tilikartta.csv'), tmp_path / 'tilikartta.csv')
    (tmp_path / 'rebuild_config.json').write_text('{}', encoding='utf-8')
    year = tmp_path / '2026'
    year.mkdir()
    journal = year / 'päiväkirja.csv'
    journal.write_text(
        'Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n'
        '01.02.2026;ML99/26;1701 Myyntisaamiset;Testilasku;0,28;0,00\n'
        '01.02.2026;ML99/26;3000 Myynti;Testilasku;0,00;0,25\n'
        '01.02.2026;ML99/26;2939 ALV;Testilasku;0,00;0,03\n'
        '02.02.2026;T44/26;2939 ALV;Testikorjaus;0,05;0,00\n'
        '02.02.2026;T44/26;1701 Myyntisaamiset;Testikorjaus;0,00;0,05\n', encoding='utf-8')
    original = journal.read_bytes()
    (year / 'alv_vahvistetut_kannat.json').write_text(json.dumps({
        'ML99/26': {'date': '01.02.2026', 'net': '0.25', 'source': 'Testilasku', 'vat_by_rate': {'13.5': '0.03'}},
    }), encoding='utf-8')

    rebuild.main(year='2026', finalize=finalize)

    review = csv_by_key(year / 'raportit/alv_tarkistettavat.csv')
    assert set(review) == {'T44/26'}
    assert review['T44/26'][-1] == 'Ei myyntirivejä'
    vat = csv_by_key(year / 'raportit/alv_cleaned.csv')
    assert vat['301_14'][-1] == '0.03'
    # The safe CSV writer prefixes strings beginning with a minus sign.
    assert vat['301_standard'][-1].lstrip("'") == '-0.05'
    assert vat['301'][-1].lstrip("'") == vat['308'][-1].lstrip("'") == '-0.02'
    assert journal.read_bytes() == original
    with (year / 'päiväkirja_cleaned.csv').open(encoding='utf-8', newline='') as handle:
        cleaned = list(csv.DictReader(handle, delimiter=';'))
    tax_rows = {r['Tosite']: (r['Debet €'], r['Kredit €']) for r in cleaned if r['Tili'].startswith('2939')}
    sale_id, correction_id = ('1/26', '2/26') if finalize else ('ML99/26', 'T44/26')
    assert tax_rows == {sale_id: ('', '0,03'), correction_id: ('0,05', '')}
