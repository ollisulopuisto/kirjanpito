"""Malformed input is not the same as an internal decimal-conversion bug."""
from decimal import Decimal

import pytest

import budget
import financial_statement
import parsers
import rebuild_accounting


@pytest.mark.parametrize('module,call', [
    (budget, lambda: budget.parse_decimal('12.34')),
    (financial_statement, lambda: financial_statement.get_debit_credit({'Debet': '12.34'})),
    (parsers, lambda: parsers._wise_decimal('12.34')),
    (rebuild_accounting, lambda: rebuild_accounting.parse_decimal('12.34')),
])
def test_internal_decimal_error_is_not_success_looking_zero(module, call, monkeypatch):
    class BrokenDecimal(Decimal):
        def __new__(cls, value='0'):
            if value == '12.34':
                raise RuntimeError('conversion programming error')
            return super().__new__(cls, value)
    monkeypatch.setattr(module, 'Decimal', BrokenDecimal)
    with pytest.raises(RuntimeError, match='conversion programming error'):
        call()


@pytest.mark.parametrize('value', ['not money', '', None, '1 234,56'])
def test_expected_invalid_decimal_fallbacks_remain(value):
    expected = Decimal('1234.56') if value == '1 234,56' else Decimal('0.00')
    assert budget.parse_decimal(value) == expected
    assert rebuild_accounting.parse_decimal(value) == expected


def test_wise_invalid_amount_stays_absent():
    assert parsers._wise_decimal('not money') is None
    assert parsers._wise_decimal('Infinity') is None
    assert parsers._wise_decimal('12.345') == Decimal('12.34')
