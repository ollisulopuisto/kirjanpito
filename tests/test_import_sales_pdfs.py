import datetime as dt
from decimal import Decimal

import import_sales_pdfs as isp

# Kitsasin laskut Wisen belgialaiselle tilille: IBANin numero-osa 14 merkkiä, koodi 52.
V4 = "4639052926685080003000000000000000000001002492260312"
V5 = "5639052926685080037524502000000000000001003695261113"

TEXT = """Esimerkki Oy                                                          Lasku
                                                                       Laskun päivämäärä                30.10.2026
Finnish Data Center Association                                        Laskun numero                    36
Eteläranta 10, 7. krs                                                  Toimituspäivämäärä               30.10.2026
                                                                       Asiakkaan y-tunnus               3076085-2
                                                                                                                        Yhteensä      3 752,45 €
                Veroton           Vero              Verollinen
ALV 25,5 %           2 990,00 €          762,45 €         3 752,45 €
Virtuaaliviivakoodi 5639052926685080037524502000000000000001003695261113
"""


def test_decode_v4_national_reference():
    d = isp.decode_barcode(V4)
    assert d["total"] == Decimal("300.00")
    assert d["reference_number"] == "1002492"
    assert d["due_date"] == dt.date(2026, 3, 12)


def test_decode_v5_rf_reference():
    d = isp.decode_barcode(V5)
    assert d["total"] == Decimal("3752.45")
    assert d["reference_number"] == "RF021003695"
    assert d["due_date"] == dt.date(2026, 11, 13)


def test_decode_standard_54_digit_finnish_code():
    code = "4" + "1234567890123456" + "000123" + "45" + "000" + "1232".rjust(20, "0") + "261231"
    d = isp.decode_barcode(code)
    assert (d["total"], d["reference_number"], d["iban_digits"]) == (Decimal("123.45"), "1232", "1234567890123456")


def test_parse_text_reads_buyer_vat_and_header():
    d = isp.parse_text(TEXT)
    assert d["buyer"] == "Finnish Data Center Association"
    assert d["invoice_number"] == "36"
    assert d["invoice_date"] == dt.date(2026, 10, 30)
    assert d["buyer_y_tunnus"] == "3076085-2"
    assert (d["vat_total"], d["net_total"]) == (Decimal("762.45"), Decimal("2990.00"))


def test_rf_reference_matches_payment_with_national_core():
    from dashboard import _ref_variants

    assert _ref_variants("RF781003394") == {"RF781003394", "1003394"}
    assert _ref_variants("20260011") == {"20260011"}
