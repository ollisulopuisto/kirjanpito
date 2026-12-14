"""Verkkolaskut haetaan Maventasta käynnistyksessä ja w-haun yhteydessä."""
import asyncio
from types import SimpleNamespace

import pytest

import app
import enable_banking_wise
import shareholder_withdrawals


def _subject(calls, **extra):
    def record(name):
        return lambda manual=True: calls.append((name, manual))

    extra.setdefault("create_scheduled_wise_drafts", lambda: calls.append(("wise_scheduled", None)))
    return SimpleNamespace(
        sync_statements=record("statements"),
        fetch_vero_status=record("vero"),
        fetch_wise_drafts=record("drafts"),
        fetch_maventa_invoices=record("maventa"),
        notify=lambda *a, **k: None,
        **extra,
    )


@pytest.mark.asyncio
async def test_startup_fetches_maventa_quietly(monkeypatch):
    monkeypatch.setattr(shareholder_withdrawals, "get_daily_tax_tip", lambda: {"text": "", "title": ""})

    async def refreshed():
        pass

    calls = []
    subject = _subject(
        calls,
        AUTO_SYNC_STATEMENTS=True,
        refresh_all_data=refreshed,
        initial_load_complete=asyncio.Event(),
        query_one=lambda *a: SimpleNamespace(focus=lambda: None),
    )
    await app.BookkeepingApp._load_initial_data(subject)
    assert ("maventa", False) in calls


@pytest.mark.asyncio
async def test_startup_skips_maventa_when_autosync_off(monkeypatch):
    monkeypatch.setattr(shareholder_withdrawals, "get_daily_tax_tip", lambda: {"text": "", "title": ""})

    async def refreshed():
        pass

    calls = []
    subject = _subject(
        calls,
        AUTO_SYNC_STATEMENTS=False,
        refresh_all_data=refreshed,
        initial_load_complete=asyncio.Event(),
        query_one=lambda *a: SimpleNamespace(focus=lambda: None),
    )
    await app.BookkeepingApp._load_initial_data(subject)
    assert not any(name == "maventa" for name, _ in calls)


def test_w_sync_also_fetches_maventa(monkeypatch):
    monkeypatch.setattr(enable_banking_wise, "seconds_since_sync", lambda: None)
    calls = []
    subject = _subject(calls, selected_year="2026", run_worker=lambda coro: coro.close())
    app.BookkeepingApp.sync_statements(subject, manual=True)
    assert ("maventa", False) in calls


def test_w_sync_creates_due_wise_drafts(monkeypatch):
    monkeypatch.setattr(enable_banking_wise, "seconds_since_sync", lambda: None)
    calls = []
    subject = _subject(calls, selected_year="2026", run_worker=lambda coro: coro.close())
    app.BookkeepingApp.sync_statements(subject, manual=True)
    assert ("wise_scheduled", None) in calls
