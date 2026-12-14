"""Delayed print work must retain its requested year and report failure."""
from types import SimpleNamespace

import pytest

import app


def make_app():
    labels, workers, refreshed, notices = [], [], [], []
    async def refresh(stdout):
        refreshed.append(stdout)
    def query(selector, *args):
        if selector == '#cb-finalize':
            return SimpleNamespace(value=True)
        return SimpleNamespace(update=labels.append)
    fake = SimpleNamespace(selected_year='2025', query_one=query,
        run_worker=workers.append, refresh_all_data=refresh,
        notify=lambda *a, **kw: notices.append((a, kw)))
    return fake, labels, workers, refreshed, notices


@pytest.mark.asyncio
async def test_queued_print_keeps_requested_year(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    fake, _labels, workers, refreshed, notices = make_app()
    commands = []
    def process(cmd, **kwargs):
        commands.append((cmd, kwargs))
        return SimpleNamespace(returncode=0, stdout='done', stderr='')
    monkeypatch.setattr(app.subprocess, 'run', process)
    app.BookkeepingApp.action_print_reports(fake)
    fake.selected_year = '2026'
    await workers[0]
    assert commands[0][0][-3:] == ['--year', '2025', '--finalize']
    assert commands[0][1]['cwd'] == str(tmp_path)
    assert not refreshed
    assert notices[-1][1]['severity'] == 'warning'


@pytest.mark.asyncio
async def test_failed_print_does_not_refresh_as_success(monkeypatch):
    fake, _labels, workers, refreshed, notices = make_app()
    monkeypatch.setattr(app.subprocess, 'run', lambda *a, **kw:
        SimpleNamespace(returncode=2, stdout='partial', stderr='broken [red]input'))
    app.BookkeepingApp.action_print_reports(fake)
    await workers[0]
    assert not refreshed
    assert '2' in notices[-1][0][0] and 'broken' in notices[-1][0][0]
    assert '\\[red]input' in notices[-1][0][0]
    assert notices[-1][1]['severity'] == 'error'


@pytest.mark.asyncio
async def test_successful_current_year_print_refreshes_once(monkeypatch):
    fake, _labels, workers, refreshed, notices = make_app()
    monkeypatch.setattr(app.subprocess, 'run', lambda *a, **kw:
        SimpleNamespace(returncode=0, stdout='done', stderr=''))
    app.BookkeepingApp.action_print_reports(fake)
    await workers[0]
    assert refreshed == ['done'] and notices[-1][1]['severity'] == 'information'


@pytest.mark.asyncio
async def test_year_switch_during_process_does_not_refresh_other_year(monkeypatch):
    fake, _labels, workers, refreshed, notices = make_app()
    def process(*a, **kw):
        fake.selected_year = '2026'
        return SimpleNamespace(returncode=0, stdout='old year', stderr='')
    monkeypatch.setattr(app.subprocess, 'run', process)
    app.BookkeepingApp.action_print_reports(fake)
    await workers[0]
    assert not refreshed and notices[-1][1]['severity'] == 'warning'


@pytest.mark.asyncio
async def test_launch_error_after_switch_does_not_overwrite_current_label(monkeypatch):
    fake, labels, workers, refreshed, notices = make_app()
    def process(*a, **kw):
        fake.selected_year = '2026'
        raise OSError('cannot launch')
    monkeypatch.setattr(app.subprocess, 'run', process)
    app.BookkeepingApp.action_print_reports(fake)
    initial = list(labels)
    await workers[0]
    assert labels == initial and not refreshed
    assert notices[-1][1]['severity'] == 'error'


@pytest.mark.asyncio
async def test_internal_refresh_error_is_not_misreported_as_print_failure(monkeypatch):
    fake, _labels, workers, _refreshed, notices = make_app()

    async def broken(stdout):
        raise RuntimeError('synthetic refresh bug')

    fake.refresh_all_data = broken
    monkeypatch.setattr(app.subprocess, 'run', lambda *a, **kw:
        SimpleNamespace(returncode=0, stdout='done', stderr=''))
    app.BookkeepingApp.action_print_reports(fake)
    with pytest.raises(RuntimeError, match='synthetic refresh bug'):
        await workers[0]
    assert notices[-1][1]['severity'] == 'information'


@pytest.mark.asyncio
async def test_missing_finalize_widget_does_not_add_finalize(monkeypatch):
    from textual.css.query import NoMatches

    fake, _labels, workers, refreshed, _notices = make_app()

    def absent(*args):
        raise NoMatches('synthetic widget not mounted')

    fake.query_one = absent
    commands = []

    def process(cmd, **kwargs):
        commands.append(cmd)
        return SimpleNamespace(returncode=0, stdout='done', stderr='')

    monkeypatch.setattr(app.subprocess, 'run', process)
    app.BookkeepingApp.action_print_reports(fake)
    await workers[0]
    assert '--finalize' not in commands[0]
    assert refreshed == ['done']
