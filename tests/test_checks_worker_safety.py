"""Checks subprocess output belongs only to its successful requested year."""
from types import SimpleNamespace

import pytest
from textual.css.query import NoMatches

import app


@pytest.fixture(autouse=True)
def isolated_root(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    monkeypatch.setenv('KIRJANPITO_ROOT', str(tmp_path))


def subject(checkbox_error=None):
    labels, saved, notices = [], [], []

    def query(selector, *args):
        if selector == '#cb-finalize':
            if checkbox_error:
                raise checkbox_error
            return SimpleNamespace(value=False)
        return SimpleNamespace(update=labels.append)

    return SimpleNamespace(selected_year='2025', query_one=query,
        _saved_checks=lambda: '', _save_checks=saved.append,
        notify=lambda *a, **kw: notices.append((a, kw))), labels, saved, notices


@pytest.mark.asyncio
async def test_year_switch_never_saves_or_displays_other_year_output(monkeypatch):
    fake, labels, saved, notices = subject()

    def process(*a, **kw):
        fake.selected_year = '2026'
        return SimpleNamespace(returncode=0, stdout='VERIFICATION CHECKS\nsynthetic 2025', stderr='')

    monkeypatch.setattr(app.subprocess, 'run', process)
    await app.BookkeepingApp.update_checks_display(fake)
    assert not saved and not labels
    assert notices and '2025' in notices[-1][0][0]


@pytest.mark.asyncio
async def test_failed_checks_subprocess_never_caches_partial_stdout(monkeypatch):
    fake, labels, saved, _notices = subject()
    monkeypatch.setattr(app.subprocess, 'run', lambda *a, **kw:
        SimpleNamespace(returncode=2, stdout='VERIFICATION CHECKS\npartial', stderr='synthetic failure'))
    await app.BookkeepingApp.update_checks_display(fake)
    assert not saved
    assert 'synthetic failure' in labels[-1]


@pytest.mark.asyncio
async def test_internal_checkbox_error_surfaces_before_launch(monkeypatch):
    fake, _labels, _saved, _notices = subject(RuntimeError('synthetic checkbox bug'))
    monkeypatch.setattr(app.subprocess, 'run', lambda *a, **kw: SimpleNamespace(returncode=0, stdout='', stderr=''))
    with pytest.raises(RuntimeError, match='synthetic checkbox bug'):
        await app.BookkeepingApp.update_checks_display(fake)


@pytest.mark.asyncio
async def test_unmounted_checkbox_keeps_nonfinalizing_success(monkeypatch):
    fake, labels, saved, _notices = subject(NoMatches('synthetic not mounted'))
    commands = []

    def process(cmd, **kwargs):
        commands.append(cmd)
        return SimpleNamespace(returncode=0, stdout='VERIFICATION CHECKS\nsynthetic ok', stderr='')

    monkeypatch.setattr(app.subprocess, 'run', process)
    await app.BookkeepingApp.update_checks_display(fake)
    assert commands[0][-2:] == ['--year', '2025']
    assert saved == ['VERIFICATION CHECKS\nsynthetic ok'] and 'synthetic ok' in labels[-1]


@pytest.mark.asyncio
async def test_launch_error_after_switch_does_not_overwrite_label(monkeypatch):
    fake, labels, saved, notices = subject()

    def process(*a, **kw):
        fake.selected_year = '2026'
        raise OSError('synthetic launch failure')

    monkeypatch.setattr(app.subprocess, 'run', process)
    await app.BookkeepingApp.update_checks_display(fake)
    assert not labels and not saved
    assert '2025' in notices[-1][0][0] and notices[-1][1]['severity'] == 'error'


@pytest.mark.asyncio
async def test_internal_cache_error_is_not_a_launch_error(monkeypatch):
    fake, labels, _saved, _notices = subject()
    monkeypatch.setattr(app.subprocess, 'run', lambda *a, **kw:
        SimpleNamespace(returncode=0, stdout='VERIFICATION CHECKS\nsynthetic ok', stderr=''))

    def broken(stdout):
        raise RuntimeError('synthetic cache bug')

    fake._save_checks = broken
    with pytest.raises(RuntimeError, match='synthetic cache bug'):
        await app.BookkeepingApp.update_checks_display(fake)
    assert not labels
