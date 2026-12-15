"""Lähettämättömän myyntilaskun muokkaus pitää numeron ja viitteen."""

import json
import os
from types import SimpleNamespace

import app
import sales_invoice as si
from tests.test_sales_invoice import CONFIG, DATA


def _root(tmp_path, monkeypatch):
    (tmp_path / "rebuild_config.json").write_text(json.dumps(CONFIG), encoding="utf-8")
    monkeypatch.setattr(app, "dir_path", str(tmp_path))
    return tmp_path


def _saved(tmp_path, data=DATA):
    invoice = si.build_invoice(data, root_dir=str(tmp_path))
    result = si.save_invoice(invoice, root_dir=str(tmp_path))
    return invoice, os.path.splitext(result["pdf_path"])[0] + ".json"


def _dialog(client, rows, template):
    fields = {"#sales-client-select": client["id"], "#sales-invoice-due-days": "14",
              "#sales-invoice-date": template["paiva"], "#sales-invoice-note": "",
              "#sales-invoice-buyer-ref": ""}
    dismissed, messages = [], []
    fake = SimpleNamespace(
        draft_id=None, registry={"clients": [client]}, invoice_rows=rows,
        edit_number=template.get("muokkaa_numero"), edit_reference=template.get("muokkaa_viite"),
        edit_sidecar=template.get("muokkaa_tiedosto"),
        query_one=lambda selector, kind: SimpleNamespace(value=fields.get(selector), update=messages.append),
        dismiss=dismissed.append,
    )
    return fake, dismissed, messages


def test_editing_keeps_number_and_reference_and_replaces_files(tmp_path, monkeypatch):
    root = _root(tmp_path, monkeypatch)
    original, sidecar = _saved(root)
    template = {"paiva": "2026-09-08", "muokkaa_numero": original.invoice_number,
                "muokkaa_viite": original.reference_number, "muokkaa_tiedosto": sidecar}
    client = {"id": "c1", **DATA["asiakas"]}
    rows = [{"kuvaus": "Konsultointi", "maara": "12", "yksikko": "h", "hinta": "100.00", "alv": "25.5"}]

    fake, dismissed, messages = _dialog(client, rows, template)
    app.SalesInvoiceModal.create_pressed(fake)

    assert dismissed, messages
    edited = dismissed[0]["invoice"]
    assert edited.invoice_number == original.invoice_number
    assert edited.reference_number == original.reference_number
    assert si.existing_numbers(str(root), "2026") == [original.invoice_number]
    with open(sidecar, encoding="utf-8") as f:
        assert json.load(f)["net_total"] == "1200.00"


def test_renamed_buyer_retires_the_old_files(tmp_path, monkeypatch):
    root = _root(tmp_path, monkeypatch)
    original, sidecar = _saved(root)
    template = {"paiva": "2026-09-08", "muokkaa_numero": original.invoice_number,
                "muokkaa_viite": original.reference_number, "muokkaa_tiedosto": sidecar}
    client = {"id": "c2", **DATA["asiakas"], "nimi": "Toinen Asiakas Oy"}
    rows = [{"kuvaus": "Konsultointi", "maara": "1", "yksikko": "h", "hinta": "100.00", "alv": "25.5"}]

    fake, dismissed, _ = _dialog(client, rows, template)
    app.SalesInvoiceModal.create_pressed(fake)

    assert dismissed
    assert not os.path.exists(sidecar)
    assert os.path.exists(sidecar + ".korvattu")
    assert si.existing_numbers(str(root), "2026") == [original.invoice_number]


def test_a_sent_invoice_is_not_opened_for_editing(tmp_path, monkeypatch):
    root = _root(tmp_path, monkeypatch)
    _, sidecar = _saved(root)
    with open(sidecar, encoding="utf-8") as f:
        data = json.load(f)
    data["sent"] = {"via": "maventa"}
    with open(sidecar, "w", encoding="utf-8") as f:
        json.dump(data, f)

    notes, opened = [], []
    fake = SimpleNamespace(
        notify=lambda message, **kw: notes.append(message),
        create_sales_invoice=opened.append,
        _sales_payment_state=lambda directory: (None, set()),
    )
    monkeypatch.setattr(app.BookkeepingApp, "_selected_sales_invoice_sidecar", lambda self: sidecar)
    app.BookkeepingApp.edit_selected_unsent_sales_invoice(fake)

    assert not opened
    assert "lähettämätöntä" in notes[0]


def test_open_pdf_launches_the_viewer_for_the_selected_invoice(tmp_path, monkeypatch):
    root = _root(tmp_path, monkeypatch)
    _, sidecar = _saved(root)
    launched = []
    monkeypatch.setattr(app.subprocess, "Popen", lambda args, **kw: launched.append(args))
    monkeypatch.setattr(app.BookkeepingApp, "_selected_sales_invoice_sidecar", lambda self: sidecar)
    fake = SimpleNamespace(notify=lambda *a, **kw: None)

    app.BookkeepingApp.open_selected_sales_invoice_pdf(fake)

    assert launched and launched[0][-1] == os.path.splitext(sidecar)[0] + ".pdf"
