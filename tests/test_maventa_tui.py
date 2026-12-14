"""Tests for wiring Maventa sending and receiving into the TUI."""

import datetime
import json
import os
import sys
import threading
from decimal import Decimal

import httpx
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from finvoice_builder import build_finvoice
from maventa_client import (
    MaventaAuthError,
    MaventaClient,
    MaventaError,
    MaventaUncertainError,
)
from models import SalesInvoice, SalesInvoiceRow


def _sample_sales_invoice():
    return SalesInvoice(
        invoice_number="2026001",
        invoice_date=datetime.date(2026, 11, 20),
        due_date=datetime.date(2026, 12, 4),
        seller_name="Testiyritys Oy",
        seller_y_tunnus="1234567-1",
        seller_iban="FI2112345600000785",
        seller_bic="NDEAFIHH",
        seller_ovt="003712345671",
        buyer_name="Asiakas Oy",
        buyer_y_tunnus="7654321-0",
        buyer_ovt="003776543210",
        reference_number="20260013",
        rows=[
            SalesInvoiceRow(
                description="Konsultointi",
                quantity=Decimal(2),
                unit="h",
                unit_price=Decimal("100.00"),
                vat_rate=Decimal("25.5"),
            )
        ],
    )


def test_client_from_env_builds_client(monkeypatch):
    import config
    import maventa_client

    monkeypatch.setattr(config, "load_dotenv", lambda: None)
    secrets = {
        "MAVENTA_CLIENT_ID": "cid-123",
        "MAVENTA_CLIENT_SECRET": "csec-456",
        "MAVENTA_VENDOR_API_KEY": "vkey-789",
        "MAVENTA_BASE_URL": "https://ax.maventa.com",
    }
    monkeypatch.setattr(
        config,
        "get_secret",
        lambda name, required=True: secrets.get(name),
    )

    client = maventa_client.client_from_env()
    try:
        assert client.client_id == "cid-123"
        assert client.client_secret == "csec-456"
        assert client.vendor_api_key == "vkey-789"
        assert client.base_url == "https://ax.maventa.com"
    finally:
        client.close()


def test_send_sales_invoice_via_maventa_marks_sidecar_sent(tmp_path):
    from app import send_sales_invoice_file

    sidecar_path = tmp_path / "2026001_Asiakas_Oy.json"
    xml_path = tmp_path / "2026001_Asiakas_Oy.xml"
    xml_content = build_finvoice(_sample_sales_invoice())
    xml_path.write_text(xml_content, encoding="utf-8")
    sidecar_path.write_text(
        json.dumps({"invoice_number": "2026001", "sent": None}),
        encoding="utf-8",
    )

    sent_calls = []

    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def send_invoice(self, finvoice_xml, filename="invoice.xml", invoice_format="FINVOICE30"):
            sent_calls.append((finvoice_xml, filename, invoice_format))
            return {"id": "mv-inv-1", "status": "PENDING"}

    resp = send_sales_invoice_file(str(sidecar_path), client_factory=FakeClient)
    assert resp["id"] == "mv-inv-1"
    assert len(sent_calls) == 1
    assert sent_calls[0][1] == "2026001_Asiakas_Oy.xml"

    updated = json.loads(sidecar_path.read_text(encoding="utf-8"))
    assert updated["sent"]["via"] == "maventa"
    assert updated["sent"]["maventa_id"] == "mv-inv-1"
    assert updated["sent"]["status"] == "PENDING"


def test_send_sales_invoice_refuses_already_sent_and_missing_xml(tmp_path):
    from app import SalesInvoiceSendError, send_sales_invoice_file

    sidecar_path = tmp_path / "2026001_Asiakas_Oy.json"
    sidecar_path.write_text(
        json.dumps({"invoice_number": "2026001", "sent": "2026-11-20T10:00:00Z"}),
        encoding="utf-8",
    )

    with pytest.raises(SalesInvoiceSendError, match="lähetetyksi"):
        send_sales_invoice_file(str(sidecar_path), client_factory=lambda: None)

    sidecar_path.write_text(
        json.dumps({"invoice_number": "2026001", "sent": None}),
        encoding="utf-8",
    )
    with pytest.raises(SalesInvoiceSendError, match="XML"):
        send_sales_invoice_file(str(sidecar_path), client_factory=lambda: None)


def test_scan_receipt_folder_includes_einvoice_xml_and_skips_sibling_pdf(tmp_path):
    from app import scan_receipt_folder

    inbox = tmp_path / "kuitit"
    inbox.mkdir()
    einvoice_dir = tmp_path / "2026" / "tositteet" / "verkkolaskut"
    einvoice_dir.mkdir(parents=True)

    xml_path = einvoice_dir / "2026001_Elisa.xml"
    xml_path.write_text(build_finvoice(_sample_sales_invoice()), encoding="utf-8")
    # Sibling visual PDF should not produce a duplicate row
    (einvoice_dir / "2026001_Elisa.pdf").write_bytes(b"%PDF-1.4\n")

    journal = tmp_path / "päiväkirja.csv"
    journal.write_text("Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n", encoding="utf-8")

    rows = scan_receipt_folder(
        str(inbox),
        str(journal),
        extra_sources=(str(einvoice_dir),),
    )
    assert len(rows) == 1
    row = rows[0]
    assert row["path"] == str(xml_path)
    assert row["supplier"] == "Testiyritys Oy"
    assert row["date"] == "20.11.2026"
    assert row["total"] == "251,00 €"
    assert row["vat"] == "51,00 €"
    assert row["status"] == "kirjaamatta (verkkolasku)"


def test_fetch_maventa_invoices_archives_incoming(tmp_path):
    from app import fetch_maventa_invoices_for_root

    xml_bytes = build_finvoice(_sample_sales_invoice()).encode("utf-8")

    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def list_incoming_invoices(self, **params):
            return [
                {
                    "id": "mv-in-1",
                    "number": "2026001",
                    "date": "2026-11-20",
                    "sender": {"name": "Testiyritys Oy", "bid": "1234567-1"},
                }
            ]

        def download_finvoice(self, invoice_id, invoice=None):
            return xml_bytes

        def download_pdf(self, invoice_id, invoice=None):
            return b"%PDF-1.4\n"

    summary = fetch_maventa_invoices_for_root(
        str(tmp_path),
        fallback_year="2026",
        client_factory=FakeClient,
    )
    assert summary["archived"] == 1
    assert summary["errors"] == []
    einvoice_dir = tmp_path / "2026" / "tositteet" / "verkkolaskut"
    assert any(p.suffix == ".xml" for p in einvoice_dir.iterdir())
    assert any(p.suffix == ".pdf" for p in einvoice_dir.iterdir())


# -- vihamieliset tapaukset ---------------------------------------------------

def _token_ok():
    return httpx.Response(200, json={"access_token": "t", "expires_in": 3600})


def _mock_client(handler):
    return MaventaClient(
        "a", "b", "c", transport=httpx.MockTransport(handler), backoff=0
    )


def test_send_is_not_retried_after_timeout():
    posts = []

    def handler(req):
        if req.url.path == "/oauth2/token":
            return _token_ok()
        posts.append(req)
        raise httpx.ReadTimeout("reply lost", request=req)

    with pytest.raises(MaventaUncertainError, match="epävarma"):
        _mock_client(handler).send_invoice("<x/>")
    assert len(posts) == 1


def test_send_is_not_retried_after_5xx():
    posts = []

    def handler(req):
        if req.url.path == "/oauth2/token":
            return _token_ok()
        posts.append(req)
        return httpx.Response(502) if len(posts) == 1 else httpx.Response(201, json={})

    with pytest.raises(MaventaUncertainError):
        _mock_client(handler).send_invoice("<x/>")
    assert len(posts) == 1


def test_send_is_retried_after_429():
    posts = []

    def handler(req):
        if req.url.path == "/oauth2/token":
            return _token_ok()
        posts.append(req)
        if len(posts) == 1:
            return httpx.Response(429)
        return httpx.Response(201, json={"id": "x"})

    assert _mock_client(handler).send_invoice("<x/>") == {"id": "x"}
    assert len(posts) == 2


def test_get_is_still_retried_after_5xx_and_keeps_headers():
    calls = []

    def handler(req):
        if req.url.path == "/oauth2/token":
            return _token_ok()
        calls.append(req)
        if len(calls) == 1:
            return httpx.Response(502)
        return httpx.Response(200, json=[])

    client = _mock_client(handler)
    client._request("GET", "/v1/invoices", headers={"X-Test": "1"})
    assert len(calls) == 2
    assert all(c.headers.get("X-Test") == "1" for c in calls)


def test_list_endpoint_rejects_non_container_json():
    def handler(req):
        if req.url.path == "/oauth2/token":
            return _token_ok()
        return httpx.Response(200, json="oops")

    with pytest.raises(MaventaError, match="odottamatonta"):
        _mock_client(handler).list_incoming_invoices()


def _set_env(monkeypatch, base_url):
    import config

    monkeypatch.setattr(config, "load_dotenv", lambda: None)
    secrets = {
        "MAVENTA_CLIENT_ID": "a",
        "MAVENTA_CLIENT_SECRET": "b",
        "MAVENTA_VENDOR_API_KEY": "c",
        "MAVENTA_BASE_URL": base_url,
    }
    monkeypatch.setattr(config, "get_secret", lambda n, required=True: secrets.get(n))


@pytest.mark.parametrize("url", ["http://ax.maventa.com", "ax.maventa.com", "https://"])
def test_client_from_env_requires_https(monkeypatch, url):
    import maventa_client

    _set_env(monkeypatch, url)
    with pytest.raises(MaventaAuthError, match="https"):
        maventa_client.client_from_env()


def test_client_from_env_wraps_unreadable_env(monkeypatch):
    import config
    import maventa_client

    def boom():
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad")

    monkeypatch.setattr(config, "load_dotenv", boom)
    with pytest.raises(MaventaAuthError, match=".env"):
        maventa_client.client_from_env()


def _sidecar(tmp_path, sent=None):
    sidecar = tmp_path / "1_A.json"
    sidecar.write_text(json.dumps({"invoice_number": "1", "sent": sent}), encoding="utf-8")
    (tmp_path / "1_A.xml").write_text("<Finvoice/>", encoding="utf-8")
    return sidecar


class _StubClient:
    def __init__(self, resp=None, **methods):
        self.resp = resp
        self.calls = 0
        for name, fn in methods.items():
            setattr(self, name, fn)

    def __call__(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def send_invoice(self, *args, **kwargs):
        self.calls += 1
        return self.resp


def test_send_reports_loudly_when_sidecar_cannot_be_marked(tmp_path, monkeypatch):
    import sales_invoice
    from app import SalesInvoiceSendError, send_sales_invoice_file

    sidecar = _sidecar(tmp_path)
    monkeypatch.setattr(sales_invoice, "mark_invoice_sent", lambda *a, **k: False)
    with pytest.raises(SalesInvoiceSendError, match="LÄHETETTIIN.*mv-1"):
        send_sales_invoice_file(str(sidecar), client_factory=_StubClient({"id": "mv-1"}))


@pytest.mark.parametrize("resp", [[{"id": "x"}], "ok", None])
def test_send_marks_sent_even_for_unexpected_response(tmp_path, resp):
    from app import send_sales_invoice_file

    sidecar = _sidecar(tmp_path)
    assert send_sales_invoice_file(str(sidecar), client_factory=_StubClient(resp)) == {}
    sent = json.loads(sidecar.read_text(encoding="utf-8"))["sent"]
    assert sent["via"] == "maventa"
    assert sent["maventa_id"] is None


def test_send_refuses_non_object_sidecar(tmp_path):
    from app import SalesInvoiceSendError, send_sales_invoice_file

    sidecar = tmp_path / "1_A.json"
    sidecar.write_text("[]", encoding="utf-8")
    with pytest.raises(SalesInvoiceSendError, match="JSON-olio"):
        send_sales_invoice_file(str(sidecar), client_factory=_StubClient({}))


def test_send_wraps_client_construction_errors(tmp_path):
    from app import SalesInvoiceSendError, send_sales_invoice_file

    sidecar = _sidecar(tmp_path)

    def boom():
        raise OSError("env unreadable")

    with pytest.raises(SalesInvoiceSendError, match="env unreadable"):
        send_sales_invoice_file(str(sidecar), client_factory=boom)


def test_concurrent_send_of_same_invoice_is_refused(tmp_path):
    from app import SalesInvoiceSendError, send_sales_invoice_file

    sidecar = _sidecar(tmp_path)
    entered = threading.Event()
    release = threading.Event()

    def slow_send(*args, **kwargs):
        entered.set()
        release.wait(5)
        return {"id": "mv-1"}

    stub = _StubClient(send_invoice=slow_send)
    first = threading.Thread(
        target=send_sales_invoice_file, args=(str(sidecar),), kwargs={"client_factory": stub}
    )
    first.start()
    try:
        assert entered.wait(5)
        with pytest.raises(SalesInvoiceSendError, match="käynnissä"):
            send_sales_invoice_file(str(sidecar), client_factory=_StubClient({"id": "mv-2"}))
    finally:
        release.set()
        first.join(5)
    assert json.loads(sidecar.read_text(encoding="utf-8"))["sent"]["maventa_id"] == "mv-1"
    # Lukko vapautuu: seuraava yritys kaatuu jo-lähetetty-tarkistukseen.
    with pytest.raises(SalesInvoiceSendError, match="lähetetyksi"):
        send_sales_invoice_file(str(sidecar), client_factory=_StubClient({}))


def test_manual_mark_keeps_maventa_evidence(tmp_path):
    from app import SalesInvoiceSendError, mark_sales_invoice_sent_manually

    sidecar = _sidecar(tmp_path, sent={"via": "maventa", "maventa_id": "mv-1"})
    with pytest.raises(SalesInvoiceSendError, match="lähetetyksi"):
        mark_sales_invoice_sent_manually(str(sidecar))
    assert json.loads(sidecar.read_text(encoding="utf-8"))["sent"]["maventa_id"] == "mv-1"


def test_manual_mark_marks_draft(tmp_path):
    from app import mark_sales_invoice_sent_manually

    sidecar = _sidecar(tmp_path)
    mark_sales_invoice_sent_manually(str(sidecar))
    assert json.loads(sidecar.read_text(encoding="utf-8"))["sent"]


def test_fetch_reports_disk_error_per_invoice(tmp_path, monkeypatch):
    import retention
    from app import fetch_maventa_invoices_for_root

    def boom(*args, **kwargs):
        raise PermissionError("read-only")

    monkeypatch.setattr(retention, "store_invoice", boom)
    stub = _StubClient(
        list_incoming_invoices=lambda **p: [{"id": "1"}, {"id": "2"}],
        download_finvoice=lambda *a, **k: b"<x/>",
        download_pdf=lambda *a, **k: None,
    )
    summary = fetch_maventa_invoices_for_root(str(tmp_path), "2026", client_factory=stub)
    assert summary["archived"] == 0
    assert summary["errors"] == ["read-only", "read-only"]


def test_fetch_records_non_object_metadata(tmp_path):
    from app import fetch_maventa_invoices_for_root

    stub = _StubClient(list_incoming_invoices=lambda **p: ["weird", None])
    summary = fetch_maventa_invoices_for_root(str(tmp_path), "2026", client_factory=stub)
    assert summary["archived"] == 0
    assert len(summary["errors"]) == 2


@pytest.mark.parametrize(
    "exc", [OSError("env"), UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad"), MaventaError("x")]
)
def test_fetch_wraps_expected_failures(tmp_path, exc):
    from app import MaventaFetchError, fetch_maventa_invoices_for_root

    def boom():
        raise exc

    with pytest.raises(MaventaFetchError):
        fetch_maventa_invoices_for_root(str(tmp_path), "2026", client_factory=boom)


def test_concurrent_fetch_is_refused(tmp_path):
    from app import MaventaFetchError, fetch_maventa_invoices_for_root

    entered = threading.Event()
    release = threading.Event()

    def slow_list(**params):
        entered.set()
        release.wait(5)
        return []

    first = threading.Thread(
        target=fetch_maventa_invoices_for_root,
        args=(str(tmp_path), "2026"),
        kwargs={"client_factory": _StubClient(list_incoming_invoices=slow_list)},
    )
    first.start()
    try:
        assert entered.wait(5)
        with pytest.raises(MaventaFetchError, match="käynnissä"):
            fetch_maventa_invoices_for_root(
                str(tmp_path), "2026",
                client_factory=_StubClient(list_incoming_invoices=lambda **p: []),
            )
    finally:
        release.set()
        first.join(5)
    # Lukko vapautuu.
    fetch_maventa_invoices_for_root(
        str(tmp_path), "2026", client_factory=_StubClient(list_incoming_invoices=lambda **p: [])
    )


def test_scan_shows_broken_einvoice_xml_as_read_error(tmp_path):
    from app import scan_receipt_folder

    einvoices = tmp_path / "v"
    einvoices.mkdir()
    (einvoices / "bad.xml").write_text("<Finvoice><unclosed>", encoding="utf-8")
    (einvoices / "dtd.xml").write_text('<!DOCTYPE x [<!ENTITY a "b">]><x/>', encoding="utf-8")
    (einvoices / "bin.xml").write_bytes(b"\xff\xfe\x00garbage")
    journal = tmp_path / "j.csv"
    journal.write_text("Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n", encoding="utf-8")
    rows = scan_receipt_folder(
        str(tmp_path / "none"), str(journal), extra_sources=(str(einvoices),)
    )
    assert len(rows) == 3
    assert all(r["status"].startswith("lukuvirhe") for r in rows)


# -- atomiset kirjoitukset ----------------------------------------------------


def test_atomic_write_keeps_old_file_when_replace_fails(tmp_path, monkeypatch):
    import paths

    target = tmp_path / "x.json"
    target.write_text('{"vanha": true}', encoding="utf-8")

    def broken_replace(src, dst):
        raise OSError("virtakatko")

    monkeypatch.setattr(paths.os, "replace", broken_replace)
    with pytest.raises(OSError):
        paths.atomic_write(str(target), '{"uusi": true}')
    assert target.read_text(encoding="utf-8") == '{"vanha": true}'
    assert [p.name for p in tmp_path.iterdir()] == ["x.json"]


def test_atomic_write_preserves_mode_and_leaves_no_temp(tmp_path):
    import paths

    target = tmp_path / "x.json"
    target.write_text("a", encoding="utf-8")
    os.chmod(target, 0o640)
    paths.atomic_write(str(target), b"b")
    assert target.read_bytes() == b"b"
    assert os.stat(target).st_mode & 0o777 == 0o640
    assert [p.name for p in tmp_path.iterdir()] == ["x.json"]


def test_mark_sent_failure_mid_write_keeps_sidecar_readable(tmp_path, monkeypatch):
    import paths
    from app import SalesInvoiceSendError, send_sales_invoice_file

    sidecar = _sidecar(tmp_path)
    before = sidecar.read_text(encoding="utf-8")
    monkeypatch.setattr(
        paths.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("katko"))
    )
    with pytest.raises(SalesInvoiceSendError, match="LÄHETETTIIN"):
        send_sales_invoice_file(str(sidecar), client_factory=_StubClient({"id": "mv-1"}))
    assert sidecar.read_text(encoding="utf-8") == before
    json.loads(before)


def test_store_invoice_leaves_no_partial_voucher(tmp_path, monkeypatch):
    import paths
    import retention

    monkeypatch.setattr(
        paths.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("katko"))
    )
    with pytest.raises(OSError):
        retention.store_invoice(
            str(tmp_path), {"id": "1", "number": "N1"}, xml_bytes=b"<x/>",
            fallback_year="2026",
        )
    target = tmp_path / "2026" / "tositteet" / "verkkolaskut"
    # Puolikas XML olisi myöhemmällä noudolla "jo arkistoitu" eikä korjaantuisi.
    assert list(target.iterdir()) == []


# -- jo arkistoitujen ohitus --------------------------------------------------


class _CountingClient(_StubClient):
    def __init__(self, metas):
        super().__init__()
        self.metas = metas
        self.downloads = []

    def list_incoming_invoices(self, **params):
        return self.metas

    def download_finvoice(self, invoice_id, invoice=None):
        self.downloads.append(("xml", invoice_id))
        return build_finvoice(_sample_sales_invoice()).encode("utf-8")

    def download_pdf(self, invoice_id, invoice=None):
        self.downloads.append(("pdf", invoice_id))
        return b"%PDF-1.4\n"


_META = {
    "id": "mv-in-1",
    "number": "2026001",
    "date": "2026-11-20",
    "sender": {"name": "Testiyritys Oy", "bid": "1234567-1"},
}


def test_second_fetch_skips_archived_invoices_without_downloading(tmp_path):
    """Maventa laskuttaa sisällön noudosta ja ohjeistaa olemaan noutamatta
    samaa laskua uudelleen."""
    from app import fetch_maventa_invoices_for_root

    first = _CountingClient([_META])
    summary = fetch_maventa_invoices_for_root(str(tmp_path), "2026", client_factory=first)
    assert summary["archived"] == 1 and summary["skipped"] == 0

    second = _CountingClient([_META])
    summary = fetch_maventa_invoices_for_root(str(tmp_path), "2026", client_factory=second)
    assert summary == {**summary, "archived": 0, "skipped": 1, "errors": []}
    assert second.downloads == []


def test_missing_archived_file_is_fetched_again(tmp_path):
    from app import fetch_maventa_invoices_for_root

    fetch_maventa_invoices_for_root(
        str(tmp_path), "2026", client_factory=_CountingClient([_META])
    )
    einvoices = tmp_path / "2026" / "tositteet" / "verkkolaskut"
    next(einvoices.glob("*.xml")).unlink()

    again = _CountingClient([_META])
    summary = fetch_maventa_invoices_for_root(str(tmp_path), "2026", client_factory=again)
    assert summary["archived"] == 1
    assert ("xml", "mv-in-1") in again.downloads


def test_different_invoice_with_same_name_is_not_skipped(tmp_path):
    """Sama numero ja lähettäjä mutta eri Maventa-id: ei ohiteta."""
    import retention

    client = _CountingClient([_META])
    retention.archive_incoming(client, str(tmp_path), fallback_year="2026")
    other = {**_META, "id": "mv-in-2"}
    assert not retention.is_archived(
        str(tmp_path), other, datetime.date(2026, 11, 20), "2026"
    )
    assert retention.is_archived(str(tmp_path), _META, datetime.date(2026, 11, 20), "2026")


# -- liitteet -----------------------------------------------------------------


class _AttachmentClient(_CountingClient):
    def __init__(self, metas, files, fail=()):
        super().__init__(metas)
        self.files = files
        self.fail = set(fail)

    def download_file(self, invoice_id, file_id):
        self.downloads.append(("file", file_id))
        if file_id in self.fail:
            raise MaventaError("503")
        return self.files[file_id]


def _meta_with_files(*files):
    return {**_META, "files": [
        {"id": fid, "filename": name, "type": "ATTACHMENT", "mimetype": "text/csv"}
        for fid, name in files
    ]}


def _einvoice_dir(tmp_path):
    return tmp_path / "2026" / "tositteet" / "verkkolaskut"


def test_attachments_are_archived_with_checksums(tmp_path):
    import retention

    meta = _meta_with_files(("F1", "erittely.csv"))
    client = _AttachmentClient([meta], {"F1": b"rivi;1\n"})
    [result] = retention.archive_incoming(client, str(tmp_path), fallback_year="2026")

    stored = _einvoice_dir(tmp_path) / "liitteet" / "2026001_Testiyritys_Oy" / "erittely.csv"
    assert stored.read_bytes() == b"rivi;1\n"
    assert result["attachment_paths"] == [str(stored)]
    sidecar = result["sidecar"]
    assert sidecar["attachments"] == [
        {"file_id": "F1", "filename": "erittely.csv",
         "path": "liitteet/2026001_Testiyritys_Oy/erittely.csv"}
    ]
    assert "liitteet/2026001_Testiyritys_Oy/erittely.csv" in sidecar["sha256"]
    assert retention.verify_stored(str(tmp_path), "2026") == []


def test_tampered_attachment_is_detected(tmp_path):
    import retention

    client = _AttachmentClient([_meta_with_files(("F1", "a.csv"))], {"F1": b"alkup"})
    retention.archive_incoming(client, str(tmp_path), fallback_year="2026")
    (_einvoice_dir(tmp_path) / "liitteet" / "2026001_Testiyritys_Oy" / "a.csv").write_bytes(b"muutettu")
    problems = retention.verify_stored(str(tmp_path), "2026")
    assert [p["problem"] for p in problems] == ["tarkistussumma ei täsmää"]


@pytest.mark.parametrize(
    "hostile", ["../../../evil.csv", "..", "", "/etc/passwd", "..\\..\\evil.csv", ".hidden"]
)
def test_hostile_attachment_names_stay_inside_the_invoice_folder(tmp_path, hostile):
    import retention

    client = _AttachmentClient([_meta_with_files(("F1", hostile))], {"F1": b"x"})
    [result] = retention.archive_incoming(client, str(tmp_path), fallback_year="2026")
    folder = (_einvoice_dir(tmp_path) / "liitteet" / "2026001_Testiyritys_Oy").resolve()
    [path] = result["attachment_paths"]
    assert os.path.dirname(os.path.realpath(path)) == str(folder)
    assert not os.path.basename(path).startswith(".")
    assert not (tmp_path / "evil.csv").exists()


def test_duplicate_attachment_names_do_not_overwrite_each_other(tmp_path):
    import retention

    meta = _meta_with_files(("F1", "liite.pdf"), ("F2", "liite.pdf"))
    client = _AttachmentClient([meta], {"F1": b"eka", "F2": b"toka"})
    [result] = retention.archive_incoming(client, str(tmp_path), fallback_year="2026")
    from pathlib import Path

    contents = sorted(Path(p).read_bytes() for p in result["attachment_paths"])
    assert contents == [b"eka", b"toka"]


def test_failed_attachment_is_reported_and_fetched_again(tmp_path):
    from app import fetch_maventa_invoices_for_root

    meta = _meta_with_files(("F1", "a.csv"), ("F2", "b.csv"))
    files = {"F1": b"a", "F2": b"b"}
    first = _AttachmentClient([meta], files, fail={"F2"})
    summary = fetch_maventa_invoices_for_root(str(tmp_path), "2026", client_factory=first)
    assert summary["archived"] == 1
    assert len(summary["errors"]) == 1 and "b.csv" in summary["errors"][0]
    sidecar_path = _einvoice_dir(tmp_path) / "2026001_Testiyritys_Oy.json"
    assert json.loads(sidecar_path.read_text(encoding="utf-8"))["missing_attachments"]

    second = _AttachmentClient([meta], files)
    summary = fetch_maventa_invoices_for_root(str(tmp_path), "2026", client_factory=second)
    assert summary["archived"] == 1 and summary["errors"] == []
    assert ("file", "F2") in second.downloads
    sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    assert "missing_attachments" not in sidecar
    assert {a["file_id"] for a in sidecar["attachments"]} == {"F1", "F2"}

    third = _AttachmentClient([meta], files)
    summary = fetch_maventa_invoices_for_root(str(tmp_path), "2026", client_factory=third)
    assert summary["skipped"] == 1 and third.downloads == []


def test_invoice_archived_before_attachment_support_is_completed(tmp_path):
    import retention

    retention.archive_incoming(_CountingClient([_META]), str(tmp_path), fallback_year="2026")
    meta = _meta_with_files(("F1", "a.csv"))
    assert not retention.is_archived(str(tmp_path), meta, datetime.date(2026, 11, 20), "2026")
    client = _AttachmentClient([meta], {"F1": b"a"})
    retention.archive_incoming(client, str(tmp_path), fallback_year="2026")
    assert retention.is_archived(str(tmp_path), meta, datetime.date(2026, 11, 20), "2026")


def test_scan_does_not_list_attachments_as_receipts(tmp_path):
    import retention
    from app import scan_receipt_folder

    meta = _meta_with_files(("F1", "kuva.pdf"))
    client = _AttachmentClient([meta], {"F1": b"%PDF-1.4\n"})
    retention.archive_incoming(client, str(tmp_path), fallback_year="2026")
    journal = tmp_path / "j.csv"
    journal.write_text("Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n", encoding="utf-8")
    rows = scan_receipt_folder(
        str(tmp_path / "none"), str(journal), extra_sources=(str(_einvoice_dir(tmp_path)),)
    )
    assert [r["name"] for r in rows] == ["2026001_Testiyritys_Oy.xml"]
