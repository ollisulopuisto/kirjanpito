import datetime

from financial_statement import UNSIGNED_DATE, statement_date


def test_statement_date_from_config_per_year():
    config = {"tilinpaatos_laadittu": {"2025": "2026-06-17"}}
    assert statement_date(config, 2025) == "17.06.2026"


def test_statement_date_never_defaults_to_today():
    assert statement_date({}, 2026) == UNSIGNED_DATE
    assert datetime.date.today().strftime("%d.%m.%Y") != statement_date({}, 2026)


def test_legacy_single_date_still_works():
    assert statement_date({"tilinpaatos_pvm": "17.06.2026"}, 2025) == "17.06.2026"
