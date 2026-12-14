from datetime import date

from journal_order import date_key


def _filter_voucher_by_date(pvm, start_date=None, end_date=None):
    """Replication of the filtering logic in app.py:populate_vouchers."""
    has_date_filter = start_date is not None or end_date is not None
    v_date = None
    if has_date_filter:
        dt = date_key(pvm)
        v_date = None if dt == date.max else dt

    if v_date:
        if start_date and v_date < start_date:
            return False
        if end_date and v_date > end_date:
            return False
    elif start_date or end_date:
        return False
    return True


def _parse_filter_date(s):
    k = date_key(s)
    return None if k == date.max else k


def test_voucher_date_filter_range():
    start = _parse_filter_date("01.02.2025")
    end = _parse_filter_date("15.02.2025")
    assert start == date(2025, 2, 1)
    assert end == date(2025, 2, 15)

    # Within range
    assert _filter_voucher_by_date("05.02.2025", start, end) is True
    assert _filter_voucher_by_date("2025-02-10", start, end) is True
    assert _filter_voucher_by_date("01.02.2025", start, end) is True
    assert _filter_voucher_by_date("15.02.2025", start, end) is True

    # Outside range
    assert _filter_voucher_by_date("31.01.2025", start, end) is False
    assert _filter_voucher_by_date("16.02.2025", start, end) is False
    assert _filter_voucher_by_date("2025-03-01", start, end) is False


def test_voucher_date_filter_invalid_and_formats():
    start = _parse_filter_date("2025-01-01")
    assert start == date(2025, 1, 1)

    # Valid voucher dates
    assert _filter_voucher_by_date("01.01.2025", start_date=start) is True
    assert _filter_voucher_by_date("2025-01-05", start_date=start) is True
    assert _filter_voucher_by_date("10-01-2025", start_date=start) is True

    # Invalid dates are rejected when date filter is active
    assert _filter_voucher_by_date("not-a-date", start_date=start) is False
    assert _filter_voucher_by_date("", start_date=start) is False
    assert _filter_voucher_by_date(None, start_date=start) is False

    # When no date filter is active, any date is accepted
    assert _filter_voucher_by_date("not-a-date", None, None) is True
    assert _filter_voucher_by_date("", None, None) is True
    assert _filter_voucher_by_date(None, None, None) is True
