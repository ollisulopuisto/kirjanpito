"""Deterministic tip failures must be visible without stranding initial load."""
import asyncio
from types import SimpleNamespace

import pytest

import app
import shareholder_withdrawals


def broken_tip():
    raise RuntimeError('synthetic tip bug')


@pytest.mark.asyncio
async def test_initial_load_reports_tip_bug_and_completes_signal(monkeypatch):
    monkeypatch.setattr(shareholder_withdrawals, 'get_daily_tax_tip', broken_tip)

    async def refreshed():
        pass

    signal = asyncio.Event()
    subject = SimpleNamespace(refresh_all_data=refreshed, initial_load_complete=signal,
        query_one=lambda *args: SimpleNamespace(focus=lambda: None), notify=lambda *a, **k: None)
    with pytest.raises(RuntimeError, match='synthetic tip bug'):
        await app.BookkeepingApp._load_initial_data(subject)
    assert signal.is_set()


def test_tab_switch_does_not_silently_hide_tip_bug(monkeypatch):
    monkeypatch.setattr(shareholder_withdrawals, 'get_daily_tax_tip', broken_tip)
    tabs = SimpleNamespace(active=None)
    subject = SimpleNamespace(query_one=lambda selector, *args:
        tabs if selector == '#main_tabs' else SimpleNamespace(focus=lambda: None),
        notify=lambda *a, **k: None)
    with pytest.raises(RuntimeError, match='synthetic tip bug'):
        app.BookkeepingApp.action_switch_tab(subject, 'vouchers_tab')
    # Tositteet on nyt Kirjanpito-ryhmän alla.
    assert tabs.active == 'ledger_group'
