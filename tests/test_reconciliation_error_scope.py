"""Internal reconciliation errors must not be mistaken for unreadable files."""
from types import SimpleNamespace

import pytest

import app


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['load', 'reconcile'])
async def test_internal_reconciliation_error_surfaces(tmp_path, monkeypatch, stage):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    monkeypatch.setenv('KIRJANPITO_ROOT', str(tmp_path))
    messages = []

    async def nothing(*args):
        pass

    async def load(*args):
        if stage == 'load':
            raise RuntimeError('synthetic load bug')
        return [], [], []

    def reconcile(*args):
        raise RuntimeError('synthetic reconcile bug')

    monkeypatch.setattr(app, 'load_all_data', load)
    monkeypatch.setattr(app, 'Tasmauttaja', reconcile)
    fake = SimpleNamespace(selected_year='2025', _initialized_company_class=True,
        query_one=lambda *a: SimpleNamespace(update=messages.append),
        _set_finalize_checkbox=lambda value: None, reload_browser_data=nothing,
        populate_deleted_vouchers=lambda: None, update_checks_display=nothing,
        generate_profit_loss_statement=lambda: '', generate_balance_sheet=lambda: '',
        generate_budget_comparison=lambda: '')
    with pytest.raises(RuntimeError, match='synthetic'):
        await app.BookkeepingApp._refresh_all_data_once(fake)
    assert not any('epäonnistui' in msg for msg in messages)


@pytest.mark.asyncio
async def test_expected_storage_failure_keeps_visible_refusal(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    messages = []

    async def nothing(*args):
        pass

    async def load(*args):
        raise OSError('synthetic storage')

    monkeypatch.setattr(app, 'load_all_data', load)
    fake = SimpleNamespace(selected_year='2025', _initialized_company_class=True,
        query_one=lambda *a: SimpleNamespace(update=messages.append),
        _set_finalize_checkbox=lambda value: None, reload_browser_data=nothing,
        populate_deleted_vouchers=lambda: None, update_checks_display=nothing,
        generate_profit_loss_statement=lambda: '', generate_balance_sheet=lambda: '',
        generate_budget_comparison=lambda: '')
    await app.BookkeepingApp._refresh_all_data_once(fake)
    assert 'synthetic storage' in messages[-1]
