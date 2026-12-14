"""An internal fiscal resolver failure must not become calendar-year routing."""
import datetime

import pytest

import fiscal_year
import sales_invoice


@pytest.mark.parametrize('error', [RuntimeError('synthetic resolver bug'), ValueError('synthetic invalid fiscal config')])
def test_fiscal_resolution_failure_is_not_calendar_fallback(monkeypatch, error):
    def broken(day):
        raise error

    monkeypatch.setattr(fiscal_year, 'label_for_date', broken)
    with pytest.raises(type(error), match='synthetic'):
        sales_invoice._fiscal_year(datetime.date(2025, 3, 1))


def test_missing_fiscal_label_keeps_calendar_default(monkeypatch):
    monkeypatch.setattr(fiscal_year, 'label_for_date', lambda day: None)
    assert sales_invoice._fiscal_year(datetime.date(2025, 3, 1)) == '2025'
