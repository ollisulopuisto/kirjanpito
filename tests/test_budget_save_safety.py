"""A failed budget save must not erase config or rebuild with stale settings."""
import json
from types import SimpleNamespace

import pytest

import app


def subject():
    notices, rebuilds = [], []
    return SimpleNamespace(notify=lambda *a, **kw: notices.append((a, kw)),
                           run_rebuild=lambda: rebuilds.append(True)), notices, rebuilds


@pytest.mark.parametrize('content', ['{broken', '[]', 'null'])
def test_invalid_config_is_preserved_without_rebuild(tmp_path, monkeypatch, content):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    path = tmp_path / 'rebuild_config.json'
    path.write_text(content)
    fake, notices, rebuilds = subject()
    app.BookkeepingApp.on_budget_edit_completed(fake, {'LIIKEVAIHTO': 12})
    assert path.read_text() == content
    assert not rebuilds
    assert notices and notices[-1][1]['severity'] == 'error'


def test_write_failure_does_not_rebuild(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    path = tmp_path / 'rebuild_config.json'
    path.write_text('{"company_name":"Preserved"}')
    def denied(*args):
        raise PermissionError('read-only')
    monkeypatch.setattr(app.os, 'replace', denied)
    fake, notices, rebuilds = subject()
    app.BookkeepingApp.on_budget_edit_completed(fake, {'LIIKEVAIHTO': 12})
    assert json.loads(path.read_text()) == {'company_name': 'Preserved'}
    assert not rebuilds
    assert notices and notices[-1][1]['severity'] == 'error'


def test_saved_budget_retains_unrelated_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    path = tmp_path / 'rebuild_config.json'
    path.write_text('{"company_name":"Preserved"}')
    fake, notices, rebuilds = subject()
    app.BookkeepingApp.on_budget_edit_completed(fake, {'LIIKEVAIHTO': 12})
    assert json.loads(path.read_text()) == {'company_name': 'Preserved', 'budget': {'LIIKEVAIHTO': 12}}
    assert rebuilds == [True]
    assert notices == []


def test_unserializable_budget_keeps_original_file(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    path = tmp_path / 'rebuild_config.json'
    path.write_text('{"company_name":"Preserved"}')
    fake, notices, rebuilds = subject()
    app.BookkeepingApp.on_budget_edit_completed(fake, {'bad': object()})
    assert json.loads(path.read_text()) == {'company_name': 'Preserved'}
    assert not rebuilds and notices
    assert list(tmp_path.iterdir()) == [path]


def test_saved_budget_preserves_config_permissions(tmp_path, monkeypatch):
    import stat
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    path = tmp_path / 'rebuild_config.json'
    path.write_text('{}')
    path.chmod(0o640)
    fake, notices, rebuilds = subject()
    app.BookkeepingApp.on_budget_edit_completed(fake, {'amount': 12})
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert rebuilds == [True] and notices == []
    assert list(tmp_path.iterdir()) == [path]
