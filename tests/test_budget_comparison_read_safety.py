"""A config read failure must not produce convincing budget comparisons."""
from decimal import Decimal
from io import StringIO
from types import SimpleNamespace

import pytest
from rich.console import Console
from rich.table import Table

import app


def subject():
    return SimpleNamespace(selected_year='2025', browser_vouchers=[('SYNTHETIC', [{
        'Pvm': '01.01.2025', 'Tili': '3000 Synthetic',
        'Debet': Decimal(0), 'Kredit': Decimal(2000),
    }])])


def render(result):
    output = StringIO()
    Console(file=output, width=120, color_system=None).print(result)
    return output.getvalue()


@pytest.mark.parametrize('content', ['{broken', 'null', '[]', '{"budget":null}', '{"budget":[]}'])
def test_invalid_budget_shows_error_not_sample_comparison(tmp_path, monkeypatch, content):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    path = tmp_path / 'rebuild_config.json'
    path.write_text(content)
    result = app.BookkeepingApp.generate_budget_comparison(subject())
    assert not isinstance(result, Table)
    assert 'Budjettivertailua ei voitu muodostaa' in render(result)
    assert '3000.00' not in render(result)
    assert path.read_text() == content


def test_explicit_empty_budget_does_not_invent_default_amounts(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    (tmp_path / 'rebuild_config.json').write_text('{"budget":{}}')
    result = app.BookkeepingApp.generate_budget_comparison(subject())
    assert isinstance(result, Table)
    assert '3000.00' not in render(result)
    assert '2000.00' in render(result)


def test_missing_budget_retains_prior_default(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    result = app.BookkeepingApp.generate_budget_comparison(subject())
    assert '3000.00' in render(result)


def test_internal_reader_failure_propagates(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    (tmp_path / 'rebuild_config.json').write_text('{}')

    def broken(*args):
        raise RuntimeError('synthetic reader bug')

    monkeypatch.setattr(app.json, 'load', broken)
    with pytest.raises(RuntimeError, match='synthetic reader bug'):
        app.BookkeepingApp.generate_budget_comparison(subject())


def test_file_error_is_rendered_as_text_not_markup(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    (tmp_path / 'rebuild_config.json').write_text('{}')

    def denied(*args):
        raise PermissionError('synthetic [red]path[/red]')

    monkeypatch.setattr(app.json, 'load', denied)
    result = app.BookkeepingApp.generate_budget_comparison(subject())
    assert 'synthetic [red]path[/red]' in render(result)
