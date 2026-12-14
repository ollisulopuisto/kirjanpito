"""Queued archives must retain the year the user requested."""
from types import SimpleNamespace

import pytest

import app
import archive


@pytest.mark.asyncio
async def test_queued_archive_retains_requested_year(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    workers, notices, calls = [], [], []
    subject = SimpleNamespace(selected_year='2025', run_worker=workers.append,
        notify=lambda *args, **kwargs: notices.append((args, kwargs)))

    def create(directory, year, root):
        calls.append((directory, year, root))
        subject.selected_year = '2027'
        return str(tmp_path / year / 'synthetic.zip')

    monkeypatch.setattr(archive, 'create_compliance_archive', create)
    app.BookkeepingApp.create_archive(subject)
    subject.selected_year = '2026'
    await workers[0]
    assert calls == [(str(tmp_path / '2025'), '2025', str(tmp_path))]
    assert '2025' in notices[-1][0][0]
    assert '2027' not in notices[-1][0][0]


@pytest.mark.asyncio
async def test_internal_archive_bug_propagates(monkeypatch):
    workers, notices = [], []
    subject = SimpleNamespace(selected_year='2025', run_worker=workers.append,
        notify=lambda *args, **kwargs: notices.append((args, kwargs)))

    def broken(*args):
        raise RuntimeError('synthetic archive bug')

    monkeypatch.setattr(archive, 'create_compliance_archive', broken)
    app.BookkeepingApp.create_archive(subject)
    with pytest.raises(RuntimeError, match='synthetic archive bug'):
        await workers[0]
    assert len(notices) == 1


@pytest.mark.asyncio
async def test_expected_archive_io_failure_reports_captured_year(monkeypatch):
    workers, notices = [], []
    subject = SimpleNamespace(selected_year='2025', run_worker=workers.append,
        notify=lambda *args, **kwargs: notices.append((args, kwargs)))

    def denied(*args):
        raise PermissionError('synthetic [red]path')

    monkeypatch.setattr(archive, 'create_compliance_archive', denied)
    app.BookkeepingApp.create_archive(subject)
    subject.selected_year = '2026'
    await workers[0]
    assert notices[-1][1]['severity'] == 'error'
    assert '2025' in notices[-1][0][0] and '\\[red]path' in notices[-1][0][0]
