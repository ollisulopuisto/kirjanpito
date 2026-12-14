"""Optional unmounted widgets may be absent, internal update bugs may not."""
from types import SimpleNamespace

import pytest
from textual.css.query import NoMatches

import app


class StopAfterWidgets(Exception):
    pass


def subject(broken_stage, error):
    calls = []

    def maybe_fail(stage):
        calls.append(stage)
        if stage == broken_stage:
            raise error

    async def browser():
        raise StopAfterWidgets

    return SimpleNamespace(selected_year='2025',
        query_one=lambda *a: SimpleNamespace(update=lambda text: maybe_fail('status')),
        _set_finalize_checkbox=lambda value: maybe_fail('checkbox'),
        reload_browser_data=browser), calls


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['status', 'checkbox'])
async def test_internal_widget_error_is_not_silenced(stage):
    fake, calls = subject(stage, RuntimeError('synthetic widget bug'))
    with pytest.raises(RuntimeError, match='synthetic widget bug'):
        await app.BookkeepingApp._refresh_all_data_once(fake)
    assert stage in calls


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['status', 'checkbox'])
async def test_unmounted_widget_allows_data_reload(stage):
    fake, calls = subject(stage, NoMatches('synthetic not mounted'))
    with pytest.raises(StopAfterWidgets):
        await app.BookkeepingApp._refresh_all_data_once(fake)
    assert calls == ['status', 'checkbox']
