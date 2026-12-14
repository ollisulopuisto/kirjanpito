"""Deleting one voucher override must preserve the rest, including on failure."""
import json
import stat
from types import SimpleNamespace

import pytest

import app


def setup_delete(tmp_path, monkeypatch, content):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    year = tmp_path / '2025'
    year.mkdir()
    path = year / 'rebuild_overrides.json'
    path.write_text(content)
    notices, rebuilt = [], []
    fake = SimpleNamespace(selected_year='2025', selected_tosite='T1',
        query_one=lambda *a: SimpleNamespace(active='vouchers_tab'),
        notify=lambda *a, **kw: notices.append((a, kw)),
        run_rebuild=lambda: rebuilt.append(True))
    return fake, path, notices, rebuilt


@pytest.mark.parametrize('content', ['{broken', '["T1"]', 'null'])
def test_invalid_override_delete_reports_without_mutation(tmp_path, monkeypatch, content):
    fake, path, notices, rebuilt = setup_delete(tmp_path, monkeypatch, content)
    app.BookkeepingApp.action_delete_overrides(fake)
    assert path.read_text() == content and not rebuilt
    assert notices[-1][1]['severity'] == 'error'


def test_failed_delete_replace_preserves_all_overrides(tmp_path, monkeypatch):
    content = '{"T1":{"0":"1910 Pankki"},"OTHER":{"0":"4000 Other"}}'
    fake, path, notices, rebuilt = setup_delete(tmp_path, monkeypatch, content)
    def denied(*args):
        raise PermissionError('read-only')
    monkeypatch.setattr(app.os, 'replace', denied)
    app.BookkeepingApp.action_delete_overrides(fake)
    assert path.read_text() == content and not rebuilt
    assert notices[-1][1]['severity'] == 'error'
    assert list(path.parent.iterdir()) == [path]


def test_delete_keeps_other_voucher_and_permissions(tmp_path, monkeypatch):
    fake, path, notices, rebuilt = setup_delete(tmp_path, monkeypatch,
        '{"T1":{"0":"1910 Pankki"},"OTHER":{"0":"4000 Other"}}')
    path.chmod(0o640)
    app.BookkeepingApp.action_delete_overrides(fake)
    assert json.loads(path.read_text()) == {'OTHER': {'0': '4000 Other'}}
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert rebuilt == [True] and list(path.parent.iterdir()) == [path]
    assert not notices


def test_no_matching_voucher_does_not_rewrite_or_rebuild(tmp_path, monkeypatch):
    content = '{"OTHER":{"0":"4000 Other"}}'
    fake, path, notices, rebuilt = setup_delete(tmp_path, monkeypatch, content)
    before = path.stat().st_mtime_ns
    app.BookkeepingApp.action_delete_overrides(fake)
    assert path.read_text() == content and path.stat().st_mtime_ns == before
    assert not rebuilt and not notices
