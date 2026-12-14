import os
import sys
from datetime import date
from decimal import Decimal

import httpx
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from finvoice_parser import parse_finvoice
from maventa_client import MaventaAuthError, MaventaClient, MaventaError

FINVOICE = """<?xml version="1.0" encoding="UTF-8"?>
<Finvoice Version="3.0">
  <SellerPartyDetails>
    <SellerPartyIdentifier>3478209-8</SellerPartyIdentifier>
    <SellerOrganisationName>Maventa Oy</SellerOrganisationName>
  </SellerPartyDetails>
  <SellerInformationDetails>
    <SellerAccountDetails>
      <SellerAccountID IdentificationSchemeName="IBAN">FI8380000710184188</SellerAccountID>
      <SellerBic IdentificationSchemeName="BIC">DABAFIHH</SellerBic>
    </SellerAccountDetails>
  </SellerInformationDetails>
  <InvoiceDetails>
    <InvoiceTypeCode>INV01</InvoiceTypeCode>
    <InvoiceNumber>14032575</InvoiceNumber>
    <InvoiceDate Format="CCYYMMDD">20260731</InvoiceDate>
    <InvoiceTotalVatExcludedAmount AmountCurrencyIdentifier="EUR">2.80</InvoiceTotalVatExcludedAmount>
    <InvoiceTotalVatAmount AmountCurrencyIdentifier="EUR">0.71</InvoiceTotalVatAmount>
    <InvoiceTotalVatIncludedAmount AmountCurrencyIdentifier="EUR">3.51</InvoiceTotalVatIncludedAmount>
    <VatSpecificationDetails>
      <VatRatePercent>25.50</VatRatePercent>
    </VatSpecificationDetails>
    <PaymentTermsDetails>
      <InvoiceDueDate Format="CCYYMMDD">20260814</InvoiceDueDate>
    </PaymentTermsDetails>
  </InvoiceDetails>
  <EpiDetails>
    <EpiPartyDetails>
      <EpiBeneficiaryPartyDetails>
        <EpiNameAddressDetails>Maventa Oy</EpiNameAddressDetails>
        <EpiAccountID IdentificationSchemeName="IBAN">FI8380000710184188</EpiAccountID>
      </EpiBeneficiaryPartyDetails>
    </EpiPartyDetails>
    <EpiPaymentInstructionDetails>
      <EpiRemittanceInfoIdentifier>765090385083</EpiRemittanceInfoIdentifier>
      <EpiInstructedAmount AmountCurrencyIdentifier="EUR">3.51</EpiInstructedAmount>
    </EpiPaymentInstructionDetails>
  </EpiDetails>
</Finvoice>
"""

# Sama sanoma nimiavaruudella - osa lähettäjistä lisää sen.
FINVOICE_NS = FINVOICE.replace(
    "<Finvoice Version=\"3.0\">",
    '<ns:Finvoice xmlns:ns="urn:finvoice:3.0" Version="3.0">',
).replace("</Finvoice>", "</ns:Finvoice>")

TOKEN_RESPONSE = {"access_token": "tok-123", "token_type": "bearer", "expires_in": 3600}

INVOICE_LIST = [
    {
        "id": "inv-1",
        "number": "14032575",
        "direction": "RECEIVED",
        "sender_name": "Maventa Oy",
        "files": [
            {"id": "file-xml", "filename": "invoice.xml", "content_type": "application/xml"},
            {"id": "file-pdf", "filename": "invoice.pdf", "content_type": "application/pdf"},
        ],
    }
]


def make_client(handler, **kwargs):
    return MaventaClient(
        client_id="cid",
        client_secret="secret",
        vendor_api_key="vendor",
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


# --------------------------------------------------------------------------
# OAuth2 + REST
# --------------------------------------------------------------------------


def test_token_uses_oauth2_path_and_multipart():
    """Plan said POST /oauth/token; the real path is /oauth2/token and the
    body is multipart/form-data including vendor_api_key."""
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["method"] = request.method
        seen["ctype"] = request.headers.get("Content-Type", "")
        seen["body"] = request.content.decode("utf-8", "replace")
        return httpx.Response(200, json=TOKEN_RESPONSE)

    token = make_client(handler).get_token()

    assert token == "tok-123"
    assert seen["url"] == "https://ax.maventa.com/oauth2/token"
    assert seen["method"] == "POST"
    assert "multipart/form-data" in seen["ctype"]
    for field in ("grant_type", "client_id", "client_secret", "vendor_api_key", "scope"):
        assert field in seen["body"]


def test_token_is_cached_between_calls():
    calls = {"n": 0}

    def handler(request):
        if request.url.path == "/oauth2/token":
            calls["n"] += 1
            return httpx.Response(200, json=TOKEN_RESPONSE)
        return httpx.Response(200, json=INVOICE_LIST)

    c = make_client(handler)
    c.list_incoming_invoices()
    c.list_incoming_invoices()
    assert calls["n"] == 1


def test_list_incoming_uses_v1_invoices_with_direction():
    """Plan said GET /invoices/incoming; the real call is
    GET /v1/invoices?direction=RECEIVED."""
    seen = {}

    def handler(request):
        if request.url.path == "/oauth2/token":
            return httpx.Response(200, json=TOKEN_RESPONSE)
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("Authorization")
        return httpx.Response(200, json=INVOICE_LIST)

    invoices = make_client(handler).list_incoming_invoices()

    assert "/v1/invoices" in seen["url"]
    assert "direction=RECEIVED" in seen["url"]
    assert seen["auth"] == "Bearer tok-123"
    assert invoices[0]["number"] == "14032575"


def test_download_file_uses_files_endpoint():
    seen = {}

    def handler(request):
        if request.url.path == "/oauth2/token":
            return httpx.Response(200, json=TOKEN_RESPONSE)
        seen["url"] = str(request.url)
        return httpx.Response(200, content=b"%PDF-1.4 fake")

    data = make_client(handler).download_file("inv-1", "file-pdf")

    assert seen["url"] == "https://ax.maventa.com/v1/invoices/inv-1/files/file-pdf"
    assert data.startswith(b"%PDF")


def _content_handler(xml=None, pdf=b"%PDF-1.4 fake", seen=None):
    """Maventa palauttaa laskun sisällön GET /v1/invoices/{id} -kutsusta
    return_format-parametrilla, ei files-listasta."""
    xml = FINVOICE.encode("utf-8") if xml is None else xml

    def handler(request):
        p = request.url.path
        if p == "/oauth2/token":
            return httpx.Response(200, json=TOKEN_RESPONSE)
        if seen is not None:
            seen.append(str(request.url))
        fmt = request.url.params.get("return_format")
        if p == "/v1/invoices":
            return httpx.Response(200, json=INVOICE_LIST)
        if p == "/v1/invoices/inv-1" and fmt == "FINVOICE30":
            return httpx.Response(
                200, content=xml, headers={"content-type": "application/vnd.ax.FINVOICE30+xml"}
            )
        if p == "/v1/invoices/inv-1" and fmt == "ORIGINAL_OR_GENERATED_IMAGE":
            return httpx.Response(200, content=pdf, headers={"content-type": "application/pdf"})
        if p == "/v1/invoices/inv-1" and fmt:
            return httpx.Response(400, json={"code": "invalid_format"})
        return httpx.Response(404)

    return handler


def test_download_finvoice_uses_return_format_not_files():
    """Oikeassa vastauksessa files-lista sisältää vain liitteet ja on
    useimmiten tyhjä; sisältö pyydetään return_format=FINVOICE30:lla."""
    seen = []
    xml = make_client(_content_handler(seen=seen)).download_finvoice("inv-1", invoice={"files": []})
    assert b"<Finvoice" in xml
    assert seen == ["https://ax.maventa.com/v1/invoices/inv-1?return_format=FINVOICE30"]


def test_download_finvoice_rejects_non_xml_body():
    client = make_client(_content_handler(xml=b'{"code": "oops"}'))
    with pytest.raises(MaventaError, match="ei ollut XML"):
        client.download_finvoice("inv-1")


def test_download_pdf_uses_generated_image_format():
    seen = []
    pdf = make_client(_content_handler(seen=seen)).download_pdf("inv-1")
    assert pdf.startswith(b"%PDF")
    assert seen == [
        "https://ax.maventa.com/v1/invoices/inv-1?return_format=ORIGINAL_OR_GENERATED_IMAGE"
    ]


def test_download_pdf_rejects_non_pdf_body():
    with pytest.raises(MaventaError, match="ei ollut PDF"):
        make_client(_content_handler(pdf=b"<html/>")).download_pdf("inv-1")


def _paged_handler(total, per_page_seen, with_headers=True):
    def handler(request):
        if request.url.path == "/oauth2/token":
            return httpx.Response(200, json=TOKEN_RESPONSE)
        page = int(request.url.params["page"])
        per_page = int(request.url.params["per_page"])
        per_page_seen.append(per_page)
        start = (page - 1) * per_page
        items = [{"id": f"inv-{i}"} for i in range(start, min(start + per_page, total))]
        headers = {}
        if with_headers:
            headers = {"x-total": str(total), "x-total-pages": str(max(1, -(-total // per_page)))}
        return httpx.Response(200, json=items, headers=headers)

    return handler


@pytest.mark.parametrize("with_headers", [True, False])
def test_list_incoming_walks_every_page(with_headers):
    """Pelkkä ensimmäinen sivu jättäisi vanhimmat laskut noutamatta."""
    per_page_seen = []
    client = make_client(_paged_handler(250, per_page_seen, with_headers))
    invoices = client.list_incoming_invoices()
    assert [i["id"] for i in invoices] == [f"inv-{i}" for i in range(250)]
    assert per_page_seen == [100, 100, 100]


def test_list_incoming_exact_multiple_of_page_size_stops():
    per_page_seen = []
    invoices = make_client(_paged_handler(200, per_page_seen)).list_incoming_invoices()
    assert len(invoices) == 200
    assert len(per_page_seen) == 2


def test_list_incoming_explicit_page_fetches_only_that_page():
    per_page_seen = []
    client = make_client(_paged_handler(250, per_page_seen))
    invoices = client.list_incoming_invoices(page=2, per_page=5)
    assert [i["id"] for i in invoices] == [f"inv-{i}" for i in range(5, 10)]
    assert per_page_seen == [5]


def test_list_incoming_stops_at_page_limit(monkeypatch):
    import maventa_client

    monkeypatch.setattr(maventa_client, "MAX_LIST_PAGES", 2)

    def handler(request):
        if request.url.path == "/oauth2/token":
            return httpx.Response(200, json=TOKEN_RESPONSE)
        return httpx.Response(200, json=[{"id": "x"}] * 100, headers={"x-total-pages": "999"})

    with pytest.raises(MaventaError, match="ylitti"):
        make_client(handler).list_incoming_invoices()


def test_save_incoming_writes_pdf_and_xml(tmp_path):
    saved = make_client(_content_handler()).save_incoming_invoices(str(tmp_path))

    assert len(saved) == 1
    entry = saved[0]
    assert os.path.exists(entry["pdf_path"])
    assert os.path.exists(entry["xml_path"])
    assert entry["invoice"].supplier_name == "Maventa Oy"
    # tiedostonimessä pitää olla laskun numero, jotta se on tunnistettavissa
    assert "14032575" in os.path.basename(entry["pdf_path"])


def test_bad_credentials_raise_auth_error():
    def handler(request):
        return httpx.Response(401, json={"error": "invalid_client"})

    with pytest.raises(MaventaAuthError):
        make_client(handler).get_token()


def test_server_error_retries_then_raises():
    calls = {"n": 0}

    def handler(request):
        if request.url.path == "/oauth2/token":
            return httpx.Response(200, json=TOKEN_RESPONSE)
        calls["n"] += 1
        return httpx.Response(500)

    with pytest.raises(MaventaError):
        make_client(handler, max_retries=2, backoff=0).list_incoming_invoices()
    assert calls["n"] == 2


def test_missing_credentials_rejected_early():
    with pytest.raises(MaventaAuthError):
        MaventaClient(client_id="", client_secret="s", vendor_api_key="v")


# --------------------------------------------------------------------------
# Finvoice 3.0 -> IncomingInvoice
# --------------------------------------------------------------------------


def test_parse_finvoice_core_fields():
    inv = parse_finvoice(FINVOICE)

    assert inv.supplier_name == "Maventa Oy"
    assert inv.supplier_y_tunnus == "3478209-8"
    assert inv.invoice_number == "14032575"
    assert inv.invoice_date == date(2026, 7, 31)
    assert inv.due_date == date(2026, 8, 14)
    assert inv.iban == "FI8380000710184188"
    assert inv.bic == "DABAFIHH"
    assert inv.reference_number == "765090385083"
    assert inv.total_amount == Decimal("3.51")
    assert inv.net_amount == Decimal("2.80")
    assert inv.vat_amount == Decimal("0.71")
    assert inv.vat_rate == Decimal("25.50")
    assert inv.currency == "EUR"


def test_parse_finvoice_handles_namespaced_document():
    """Finvoice arrives with and without a namespace prefix depending on
    sender; both must parse identically."""
    assert parse_finvoice(FINVOICE_NS).invoice_number == "14032575"
    assert parse_finvoice(FINVOICE_NS).total_amount == Decimal("3.51")


def test_parse_finvoice_accepts_bytes():
    assert parse_finvoice(FINVOICE.encode("utf-8")).invoice_number == "14032575"


def test_parse_finvoice_amounts_are_decimal_not_float():
    inv = parse_finvoice(FINVOICE)
    assert isinstance(inv.total_amount, Decimal)
    assert inv.net_amount + inv.vat_amount == inv.total_amount


def test_parse_finvoice_handles_comma_decimal_separator():
    xml = FINVOICE.replace(">3.51<", ">3,51<")
    assert parse_finvoice(xml).total_amount == Decimal("3.51")


def test_parse_finvoice_missing_optional_fields_does_not_raise():
    minimal = """<?xml version="1.0"?>
    <Finvoice Version="3.0">
      <SellerPartyDetails>
        <SellerOrganisationName>Pieni Oy</SellerOrganisationName>
      </SellerPartyDetails>
      <InvoiceDetails>
        <InvoiceNumber>1</InvoiceNumber>
      </InvoiceDetails>
    </Finvoice>"""
    inv = parse_finvoice(minimal)
    assert inv.supplier_name == "Pieni Oy"
    assert inv.invoice_number == "1"
    assert inv.due_date is None
    assert inv.total_amount == Decimal("0.00")


def test_parse_finvoice_rejects_malformed_xml():
    with pytest.raises(ValueError):
        parse_finvoice("<Finvoice><unclosed>")


def test_parse_finvoice_defaults_credit_account_to_ostovelat():
    inv = parse_finvoice(FINVOICE)
    assert inv.suggested_credit_account == 2871


def test_parse_finvoice_iso_date_format_also_supported():
    xml = FINVOICE.replace(
        '<InvoiceDate Format="CCYYMMDD">20260731</InvoiceDate>',
        "<InvoiceDate>2026-07-31</InvoiceDate>",
    )
    assert parse_finvoice(xml).invoice_date == date(2026, 7, 31)


# --------------------------------------------------------------------------
# Skeema: AutoXChange swagger (Invoices_HttpApi_Entities_Invoice)
# --------------------------------------------------------------------------

REAL_SHAPE = {
    "id": "abc-123",
    "status": "RECEIVED",
    "number": "14032575",
    "reference": "765090385083",
    "date": "2026-07-31",
    "date_due": "2026-08-14",
    "sum": 3.51,
    "sum_tax": 4.35,
    "currency": "EUR",
    "sender": {
        "name": "Maventa Oy",
        "bid": "3478209-8",
        "eia": "003734782098",
        "country": "FI",
    },
    "files": [
        {"id": "F1", "filename": "lasku.xml", "mimetype": "application/xml",
         "type": "ATTACHMENT", "href": "https://ax.maventa.com/..."},
        {"id": "F2", "filename": "lasku.pdf", "mimetype": "application/pdf",
         "type": "ATTACHMENT", "href": "https://ax.maventa.com/..."},
    ],
}


def test_sender_is_a_party_object_not_a_flat_field():
    """Skeemassa ei ole sender_name-kenttää lainkaan.

    Sitä lukenut koodi sai aina None, joten tallennettujen laskujen
    tiedostonimeksi tuli "toimittaja" toimittajan nimen sijaan.
    """
    from maventa_client import sender_name

    assert sender_name(REAL_SHAPE) == "Maventa Oy"
    assert sender_name({"sender_name": "Vanha Oy"}) is None
    assert sender_name({}) is None
    assert sender_name(None) is None


def test_metadata_alone_yields_a_usable_invoice():
    """Verkkolaskun metatiedot sisältävät jo sen mitä PDF:stä arvattaisiin."""
    from maventa_client import invoice_from_metadata

    inv = invoice_from_metadata(REAL_SHAPE)
    assert inv.supplier_name == "Maventa Oy"
    assert inv.supplier_y_tunnus == "3478209-8"
    assert inv.invoice_number == "14032575"
    assert inv.reference_number == "765090385083"
    assert inv.invoice_date == date(2026, 7, 31)
    assert inv.due_date == date(2026, 8, 14)
    # sum on veroton, sum_tax verollinen (Maventan UI: Gross amount = sum_tax).
    assert inv.total_amount == Decimal("4.35")
    assert inv.vat_amount == Decimal("0.84")
    assert inv.currency == "EUR"


def test_metadata_mapper_tolerates_missing_pieces():
    from maventa_client import invoice_from_metadata

    inv = invoice_from_metadata({"number": "1"})
    assert inv.invoice_number == "1"
    assert inv.supplier_name is None
    assert inv.total_amount == Decimal("0.00")
    assert invoice_from_metadata({}).currency == "EUR"


def test_metadata_without_sum_tax_falls_back_to_sum():
    from maventa_client import invoice_from_metadata

    inv = invoice_from_metadata({"sum": 100.0})
    assert inv.total_amount == Decimal("100.0")
    assert inv.vat_amount is None


def test_metadata_real_elisa_amounts():
    """Oikean Elisan laskun luvut: UI:n Gross amount 31,98 = sum_tax."""
    from maventa_client import invoice_from_metadata

    inv = invoice_from_metadata({"sum": 25.48, "sum_tax": 31.98})
    assert inv.total_amount == Decimal("31.98")
    assert inv.vat_amount == Decimal("6.50")


def test_parse_finvoice_reads_iso_8859_15_bytes():
    """Maventa palauttaa Finvoicen ISO-8859-15:nä. UTF-8:na purkaminen
    muutti ääkköset korvausmerkeiksi."""
    xml = FINVOICE.replace(
        "Maventa Oy", "Mäkelän Sähkö € Oy"
    ).replace('<?xml version="1.0" encoding="UTF-8"?>', "")
    data = ('<?xml version="1.0" encoding="ISO-8859-15"?>\n' + xml).encode("iso-8859-15")
    assert parse_finvoice(data).supplier_name == "Mäkelän Sähkö € Oy"


def test_parse_finvoice_rejects_doctype_in_bytes():
    data = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><Finvoice/>'
    with pytest.raises(ValueError, match="DOCTYPE"):
        parse_finvoice(data)


def test_parse_finvoice_rejects_doctype_in_utf16_bytes():
    data = '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE x><Finvoice/>'.encode("utf-16")
    with pytest.raises(ValueError, match="DOCTYPE"):
        parse_finvoice(data)
