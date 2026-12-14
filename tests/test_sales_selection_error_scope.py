"""A missing selected cell is recoverable; internal table bugs are not."""
from types import SimpleNamespace

import pytest
from textual.widgets.data_table import CellDoesNotExist

import app
import sales_invoice


def subject(resolve):
    notices, refreshed = [], []
    table = SimpleNamespace(cursor_row=0, row_count=1, cursor_coordinate=(0, 0),
        coordinate_to_cell_key=resolve)
    return SimpleNamespace(query_one=lambda *args: table, selected_year='2025',
        notify=lambda *args, **kw: notices.append((args, kw)),
        refresh_sales_invoices=lambda: refreshed.append(True),
        refresh_sales_registers=lambda: None), notices, refreshed


def test_internal_table_error_surfaces_without_sending_state_change(monkeypatch):
    def broken(coordinate):
        raise RuntimeError('synthetic table bug')

    marked = []
    monkeypatch.setattr(sales_invoice, 'mark_invoice_sent', marked.append)
    fake, notices, refreshed = subject(broken)
    with pytest.raises(RuntimeError, match='synthetic table bug'):
        app.BookkeepingApp.mark_selected_sales_invoice_sent(fake)
    assert not marked and not notices and not refreshed


def test_missing_cell_warns_without_side_effect(monkeypatch):
    def missing(coordinate):
        raise CellDoesNotExist('synthetic missing cell')

    marked = []
    monkeypatch.setattr(sales_invoice, 'mark_invoice_sent', marked.append)
    fake, notices, refreshed = subject(missing)
    app.BookkeepingApp.mark_selected_sales_invoice_sent(fake)
    assert notices[-1][1]['severity'] == 'warning'
    assert not marked and not refreshed


def test_selected_stable_filename_is_marked(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'dir_path', str(tmp_path))
    directory = sales_invoice.invoice_dir(str(tmp_path), '2025')
    from pathlib import Path
    path = Path(directory) / 'synthetic.json'
    path.write_text('{"invoice_number":"SYN-1"}')
    fake, notices, refreshed = subject(lambda c: (SimpleNamespace(value=path.name), None))
    app.BookkeepingApp.mark_selected_sales_invoice_sent(fake)
    import json
    assert json.loads(path.read_text())['sent']
    assert notices and refreshed == [True]
