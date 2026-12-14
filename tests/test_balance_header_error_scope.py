"""Malformed legacy dates may omit a header year, internal errors may not."""
import csv

import pytest

import reports


@pytest.mark.parametrize('rows,expected', [([], '31.12'), ([{}], '31.12'),
    ([{'Pvm': None}], '31.12'), ([{'Pvm': 123}], '31.12'),
    ([None], '31.12'), ([{'Pvm': '01.03.2025'}], '31.12.2025')])
def test_legacy_header_fallback(tmp_path, rows, expected):
    path = tmp_path / 'bs.csv'
    reports.export_reports(rows, {}, {}, tmp_path / 'pl.csv', path)
    with path.open() as stream:
        header = next(csv.reader(stream, delimiter=';'))
    assert header == ['', expected]


def test_internal_mapping_error_is_not_an_undated_report(tmp_path):
    class BrokenRow(dict):
        def __getitem__(self, key):
            raise RuntimeError('synthetic row bug')

        def get(self, key, default=None):
            raise RuntimeError('synthetic row bug')

    with pytest.raises(RuntimeError, match='synthetic row bug'):
        reports.export_reports([BrokenRow()], {}, {}, tmp_path / 'pl.csv', tmp_path / 'bs.csv')
