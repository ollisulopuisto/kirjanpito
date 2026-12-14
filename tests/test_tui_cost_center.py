"""Kustannuspaikan merkitseminen TUI:ssa (näppäin k)."""

import json
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from textual.app import App
from textual.widgets import Input, ListView

import app as A


class Host(App):
    def __init__(self, current="", known=("Alpha", "Beta", "Gamma")):
        super().__init__()
        self.result = "unset"
        self._current = current
        self._known = list(known)

    def on_mount(self) -> None:
        self.push_screen(
            A.EditCostCenterModal("T1/26", self._current, self._known),
            callback=lambda r: setattr(self, "result", r),
        )


def suggestions(pilot):
    return [item.cc_name for item in pilot.app.screen.query_one("#cc-suggestions", ListView).children]


@pytest.mark.asyncio
async def test_modal_lists_known_cost_centers_and_filters_while_typing():
    async with Host().run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert suggestions(pilot) == ["Alpha", "Beta", "Gamma"]
        pilot.app.screen.query_one("#cc-input", Input).value = "be"
        await pilot.pause()
        assert suggestions(pilot) == ["Beta"]


@pytest.mark.asyncio
async def test_modal_returns_typed_name_and_empty_string_to_clear():
    async with Host(current="Alpha").run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        pilot.app.screen.query_one("#cc-input", Input).value = "Uusi projekti"
        await pilot.press("enter")
        await pilot.pause()
        assert pilot.app.result == "Uusi projekti"

    async with Host(current="Alpha").run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        pilot.app.screen.query_one("#cc-input", Input).value = ""
        await pilot.press("enter")
        await pilot.pause()
        assert pilot.app.result == ""


@pytest.mark.asyncio
async def test_escape_cancels_without_a_result():
    async with Host().run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        assert pilot.app.result is None


def fake_app(tmp_path, monkeypatch):
    year_dir = tmp_path / "2026"
    os.makedirs(year_dir)
    monkeypatch.setattr(A, "dir_path", str(tmp_path))
    notes = []
    rebuilds = []
    fake = SimpleNamespace(
        selected_year="2026",
        edit_cc_tosite="T1/26",
        notify=lambda msg, **kw: notes.append((msg, kw)),
        run_rebuild=lambda: rebuilds.append(1),
    )
    return fake, year_dir, notes, rebuilds


def test_saving_writes_voucher_level_override_and_preserves_other_edits(tmp_path, monkeypatch):
    fake, year_dir, _notes, rebuilds = fake_app(tmp_path, monkeypatch)
    path = year_dir / "rebuild_overrides.json"
    path.write_text(json.dumps({"T1/26": {"0": {"Tili": "7660 X"}}, "T2/26": {"1": "8510"}}), encoding="utf-8")

    A.BookkeepingApp.on_cost_center_completed(fake, "Alpha")

    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["T1/26"]["Kustannuspaikka"] == "Alpha"
    assert data["T1/26"]["0"] == {"Tili": "7660 X"}
    assert data["T2/26"] == {"1": "8510"}
    assert rebuilds == [1]


def test_empty_value_removes_only_the_cost_center_key(tmp_path, monkeypatch):
    fake, year_dir, _notes, _rebuilds = fake_app(tmp_path, monkeypatch)
    path = year_dir / "rebuild_overrides.json"
    path.write_text(json.dumps({"T1/26": {"Kustannuspaikka": "Alpha", "0": {"Tili": "7660 X"}}}), encoding="utf-8")
    A.BookkeepingApp.on_cost_center_completed(fake, "")
    assert json.loads(path.read_text(encoding="utf-8")) == {"T1/26": {"0": {"Tili": "7660 X"}}}

    path.write_text(json.dumps({"T1/26": {"Kustannuspaikka": "Alpha"}}), encoding="utf-8")
    A.BookkeepingApp.on_cost_center_completed(fake, "")
    assert json.loads(path.read_text(encoding="utf-8")) == {}


def test_cancel_and_broken_override_file_change_nothing(tmp_path, monkeypatch):
    fake, year_dir, notes, rebuilds = fake_app(tmp_path, monkeypatch)
    A.BookkeepingApp.on_cost_center_completed(fake, None)
    assert not (year_dir / "rebuild_overrides.json").exists() and rebuilds == []

    path = year_dir / "rebuild_overrides.json"
    path.write_text("[1, 2]", encoding="utf-8")
    A.BookkeepingApp.on_cost_center_completed(fake, "Alpha")
    assert path.read_text(encoding="utf-8") == "[1, 2]"
    assert notes and notes[0][1].get("severity") == "error" and rebuilds == []


def test_known_cost_centers_come_from_config_and_seen_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "dir_path", str(tmp_path))
    (tmp_path / "rebuild_config.json").write_text(
        json.dumps({"cost_centers": {"rules": [{"cost_center": "Beta", "keywords": ["x"]}], "vouchers": {"T1": "Alpha"}}}),
        encoding="utf-8",
    )
    fake = SimpleNamespace(browser_vouchers=[("T9", [{"Kustannuspaikka": "Gamma"}, {"Kustannuspaikka": "alpha2"}, {}])])
    assert A.BookkeepingApp.known_cost_centers(fake) == ["Alpha", "alpha2", "Beta", "Gamma"]


def test_voucher_details_table_shows_the_cost_center_column():
    class Table:
        def __init__(self):
            self.columns, self.rows = [], []

        def clear(self, columns=False):
            pass

        def add_columns(self, *names):
            self.columns = list(names)

        def add_row(self, *cells, key=None):
            self.rows.append(cells)

    table = Table()
    label = SimpleNamespace(update=lambda text: None)
    fake = SimpleNamespace(
        selected_tosite="T1/26",
        browser_vouchers=[
            ("T1/26", [{"Tili": "3000", "Selite": "x", "Debet €": "", "Kredit €": "5,00", "Kustannuspaikka": "[bold]Alpha"}])
        ],
        query_one=lambda sel, *a: table if sel == "#details-vouchers" else label,
    )
    A.BookkeepingApp.update_vouchers_details(fake)
    assert table.columns[-1] == "Kustannuspaikka"
    assert "Alpha" in table.rows[0][-1] and "[bold]" not in str(table.rows[0][-1]).replace("\\[bold]", "")


def test_accounts_tab_voucher_id_with_colon_resolves_whole_tosite():
    pushed = []
    table = SimpleNamespace(
        cursor_row=0,
        cursor_coordinate=(0, 0),
        coordinate_to_cell_key=lambda _c: SimpleNamespace(row_key=SimpleNamespace(value="A:1/26:3")),
    )

    def query_one(selector, *_a):
        if selector == "#main_tabs":
            return SimpleNamespace(active="accounts_tab")
        return table

    fake = SimpleNamespace(
        query_one=query_one,
        browser_vouchers=[("A:1/26", [{"Kustannuspaikka": "Alpha"}])],
        on_cost_center_completed=None,
        known_cost_centers=list,
        push_screen=lambda screen, callback=None: pushed.append(screen),
    )
    A.BookkeepingApp.action_edit_cost_center(fake)
    assert fake.edit_cc_tosite == "A:1/26"
    assert pushed
