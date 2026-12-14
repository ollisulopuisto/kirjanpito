import os
import sys
from datetime import date
from decimal import Decimal

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models import IncomingInvoice
from pdf_parser import decode_virtual_barcode, parse_pdf_invoice


def test_decode_virtual_barcode():
    barcode = "483800007101841880000035100000000000765090385083260814"
    decoded = decode_virtual_barcode(barcode)
    assert decoded["iban"] == "FI8380000710184188"
    assert decoded["total_amount"] == Decimal("3.51")
    assert decoded["reference_number"] == "765090385083"
    assert decoded["due_date"] == date(2026, 8, 14)


def _sample_invoice_pdf():
    """Etsii esimerkkilaskun. Tiedosto ei ole repossa (sisältää oikeaa dataa),
    joten sijainnin voi antaa ympäristömuuttujalla KIRJANPITO_TEST_PDF."""
    override = os.environ.get("KIRJANPITO_TEST_PDF")
    if override:
        return os.path.expanduser(override)
    repo_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(repo_dir, "tests", "fixtures", "14032575.pdf")


def test_parse_maventa_pdf_invoice():
    pdf_path = _sample_invoice_pdf()
    if not os.path.exists(pdf_path):
        pytest.skip(
            f"Esimerkkilaskua ei löydy: {pdf_path} "
            "(aseta KIRJANPITO_TEST_PDF osoittamaan PDF-tiedostoon)"
        )

    invoice: IncomingInvoice = parse_pdf_invoice(pdf_path)

    assert invoice.supplier_name == "Maventa Oy"
    assert invoice.supplier_y_tunnus == "3478209-8"
    assert invoice.invoice_number == "14032575"
    assert invoice.invoice_date == date(2026, 7, 31)
    assert invoice.due_date == date(2026, 8, 14)
    assert invoice.iban == "FI8380000710184188"
    assert invoice.reference_number == "765090385083"
    assert invoice.total_amount == Decimal("3.51")
    assert invoice.net_amount == Decimal("2.80")
    assert invoice.vat_amount == Decimal("0.71")
    assert invoice.vat_rate == Decimal("25.5")
    assert invoice.virtual_barcode == "483800007101841880000035100000000000765090385083260814"


def test_virtual_barcode_version_5_uses_the_rf_layout():
    """Versio 5 hyväksyttiin, mutta purettiin version 4 asettelulla.

    Viitekenttä alkaa v5:ssä merkistä 27 eikä 28, ja sen edellä on RF-viitteen
    kaksi tarkistenumeroa. Vanha koodi luki viitteen yhden numeron myöhässä ja
    pudotti RF-etuliitteen, joten jokainen RF-viitteellinen lasku sai väärän
    viitenumeron - ja väärä viite ohjaa maksun väärään kohteeseen.
    """
    from fi_validate import is_valid_reference

    rf = "RF18539007547034"
    code = (
        "5"
        + "7947405920033886"   # IBAN ilman FI-alkua
        + "000100" + "50"      # 100,50 EUR
        + rf[2:4]              # RF-tarkistenumerot
        + rf[4:].zfill(21)     # viitteen runko
        + "260901"             # eräpäivä 1.9.2026
    )
    assert len(code) == 54

    decoded = decode_virtual_barcode(code)
    assert decoded["reference_number"] == rf
    assert is_valid_reference(decoded["reference_number"])
    assert decoded["iban"] == "FI7947405920033886"
    assert decoded["total_amount"] == Decimal("100.50")
    assert decoded["due_date"] == date(2026, 9, 1)


def test_virtual_barcode_version_4_still_reads_a_domestic_reference():
    from fi_validate import is_valid_reference

    ref = "1234561"
    code = (
        "4"
        + "7947405920033886"
        + "000100" + "50"
        + "000"
        + ref.zfill(20)
        + "260901"
    )
    assert len(code) == 54

    decoded = decode_virtual_barcode(code)
    assert decoded["reference_number"] == ref
    assert is_valid_reference(decoded["reference_number"])
