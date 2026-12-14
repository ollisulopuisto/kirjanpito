"""Do not turn a broken CSV reader into an empty, balanced-looking ledger."""
from io import StringIO

import pytest

import parsers


def test_reader_programming_failure_is_not_an_empty_balance(monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError('reader programming error')
    monkeypatch.setattr(parsers.csv, 'reader', broken)
    with pytest.raises(RuntimeError, match='reader programming error'):
        parsers.parse_balance_sheet(StringIO('1910 Pankki;10,00\n'))


def test_invalid_balance_stream_is_not_reported_as_empty():
    with pytest.raises(TypeError):
        parsers.parse_balance_sheet(None)


def test_empty_balance_stream_is_empty():
    assert parsers.parse_balance_sheet(StringIO('')) == []
