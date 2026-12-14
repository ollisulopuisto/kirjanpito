"""Network failure is expected; an internal balance client bug is not."""
from types import SimpleNamespace

import pytest

import app
import config
import wise_balances
import wise_client


def test_internal_refresh_error_is_not_network_outage(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'wise_settings', lambda: {'token': 'synthetic', 'profile_id': 1})

    class BrokenClient:
        profile_id = 1

        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get_all_balances(self):
            raise RuntimeError('synthetic client bug')

    monkeypatch.setattr(wise_client, 'WiseClient', BrokenClient)
    database = tmp_path / 'never-created.sqlite'
    with pytest.raises(RuntimeError, match='synthetic client bug'):
        wise_balances.refresh(str(database))
    assert not database.exists()


def test_internal_summary_error_is_not_silently_ignored(monkeypatch):
    def broken():
        raise RuntimeError('synthetic summary bug')

    monkeypatch.setattr(wise_balances, 'summary', broken)
    subject = SimpleNamespace(query_one=lambda *args: pytest.fail('must not update'))
    with pytest.raises(RuntimeError, match='synthetic summary bug'):
        app.BookkeepingApp._show_wise_balance(subject)


def test_unreadable_summary_replaces_stale_balance(monkeypatch):
    import sqlite3

    def unreadable():
        raise sqlite3.OperationalError('synthetic locked cache')

    monkeypatch.setattr(wise_balances, 'summary', unreadable)
    shown = []
    subject = SimpleNamespace(query_one=lambda *args: SimpleNamespace(update=shown.append))
    app.BookkeepingApp._show_wise_balance(subject)
    assert shown == ['Wise: saldotietoa ei voitu lukea']
