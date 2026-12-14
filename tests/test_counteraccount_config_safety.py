"""Unreadable check configuration must not become a misleading clean result."""
import json

import pytest

import logic


@pytest.mark.parametrize('content', ['{broken', 'null', '[]', '{"sallitut_vastatilit":"3000"}', '{"sallitut_vastatilit":[true]}'])
def test_invalid_counteraccount_config_is_not_silently_ignored(tmp_path, monkeypatch, content):
    monkeypatch.setattr(logic, '__file__', str(tmp_path / 'logic.py'))
    path = tmp_path / 'rebuild_config.json'
    path.write_text(content)
    with pytest.raises((ValueError, TypeError)):
        logic.Tasmauttaja([], [], []).tarkista_vastatilit()
    assert path.read_text() == content


def test_internal_config_reader_failure_surfaces(tmp_path, monkeypatch):
    monkeypatch.setattr(logic, '__file__', str(tmp_path / 'logic.py'))
    (tmp_path / 'rebuild_config.json').write_text('{}')

    def broken(*args):
        raise RuntimeError('synthetic reader bug')

    monkeypatch.setattr(json, 'load', broken)
    with pytest.raises(RuntimeError, match='synthetic reader bug'):
        logic.Tasmauttaja([], [], []).tarkista_vastatilit()


def test_absent_config_retains_default_checks(tmp_path, monkeypatch):
    monkeypatch.setattr(logic, '__file__', str(tmp_path / 'logic.py'))
    assert logic.Tasmauttaja([], [], []).tarkista_vastatilit() == []
