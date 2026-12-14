"""Unreadable or incorrectly shaped override data must never be overwritten."""
import json
from types import SimpleNamespace

import pytest

import app


@pytest.mark.parametrize('content', ['{broken', '[]', 'null', '{"T1":"wrong shape"}'])
def test_invalid_overrides_are_preserved(tmp_path, monkeypatch, content):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    year = tmp_path / '2025'
    year.mkdir()
    path = year / 'rebuild_overrides.json'
    path.write_text(content)
    notices, rebuilds = [], []
    fake = SimpleNamespace(selected_year='2025', edit_tosite='T1', selected_row_idx=0,
        chart={'1910':'Pankki'}, notify=lambda *a, **kw: notices.append((a, kw)),
        run_rebuild=lambda: rebuilds.append(True))
    app.BookkeepingApp.on_edit_completed(fake, ('1910', 'new description'))
    assert path.read_text() == content
    assert not rebuilds
    assert notices and notices[-1][1]['severity'] == 'error'


def test_valid_override_merge_keeps_other_vouchers_and_fields(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    year = tmp_path / '2025'
    year.mkdir()
    path = year / 'rebuild_overrides.json'
    old = {'OTHER':{'0':{'Tili':'4000 Other'}}, 'T1':{'0':{'Tili':'2871 Payables','Selite':'old'},'1':'1910 Pankki'}}
    path.write_text(json.dumps(old))
    rebuilds = []
    fake = SimpleNamespace(selected_year='2025', edit_tosite='T1', selected_row_idx=0,
        chart={'1910':'Pankki'}, notify=lambda *a, **kw: None,
        run_rebuild=lambda: rebuilds.append(True))
    app.BookkeepingApp.on_edit_completed(fake, ('', 'new description'))
    expected = old | {'T1': old['T1'] | {'0':{'Tili':'2871 Payables','Selite':'new description'}}}
    assert json.loads(path.read_text()) == expected
    assert rebuilds == [True]


def test_failed_override_replace_preserves_original_and_stops_rebuild(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    year = tmp_path / '2025'
    year.mkdir()
    path = year / 'rebuild_overrides.json'
    original = '{"OTHER":{"0":"4000 Other"}}'
    path.write_text(original)
    notices, rebuilds = [], []
    fake = SimpleNamespace(selected_year='2025', edit_tosite='T1', selected_row_idx=0,
        chart={'1910':'Pankki'}, notify=lambda *a, **kw: notices.append((a, kw)),
        run_rebuild=lambda: rebuilds.append(True))
    def denied(*args):
        raise PermissionError('read-only')
    monkeypatch.setattr(app.os, 'replace', denied)
    app.BookkeepingApp.on_edit_completed(fake, ('1910', 'new description'))
    assert path.read_text() == original
    assert not rebuilds and notices[-1][1]['severity'] == 'error'
    assert list(year.iterdir()) == [path]


def test_successful_override_replace_retains_mode(tmp_path, monkeypatch):
    import stat
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    year = tmp_path / '2025'
    year.mkdir()
    path = year / 'rebuild_overrides.json'
    path.write_text('{}')
    path.chmod(0o640)
    rebuilt = []
    fake = SimpleNamespace(selected_year='2025', edit_tosite='T1', selected_row_idx=0,
        chart={'1910':'Pankki'}, notify=lambda *a, **kw: None,
        run_rebuild=lambda: rebuilt.append(True))
    app.BookkeepingApp.on_edit_completed(fake, ('1910', 'new description'))
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert rebuilt == [True] and list(year.iterdir()) == [path]
