"""Automatic company defaults must not destroy an unreadable configuration."""
import json
from types import SimpleNamespace

import pytest

import app


class RefreshContinued(Exception):
    pass


def automatic(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    notices, rebuilt = [], []
    async def reload():
        pass
    def continued():
        raise RefreshContinued
    fake = SimpleNamespace(selected_year='2025', query_one=lambda *a: SimpleNamespace(update=lambda *a: None),
        _set_finalize_checkbox=lambda value: None, reload_browser_data=reload,
        calculate_suggested_class=lambda value: ('mikro', 0, 0),
        notify=lambda *a, **kw: notices.append((a, kw)),
        run_rebuild=lambda: rebuilt.append(True), populate_deleted_vouchers=continued)
    fake._initialize_company_class = lambda: app.BookkeepingApp._initialize_company_class(fake)
    return fake, notices, rebuilt


async def refresh(fake):
    with pytest.raises(RefreshContinued):
        await app.BookkeepingApp._refresh_all_data_once(fake)


@pytest.mark.asyncio
@pytest.mark.parametrize('content', ['{broken', 'null', '[]', '{"tilinpaatos_tags":"wrong"}'])
async def test_invalid_automatic_config_preserved_and_refresh_continues(tmp_path, monkeypatch, content):
    fake, notices, rebuilt = automatic(tmp_path, monkeypatch)
    path = tmp_path / 'rebuild_config.json'
    path.write_text(content)
    await refresh(fake)
    assert path.read_text() == content and not rebuilt
    assert not getattr(fake, '_initialized_company_class', False)
    assert notices[-1][1]['severity'] == 'error'


@pytest.mark.asyncio
async def test_failed_auto_replace_preserves_and_allows_retry(tmp_path, monkeypatch):
    fake, notices, rebuilt = automatic(tmp_path, monkeypatch)
    path = tmp_path / 'rebuild_config.json'
    content = '{"budget":{"synthetic":1}}'
    path.write_text(content)
    original_replace = app.os.replace
    def denied(*args):
        raise PermissionError('read-only')
    monkeypatch.setattr(app.os, 'replace', denied)
    await refresh(fake)
    assert path.read_text() == content and not rebuilt
    assert not getattr(fake, '_initialized_company_class', False)
    assert notices[-1][1]['severity'] == 'error'
    assert list(tmp_path.iterdir()) == [path]
    monkeypatch.setattr(app.os, 'replace', original_replace)
    await refresh(fake)
    assert json.loads(path.read_text())['budget'] == {'synthetic': 1}
    assert fake._initialized_company_class and rebuilt == [True]


@pytest.mark.asyncio
async def test_existing_company_class_is_noop(tmp_path, monkeypatch):
    fake, notices, rebuilt = automatic(tmp_path, monkeypatch)
    path = tmp_path / 'rebuild_config.json'
    content = '{"company_class":"mikro","budget":{"synthetic":1}}'
    path.write_text(content)
    await refresh(fake)
    assert path.read_text() == content and not rebuilt and not notices
    assert fake._initialized_company_class


@pytest.mark.asyncio
@pytest.mark.parametrize('form, capital', [('oy', 'oypaaoma'), ('tmi', 'tmipaaoma')])
async def test_new_auto_defaults_keep_form_specific_tags(tmp_path, monkeypatch, form, capital):
    fake, notices, rebuilt = automatic(tmp_path, monkeypatch)
    path = tmp_path / 'rebuild_config.json'
    path.write_text(json.dumps({'company_form': form, 'budget': {'synthetic': 4}}))
    path.chmod(0o640)
    await refresh(fake)
    data = json.loads(path.read_text())
    assert data['company_class'] == 'mikro' and capital in data['tilinpaatos_tags']
    assert data['budget'] == {'synthetic': 4}
    assert path.stat().st_mode & 0o777 == 0o640
    assert not notices and rebuilt == [True]
    await refresh(fake)
    assert rebuilt == [True]


@pytest.mark.asyncio
async def test_existing_tag_list_preserved_with_one_class_added(tmp_path, monkeypatch):
    fake, notices, rebuilt = automatic(tmp_path, monkeypatch)
    path = tmp_path / 'rebuild_config.json'
    path.write_text('{"tilinpaatos_tags":["custom"]}')
    await refresh(fake)
    assert json.loads(path.read_text())['tilinpaatos_tags'] == ['custom', 'mikro']
    assert not notices and rebuilt == [True]
