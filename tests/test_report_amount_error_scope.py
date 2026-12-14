"""Malformed numeric text may fall back, internal arithmetic bugs may not."""
from decimal import Decimal

import pytest

import reports


def row(**values):
    return {'Tili': '3000 Synthetic sales', **values}


def test_internal_amount_error_is_not_zero_sales(monkeypatch):
    def broken(value):
        raise RuntimeError('synthetic amount bug')

    # Build group zero values normally, then fail only on the actual row value.
    original = Decimal
    monkeypatch.setattr(reports, 'Decimal', lambda value: broken(value) if value == '123.45' else original(value))
    with pytest.raises(RuntimeError, match='synthetic amount bug'):
        reports.calculate_pl_from_journal_rows([row(Kredit='123.45')])


def test_invalid_primary_numeric_text_retains_alternate_column():
    result = reports.calculate_pl_from_journal_rows([row(Kredit='invalid', **{'Kredit €': '123,45'})])
    assert result['tulos'] == Decimal('123.45')


def test_invalid_numeric_text_keeps_existing_zero_fallback():
    result = reports.calculate_pl_from_journal_rows([row(Kredit='invalid')])
    assert result['tulos'] == 0
