"""Saapuvan Finvoicen jäsennys ja sen rajat.

Sanoman sisällön valitsee lähettäjä, joten jäsentimen pitää kestää muutakin
kuin kunnollisia laskuja. ElementTree ei nouda ulkoisia entiteettejä, mutta
laajentaa sisäiset: muutama sisäkkäinen määrittely riittää täyttämään
muistin, jos sitä ei estetä.
"""

import os
import sys
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from finvoice_parser import MAX_XML_BYTES, parse_finvoice

MINIMAL = """<?xml version="1.0" encoding="UTF-8"?>
<Finvoice Version="3.0">
  <SellerPartyDetails><SellerOrganisationName>Myyja Oy</SellerOrganisationName></SellerPartyDetails>
  <InvoiceDetails>
    <InvoiceNumber>123</InvoiceNumber>
    <InvoiceTotalVatIncludedAmount AmountCurrencyIdentifier="EUR">10.00</InvoiceTotalVatIncludedAmount>
  </InvoiceDetails>
</Finvoice>"""

BOMB = """<?xml version="1.0"?>
<!DOCTYPE lolz [
 <!ENTITY lol "lol">
 <!ENTITY lol1 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">
 <!ENTITY lol2 "&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;">
]>
<Finvoice><InvoiceDetails><InvoiceNumber>&lol2;</InvoiceNumber></InvoiceDetails></Finvoice>"""

EXTERNAL = """<?xml version="1.0"?>
<!DOCTYPE d [ <!ENTITY x SYSTEM "file:///etc/passwd"> ]>
<Finvoice><InvoiceDetails><InvoiceNumber>&x;</InvoiceNumber></InvoiceDetails></Finvoice>"""


def test_a_normal_invoice_still_parses():
    invoice = parse_finvoice(MINIMAL)
    assert invoice.invoice_number == "123"
    assert invoice.total_amount == Decimal("10.00")


def test_entity_expansion_is_refused():
    """Entiteettipommi kaataa yhden laskun, ei konetta."""
    with pytest.raises(ValueError) as e:
        parse_finvoice(BOMB)
    assert "DOCTYPE" in str(e.value)


def test_external_entities_are_refused():
    with pytest.raises(ValueError):
        parse_finvoice(EXTERNAL)


def test_an_oversized_message_is_refused():
    payload = b"<Finvoice>" + b"x" * (MAX_XML_BYTES + 1) + b"</Finvoice>"
    with pytest.raises(ValueError) as e:
        parse_finvoice(payload)
    assert "raja" in str(e.value)


def test_broken_xml_still_reports_a_parse_error():
    with pytest.raises(ValueError):
        parse_finvoice("<Finvoice>")
