"""The long-lived watcher must retain diagnostics without reporting success."""
import logging

import pytest

import rebuild_accounting
import watchdog_watch


def test_terminal_rebuild_error_keeps_traceback(monkeypatch, caplog, capsys):
    calls = []

    def broken(**kwargs):
        calls.append(kwargs)
        raise RuntimeError('synthetic rebuild failure')

    monkeypatch.setattr(rebuild_accounting, 'main', broken)
    with caplog.at_level(logging.ERROR):
        watchdog_watch.trigger_rebuild('2025')
    assert calls == [{'year': '2025', 'finalize': False}]
    assert caplog.records and caplog.records[-1].exc_info
    assert '2025' in caplog.records[-1].message
    assert 'synthetic rebuild failure' in caplog.text
    assert 'successfully' not in capsys.readouterr().out


def test_successful_rebuild_keeps_nonfinalizing_contract(monkeypatch, caplog, capsys):
    calls = []
    monkeypatch.setattr(rebuild_accounting, 'main', lambda **kwargs: calls.append(kwargs))
    watchdog_watch.trigger_rebuild('2025')
    assert calls == [{'year': '2025', 'finalize': False}]
    assert 'successfully' in capsys.readouterr().out
    assert not caplog.records


def test_watchdog_does_not_swallow_interrupt(monkeypatch):
    def interrupted(**kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(rebuild_accounting, 'main', interrupted)
    with pytest.raises(KeyboardInterrupt):
        watchdog_watch.trigger_rebuild('2025')
