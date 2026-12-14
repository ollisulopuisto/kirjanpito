"""Do not replace an unreadable budget with a plausible default in the editor."""
from types import SimpleNamespace

import pytest

import app


def editor_subject():
    opened, notices = [], []
    subject = SimpleNamespace(
        push_screen=lambda *args: opened.append(args),
        notify=lambda *args, **kwargs: notices.append((args, kwargs)),
        on_budget_edit_completed=lambda result: None,
    )
    return subject, opened, notices


@pytest.mark.parametrize('content', ['{broken', 'null', '[]', '{"budget":null}', '{"budget":[]}', '{"budget":12}'])
def test_invalid_budget_never_opens_defaults(tmp_path, monkeypatch, content):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    path = tmp_path / 'rebuild_config.json'
    path.write_text(content)
    subject, opened, notices = editor_subject()
    app.BookkeepingApp.edit_budget(subject)
    assert opened == []
    assert notices and notices[-1][1]['severity'] == 'error'
    assert path.read_text() == content


def test_explicit_empty_budget_is_not_replaced_by_sample_numbers(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    (tmp_path / 'rebuild_config.json').write_text('{"budget":{}}')
    subject, opened, notices = editor_subject()
    app.BookkeepingApp.edit_budget(subject)
    assert opened[0][0].current_budget == {}
    assert not notices


def test_missing_budget_retains_existing_default(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    subject, opened, notices = editor_subject()
    app.BookkeepingApp.edit_budget(subject)
    assert opened[0][0].current_budget['LIIKEVAIHTO'] == 3000
    assert not notices


def test_internal_config_error_is_not_a_default_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    (tmp_path / 'rebuild_config.json').write_text('{}')

    def broken(*args):
        raise RuntimeError('synthetic config bug')

    monkeypatch.setattr(app.json, 'load', broken)
    subject, opened, notices = editor_subject()
    with pytest.raises(RuntimeError, match='synthetic config bug'):
        app.BookkeepingApp.edit_budget(subject)
    assert not opened and not notices


def test_permission_failure_does_not_open_budget(tmp_path, monkeypatch):
    import builtins

    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    path = tmp_path / 'rebuild_config.json'
    path.write_text('{}')
    original = builtins.open

    def unreadable(filename, *args, **kwargs):
        if str(filename) == str(path):
            raise PermissionError('synthetic denied')
        return original(filename, *args, **kwargs)

    monkeypatch.setattr(builtins, 'open', unreadable)
    subject, opened, notices = editor_subject()
    app.BookkeepingApp.edit_budget(subject)
    assert not opened
    assert notices[-1][1]['severity'] == 'error'
