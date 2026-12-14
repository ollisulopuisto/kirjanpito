"""Company edits must never replace unreadable or partially written settings."""
import json
import stat
from types import SimpleNamespace

import pytest

import app


def editor(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    monkeypatch.setattr(app, 'EditCompanyInfoModal', lambda value: value)
    callbacks, notices, rebuilt = [], [], []
    fake = SimpleNamespace(calculate_suggested_class=lambda value: ('mikro', 0, 0),
        push_screen=lambda modal, callback: callbacks.append(callback),
        notify=lambda *a, **kw: notices.append((a, kw)),
        run_rebuild=lambda: rebuilt.append(True))
    return fake, callbacks, notices, rebuilt


@pytest.mark.parametrize('content', ['{broken', 'null', '[]'])
def test_unreadable_company_config_does_not_open_editor(tmp_path, monkeypatch, content):
    fake, callbacks, notices, rebuilt = editor(tmp_path, monkeypatch)
    path = tmp_path / 'rebuild_config.json'
    path.write_text(content)
    app.BookkeepingApp.edit_company(fake)
    assert not callbacks and not rebuilt and path.read_text() == content
    assert notices[-1][1]['severity'] == 'error'


@pytest.mark.parametrize('content', ['{broken', 'null', '[]'])
def test_config_broken_during_edit_is_preserved(tmp_path, monkeypatch, content):
    fake, callbacks, notices, rebuilt = editor(tmp_path, monkeypatch)
    path = tmp_path / 'rebuild_config.json'
    path.write_text('{}')
    app.BookkeepingApp.edit_company(fake)
    path.write_text(content)
    callbacks[0]({'company_name': 'Synthetic company'})
    assert path.read_text() == content and not rebuilt
    assert notices[-1][1]['severity'] == 'error'


def test_failed_company_replace_preserves_original(tmp_path, monkeypatch):
    fake, callbacks, notices, rebuilt = editor(tmp_path, monkeypatch)
    path = tmp_path / 'rebuild_config.json'
    content = '{"budget":{"synthetic":1},"company_name":"Before"}'
    path.write_text(content)
    app.BookkeepingApp.edit_company(fake)
    def denied(*args):
        raise PermissionError('read-only')
    monkeypatch.setattr(app.os, 'replace', denied)
    callbacks[0]({'company_name': 'After'})
    assert path.read_text() == content and not rebuilt
    assert notices[-1][1]['severity'] == 'error'
    assert list(tmp_path.iterdir()) == [path]


def test_company_edit_merges_latest_config_and_keeps_mode(tmp_path, monkeypatch):
    fake, callbacks, notices, rebuilt = editor(tmp_path, monkeypatch)
    path = tmp_path / 'rebuild_config.json'
    path.write_text('{}')
    app.BookkeepingApp.edit_company(fake)
    path.write_text('{"budget":{"synthetic":2},"other":true}')
    path.chmod(0o640)
    result = {'company_name': 'Synthetic company', 'suggested_class': 'display only'}
    callbacks[0](result)
    assert json.loads(path.read_text()) == {'budget': {'synthetic': 2}, 'other': True,
        'company_name': 'Synthetic company'}
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert rebuilt == [True] and notices[-1][1]['severity'] == 'information'
    assert result['suggested_class'] == 'display only'
    assert list(tmp_path.iterdir()) == [path]
