"""Failed or stale unlock confirmation must never start a rebuild."""
from types import SimpleNamespace

import pytest

import app


def fake_app():
    callbacks, notices, rebuilds, checkbox = [], [], [], []
    fake = SimpleNamespace(selected_year='2025',
        push_screen=lambda screen, callback: callbacks.append(callback),
        notify=lambda *a, **kw: notices.append((a, kw)),
        run_rebuild=lambda: rebuilds.append(True),
        _set_finalize_checkbox=lambda value: checkbox.append(value))
    return fake, callbacks, notices, rebuilds, checkbox


@pytest.mark.asyncio
async def test_failed_unlock_restores_checkbox_without_rebuild(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    year = tmp_path / '2025'
    year.mkdir()
    lock = year / 'locked'
    lock.write_text('locked')
    fake, callbacks, notices, rebuilds, checkbox = fake_app()
    app.BookkeepingApp.on_finalize_changed(fake, SimpleNamespace(value=False))
    def denied(path):
        raise PermissionError('read-only')
    monkeypatch.setattr(app.os, 'remove', denied)
    await callbacks[0](True)
    assert lock.exists() and not rebuilds and checkbox == [True]
    assert notices[-1][1]['severity'] == 'error'


@pytest.mark.asyncio
async def test_stale_year_confirmation_changes_neither_lock_nor_other_year(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    year = tmp_path / '2025'
    year.mkdir()
    lock = year / 'locked'
    lock.write_text('locked')
    fake, callbacks, notices, rebuilds, checkbox = fake_app()
    app.BookkeepingApp.on_finalize_changed(fake, SimpleNamespace(value=False))
    fake.selected_year = '2026'
    await callbacks[0](True)
    assert lock.exists() and not rebuilds and not checkbox
    assert notices[-1][1]['severity'] == 'warning'


@pytest.mark.asyncio
async def test_confirmed_unlock_rebuilds_only_after_removal(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    year = tmp_path / '2025'
    year.mkdir()
    lock = year / 'locked'
    lock.write_text('locked')
    fake, callbacks, notices, rebuilds, checkbox = fake_app()
    app.BookkeepingApp.on_finalize_changed(fake, SimpleNamespace(value=False))
    await callbacks[0](True)
    assert not lock.exists() and rebuilds == [True] and not checkbox
    assert notices[-1][1]['severity'] == 'information'
