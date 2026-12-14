"""The optional withdrawal panel must not silently disappear on failure."""
import sqlite3
from decimal import Decimal
from types import SimpleNamespace

import pytest

import app
import shareholder_withdrawals


class StopAfterSummary(Exception):
    pass


async def run_refresh(tmp_path, monkeypatch, error):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    monkeypatch.setenv('KIRJANPITO_ROOT', str(tmp_path))
    summaries = []

    async def nothing(*args):
        pass

    async def load(*args):
        return [], [], []

    class Reconciler:
        def __init__(self):
            self.pankki_paakirja = []

        def __getattr__(self, name):
            if name == 'tarkista_pankin_juokseva_saldo':
                return lambda: (Decimal(0), Decimal(0), True)
            if name == 'avaava_saldo':
                return lambda: Decimal(0)
            return lambda *args: []

    def query(selector, *args):
        if selector == '#summary_text':
            return SimpleNamespace(update=summaries.append)
        if selector == '#unmatched_table':
            raise StopAfterSummary
        return SimpleNamespace(update=lambda text: None)

    def broken(*args):
        raise error

    monkeypatch.setattr(app, 'load_all_data', load)
    monkeypatch.setattr(app, 'Tasmauttaja', lambda *args: Reconciler())
    monkeypatch.setattr(shareholder_withdrawals, 'get_shareholder_balances', broken)
    fake = SimpleNamespace(selected_year='2025', _initialized_company_class=True, query_one=query,
        _set_finalize_checkbox=lambda value: None, reload_browser_data=nothing,
        populate_deleted_vouchers=lambda: None, update_checks_display=nothing,
        generate_profit_loss_statement=lambda: '', generate_balance_sheet=lambda: '',
        generate_budget_comparison=lambda: '',
        refresh_home_dashboard=lambda *args: None)
    try:
        await app.BookkeepingApp._refresh_all_data_once(fake)
    except StopAfterSummary:
        return summaries


@pytest.mark.asyncio
async def test_internal_withdrawal_bug_surfaces(tmp_path, monkeypatch):
    with pytest.raises(RuntimeError, match='synthetic withdrawal bug'):
        await run_refresh(tmp_path, monkeypatch, RuntimeError('synthetic withdrawal bug'))


@pytest.mark.asyncio
async def test_database_failure_is_visible_in_summary(tmp_path, monkeypatch):
    messages = await run_refresh(tmp_path, monkeypatch, sqlite3.OperationalError('synthetic database unavailable'))
    assert 'synthetic database unavailable' in messages[-1]
    assert 'Osakastietoja' in messages[-1]
