import os
import sys
from datetime import date
from decimal import Decimal

import httpx
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from finvoice_builder import build_finvoice
from finvoice_parser import parse_finvoice
from maventa_client import MaventaClient, MaventaError
from models import SalesInvoice, SalesInvoiceRow


def make_invoice(**overrides):
    data = {
        "invoice_number": "2026001",
        "invoice_date": date(2026, 8, 4),
        "due_date": date(2026, 8, 18),
        "seller_name": "Vikasietotila Oy",
        "seller_y_tunnus": "1234567-1",
        "seller_iban": "FI2112345600000785",
        "seller_bic": "NDEAFIHH",
        "buyer_name": "Asiakas Oy",
        "buyer_y_tunnus": "1234567-8",
        "buyer_ovt": "003712345678",
        "reference_number": "1234561",
        "rows": [
            SalesInvoiceRow(
                description="Konsultointi elokuu",
                quantity=Decimal(10),
                unit_price=Decimal("100.00"),
                vat_rate=Decimal("25.5"),
            )
        ],
    }
    data.update(overrides)
    return SalesInvoice(**data)


# --------------------------------------------------------------------------
# Summat
# --------------------------------------------------------------------------


def test_totals_use_finnish_standard_rate():
    inv = make_invoice()
    assert inv.net_total == Decimal("1000.00")
    assert inv.vat_total == Decimal("255.00")
    assert inv.total == Decimal("1255.00")


def test_totals_round_per_row_to_cents():
    inv = make_invoice(
        rows=[
            SalesInvoiceRow(description="a", quantity=Decimal(3),
                            unit_price=Decimal("0.335"), vat_rate=Decimal("25.5")),
        ]
    )
    assert inv.net_total == Decimal("1.01")
    assert inv.vat_total == Decimal("0.26")
    assert inv.total == inv.net_total + inv.vat_total


def test_mixed_vat_rates_are_summed_correctly():
    inv = make_invoice(
        rows=[
            SalesInvoiceRow(description="palvelu", quantity=Decimal(1),
                            unit_price=Decimal("100.00"), vat_rate=Decimal("25.5")),
            SalesInvoiceRow(description="kirja", quantity=Decimal(1),
                            unit_price=Decimal("100.00"), vat_rate=Decimal(14)),
        ]
    )
    assert inv.net_total == Decimal("200.00")
    assert inv.vat_total == Decimal("39.50")
    assert inv.total == Decimal("239.50")


def test_invoice_requires_at_least_one_row():
    with pytest.raises(ValueError):
        make_invoice(rows=[])


def test_due_date_cannot_precede_invoice_date():
    with pytest.raises(ValueError):
        make_invoice(invoice_date=date(2026, 8, 4), due_date=date(2026, 8, 1))


# --------------------------------------------------------------------------
# XML
# --------------------------------------------------------------------------


def test_build_produces_finvoice_3_root():
    xml = build_finvoice(make_invoice())
    assert xml.startswith("<?xml")
    assert "<Finvoice" in xml
    assert 'Version="3.0"' in xml


def test_built_invoice_round_trips_through_the_parser():
    """Sama jäsennin lukee saapuvat laskut; jos oma XML ei kelpaa sille,
    se ei kelpaa vastaanottajallekaan."""
    original = make_invoice()
    parsed = parse_finvoice(build_finvoice(original))

    assert parsed.supplier_name == "Vikasietotila Oy"
    assert parsed.supplier_y_tunnus == "1234567-1"
    assert parsed.invoice_number == "2026001"
    assert parsed.invoice_date == date(2026, 8, 4)
    assert parsed.due_date == date(2026, 8, 18)
    assert parsed.iban == "FI2112345600000785"
    assert parsed.reference_number == "1234561"
    assert parsed.total_amount == original.total
    assert parsed.net_amount == original.net_total
    assert parsed.vat_amount == original.vat_total


def test_buyer_ovt_is_included_for_einvoice_routing():
    xml = build_finvoice(make_invoice())
    assert "003712345678" in xml
    assert "Asiakas Oy" in xml


def test_dates_use_ccyymmdd_format():
    xml = build_finvoice(make_invoice())
    assert ">20260804<" in xml
    assert ">20260818<" in xml


def test_special_characters_are_escaped():
    xml = build_finvoice(make_invoice(buyer_name="Autio & Kumpp. <Oy>"))
    assert "&amp;" in xml
    assert "<Oy>" not in xml
    # ja pysyy silti jäsennettävänä
    assert parse_finvoice(xml).invoice_number == "2026001"


def test_row_descriptions_appear_in_xml():
    xml = build_finvoice(make_invoice())
    assert "Konsultointi elokuu" in xml


# --------------------------------------------------------------------------
# Lähetys
# --------------------------------------------------------------------------


TOKEN = {"access_token": "tok", "expires_in": 3600}


def test_send_invoice_posts_multipart_to_v1_invoices():
    seen = {}

    def handler(request):
        if request.url.path == "/oauth2/token":
            return httpx.Response(200, json=TOKEN)
        seen["url"] = str(request.url)
        seen["method"] = request.method
        seen["ctype"] = request.headers.get("Content-Type", "")
        seen["body"] = request.content.decode("utf-8", "replace")
        return httpx.Response(200, json={"id": "sent-1", "status": "RECEIVED"})

    client = MaventaClient(
        client_id="c", client_secret="s", vendor_api_key="v",
        transport=httpx.MockTransport(handler),
    )
    result = client.send_invoice(build_finvoice(make_invoice()))

    assert result["id"] == "sent-1"
    assert seen["url"] == "https://ax.maventa.com/v1/invoices"
    assert seen["method"] == "POST"
    assert "multipart/form-data" in seen["ctype"]
    assert "Finvoice" in seen["body"]


def test_get_invoice_status_reads_v1_invoice():
    def handler(request):
        if request.url.path == "/oauth2/token":
            return httpx.Response(200, json=TOKEN)
        if request.url.path == "/v1/invoices/sent-1":
            return httpx.Response(200, json={"id": "sent-1", "status": "DELIVERED"})
        return httpx.Response(404)

    client = MaventaClient(
        client_id="c", client_secret="s", vendor_api_key="v",
        transport=httpx.MockTransport(handler),
    )
    assert client.get_invoice_status("sent-1") == "DELIVERED"


def test_send_invoice_surfaces_rejection():
    def handler(request):
        if request.url.path == "/oauth2/token":
            return httpx.Response(200, json=TOKEN)
        return httpx.Response(422, text="invalid recipient")

    client = MaventaClient(
        client_id="c", client_secret="s", vendor_api_key="v",
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(MaventaError) as exc:
        client.send_invoice("<Finvoice/>")
    assert "invalid recipient" in str(exc.value)


# --------------------------------------------------------------------------
# Skeema: Finanssiala ry:n Finvoice3.0.xsd (finvoice_schema/, versio 27.9.2023)
# --------------------------------------------------------------------------

SCHEMA_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "finvoice_schema", "Finvoice3.0.xsd")


def _schema_errors(xml_text):
    from lxml import etree

    schema = etree.XMLSchema(etree.parse(SCHEMA_PATH))
    schema.validate(etree.fromstring(xml_text.encode("utf-8")))
    return [e.message for e in schema.error_log]


@pytest.mark.parametrize("overrides", [
    {},
    {"seller_bic": None, "buyer_ovt": None, "buyer_y_tunnus": None},
    {"seller_ovt": "003712345671", "seller_operator": "003721291126",
     "buyer_operator": "BAWCFI22", "buyer_street": "PL 226", "buyer_postcode": "00045",
     "buyer_city": "Nokia", "reference_number": "RF471234567890"},
    {"buyer_reference": "Riikka Virranta / Suomen Lehdistö"},
    {"rows": [SalesInvoiceRow(description="Puolikas", quantity=Decimal("1.5"), unit="h",
                              unit_price=Decimal("99.99"), vat_rate=Decimal(14)),
              SalesInvoiceRow(description="Nolla", quantity=Decimal(1),
                              unit_price=Decimal(10), vat_rate=Decimal(0),
                              vat_exemption_reason="Veroton, AVL 45 §")]},
])
def test_finvoice_is_valid_against_the_schema(overrides):
    assert _schema_errors(build_finvoice(make_invoice(**overrides))) == []


def test_routing_frame_only_with_both_operators():
    assert "MessageTransmissionDetails" not in build_finvoice(make_invoice(buyer_operator="BAWCFI22"))
    xml = build_finvoice(make_invoice(seller_ovt="003712345671", seller_operator="003721291126",
                                      buyer_operator="BAWCFI22"))
    assert "<ToIdentifier SchemeID=\"0037\">003712345678</ToIdentifier>" in xml
    assert "<ToIntermediator>BAWCFI22</ToIntermediator>" in xml


def test_amounts_use_a_decimal_comma():
    xml = build_finvoice(make_invoice())
    assert "<InvoiceTotalVatIncludedAmount AmountCurrencyIdentifier=\"EUR\">1255,00<" in xml
    assert "<RowVatRatePercent>25,5</RowVatRatePercent>" in xml


def test_matches_what_kitsas_sent_through_maventa():
    xml = build_finvoice(make_invoice(seller_ovt="003712345671", seller_operator="003721291126",
                                      buyer_operator="003721291126"))
    assert '<FromIdentifier SchemeID="0037">003712345671</FromIdentifier>' in xml
    assert "<SellerOrganisationTaxCode>FI12345671</SellerOrganisationTaxCode>" in xml
    assert "<InvoiceTypeCodeUN>380</InvoiceTypeCodeUN>" in xml
    assert "<EpiPaymentMeansCode>58</EpiPaymentMeansCode>" in xml
    assert _schema_errors(xml) == []


@pytest.mark.parametrize("percent", [None, Decimal(8), Decimal("10.5")])
def test_payment_terms_carry_notice_period_and_late_interest(percent):
    xml = build_finvoice(make_invoice(payment_notice_days=8, late_interest_percent=percent))
    assert "<Header>Huomautusaika</Header><Value>8 pv</Value>" in xml
    if percent is None:
        assert "Viivästyskorko korkolain mukaan" in xml
    else:
        assert f"<PaymentOverDueFinePercent>{str(percent).replace('.', ',')}<" in xml
    assert _schema_errors(xml) == []


def test_vat_exempt_row_gets_code_e_and_reason():
    invoice = make_invoice(rows=[
        SalesInvoiceRow(description="Juttu", unit_price=Decimal(500), vat_rate=Decimal("25.5")),
        SalesInvoiceRow(description="Tekijänoikeus", unit_price=Decimal(300), vat_rate=Decimal(0),
                        vat_exemption_reason="AVL 45 §, tekijänoikeuden luovutus"),
    ])
    xml = build_finvoice(invoice)

    assert "<RowVatCode>E</RowVatCode>" in xml and "<RowVatCode>S</RowVatCode>" in xml
    assert "<VatCode>E</VatCode>" in xml
    assert "<VatFreeText>AVL 45 §, tekijänoikeuden luovutus</VatFreeText>" in xml
    assert _schema_errors(xml) == []
    assert invoice.vat_exemption_reasons() == ["AVL 45 §, tekijänoikeuden luovutus"]


def test_row_discount_by_percent_and_by_price():
    pct = SalesInvoiceRow(description="Juttu", quantity=Decimal(2), unit_price=Decimal(500),
                          discount_percent=Decimal(10), note="Lehti 12/2026")
    price = SalesInvoiceRow(description="Kuva", quantity=Decimal(3), unit_price=Decimal(100),
                            discounted_price=Decimal("80.50"))
    assert (pct.gross, pct.discount, pct.net) == (Decimal("1000.00"), Decimal("100.00"), Decimal("900.00"))
    assert (price.discount, price.net) == (Decimal("58.50"), Decimal("241.50"))

    xml = build_finvoice(make_invoice(rows=[pct, price]))

    assert "<RowFreeText>Lehti 12/2026</RowFreeText>" in xml
    assert "<RowDiscountPercent>10</RowDiscountPercent>" in xml
    assert '<UnitPriceNetAmount AmountCurrencyIdentifier="EUR">80,50</UnitPriceNetAmount>' in xml
    assert '<RowVatExcludedAmount AmountCurrencyIdentifier="EUR">241,50<' in xml
    assert _schema_errors(xml) == []


def test_discount_over_100_percent_is_refused():
    with pytest.raises(ValueError):
        SalesInvoiceRow(description="x", unit_price=Decimal(1), discount_percent=Decimal(101))


def test_discounted_unit_price_above_full_price_is_refused():
    fields = {"description": "Test row", "quantity": Decimal(2), "unit_price": Decimal("100.00")}
    with pytest.raises(ValueError, match="Alennettu hinta ei voi ylittää yksikköhintaa"):
        SalesInvoiceRow(**fields, discounted_price=Decimal("100.01"))


@pytest.mark.parametrize("price", ["0.00", "80.50", "100.00"])
def test_discounted_unit_price_at_or_below_full_price_is_allowed(price):
    row = SalesInvoiceRow(description="Test row", quantity=Decimal(2),
                          unit_price=Decimal("100.00"), discounted_price=Decimal(price))
    assert row.net == 2 * Decimal(price)
    assert row.discount == 2 * (Decimal("100.00") - Decimal(price))


def test_en16931_fields_like_kitsas():
    xml = build_finvoice(make_invoice(
        seller_ovt="003712345671", seller_operator="003721291126", buyer_operator="003721291126",
        seller_street="c/o Henkilö\nKatu 1", seller_postcode="00800", seller_city="Helsinki",
        buyer_street="PL 303", buyer_postcode="00101", buyer_city="Helsinki",
        rows=[SalesInvoiceRow(description="Työ", quantity=Decimal("1.5"), unit="h", unit_price=Decimal(100))],
    ))
    assert "<SpecificationIdentifier>EN16931</SpecificationIdentifier>" in xml
    assert ("<SellerStreetName>c/o Henkilö</SellerStreetName><SellerStreetName>Katu 1</SellerStreetName>"
            in xml)
    assert "<BuyerStreetName>PL 303</BuyerStreetName>" in xml
    assert '<InvoicedQuantity QuantityUnitCode="h" QuantityUnitCodeUN="HUR">1,5</InvoicedQuantity>' in xml
    assert '<UnitPriceNetAmount AmountCurrencyIdentifier="EUR">100,00</UnitPriceNetAmount>' in xml
    assert "<RowPositionIdentifier>1</RowPositionIdentifier>" in xml
    assert '<RowsTotalVatExcludedAmount AmountCurrencyIdentifier="EUR">150,00<' in xml
    assert _schema_errors(xml) == []


def test_incomplete_address_is_left_out_rather_than_invalid():
    xml = build_finvoice(make_invoice(seller_street="Katu 1", buyer_city="Helsinki"))
    assert "SellerPostalAddressDetails" not in xml and "BuyerPostalAddressDetails" not in xml
    assert _schema_errors(xml) == []


def test_buyer_reference_goes_to_invoice_details():
    xml = build_finvoice(make_invoice(buyer_reference="Matti Meikäläinen / kustannuspaikka 12"))
    assert "<BuyerReferenceIdentifier>Matti Meikäläinen / kustannuspaikka 12</BuyerReferenceIdentifier>" in xml
    assert "BuyerReferenceIdentifier" not in build_finvoice(make_invoice())


def test_zero_rate_without_reason_is_refused_before_sending():
    row = SalesInvoiceRow(description="Artikkeli", quantity=Decimal(1),
                          unit_price=Decimal(500), vat_rate=Decimal(0))
    with pytest.raises(ValueError, match="0 %"):
        build_finvoice(make_invoice(rows=[row]))
