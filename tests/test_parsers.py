import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from datetime import date
from decimal import Decimal
from io import StringIO

import pytest

from parsers import parse_balance_sheet, parse_ledger, parse_wise


def test_parse_ledger():
    content = """Tilin numero;Tilin nimi;Pvm;Tosite;Asiakas/Toimittaja;Selite;"Debet €";"Kredit €";"Saldo €"
1081;Atk-ohjelmat;06.05.2025;OL59/25;JamOrigin;"MIDI Guitar";"132,97";;"132,97"
1701;Myyntisaamiset;20.03.2025;T1/25;"Helsingin Yliopisto";"Tiliote 17.02.2025 - 21.03.2025 Pankkitili 1";;"8032,00";"4967,80"
"""
    stream = StringIO(content)
    entries = parse_ledger(stream)

    assert len(entries) == 2
    assert entries[0].account_number == 1081
    assert entries[0].debit == Decimal("132.97")
    assert entries[1].account_number == 1701
    assert entries[1].credit == Decimal("8032.00")
    assert entries[1].date == date(2025, 3, 20)


def test_parse_ledger_unescapes_safety_apostrophes():
    content = """Tilin numero;Tilin nimi;Pvm;Tosite;Asiakas/Toimittaja;Selite;"Debet €";"Kredit €";"Saldo €"
1910;"Pankkitili 1";01.01.2025;"'=T100/25";"'+Supplier";"'=Desc";100,00;;100,00
"'1701";"'+Myyntisaamiset";02.01.2025;T101/25;"'@Client";"'@Invoice";;100,00;0,00
"""
    stream = StringIO(content)
    entries = parse_ledger(stream)

    assert len(entries) == 2
    assert entries[0].account_number == 1910
    assert entries[0].voucher_id == "=T100/25"
    assert entries[0].partner == "+Supplier"
    assert entries[0].description == "=Desc"

    assert entries[1].account_number == 1701
    assert entries[1].account_name == "+Myyntisaamiset"
    assert entries[1].partner == "@Client"
    assert entries[1].description == "@Invoice"


def test_parse_ledger_skips_blank_account_and_handles_inferred_floats():
    content = """Tilin numero;Tilin nimi;Pvm;Tosite;Asiakas/Toimittaja;Selite;"Debet €";"Kredit €";"Saldo €"
1910;Pankkitili 1;01.01.2025;T1/25;;Normaali vienti;100,00;;100,00
;;02.01.2025;T2/25;;Päivätty ilman tiliä;50,00;;50,00
;;;Subtotal;;Päivätön välisumma;150,00;;150,00
"""
    stream = StringIO(content)
    entries = parse_ledger(stream)

    assert len(entries) == 1
    assert entries[0].account_number == 1910
    assert entries[0].description == "Normaali vienti"


def test_parse_ledger_rejects_fractional_and_malformed_accounts():
    import pytest

    # Fractional account with comma (1910,5)
    csv_comma = """Tilin numero;Tilin nimi;Pvm;Tosite;Asiakas/Toimittaja;Selite;"Debet €";"Kredit €";"Saldo €"
1910,5;Pankkitili;01.01.2025;T1/25;;Kulu;100,00;;100,00
"""
    with pytest.raises(ValueError, match="Virheellinen tilinumero.*T1/25"):
        parse_ledger(StringIO(csv_comma))

    # Fractional account with dot (1910.5)
    csv_dot = """Tilin numero;Tilin nimi;Pvm;Tosite;Asiakas/Toimittaja;Selite;"Debet €";"Kredit €";"Saldo €"
1910.5;Pankkitili;01.01.2025;T2/25;;Kulu;100,00;;100,00
"""
    with pytest.raises(ValueError, match="Virheellinen tilinumero.*T2/25"):
        parse_ledger(StringIO(csv_dot))

    # Malformed account with letter (191O)
    csv_alpha = """Tilin numero;Tilin nimi;Pvm;Tosite;Asiakas/Toimittaja;Selite;"Debet €";"Kredit €";"Saldo €"
191O;Pankkitili;01.01.2025;T3/25;;Kulu;100,00;;100,00
"""
    with pytest.raises(ValueError, match="Virheellinen tilinumero.*T3/25"):
        parse_ledger(StringIO(csv_alpha))


@pytest.mark.parametrize("token", ["N/A", "NA", "n/a", "null", "NULL", "nan"])
def test_parse_ledger_rejects_account_text_pandas_would_read_as_missing(token):
    # pandas turns these into NaN; a nonblank account cell must still raise,
    # followed by a valid 1910 row so a silent skip would show up as one entry.
    csv = f"""Tilin numero;Tilin nimi;Pvm;Tosite;Asiakas/Toimittaja;Selite;"Debet €";"Kredit €";"Saldo €"
{token};Pankkitili;01.01.2025;T9/25;;Kulu;100,00;;100,00
1910;Pankkitili;02.01.2025;T10/25;;Kulu;5,00;;5,00
"""
    with pytest.raises(ValueError, match="Virheellinen tilinumero.*T9/25"):
        parse_ledger(StringIO(csv))


def test_parse_ledger_still_skips_blank_account_rows():
    csv = """Tilin numero;Tilin nimi;Pvm;Tosite;Asiakas/Toimittaja;Selite;"Debet €";"Kredit €";"Saldo €"
;Yhteensä;01.01.2025;;;;100,00;;
1910;Pankkitili;02.01.2025;T10/25;;Kulu;5,00;;5,00
"""
    assert [e.account_number for e in parse_ledger(StringIO(csv))] == [1910]


def test_parse_wise():
    content = """"TransferWise ID",Date,"Date Time",Amount,Currency,Description,"Payment Reference","Running Balance","Exchange From","Exchange To","Exchange Rate","Payer Name","Payee Name","Payee Account Number",Merchant,"Card Last Four Digits","Card Holder Full Name",Attachment,Note,"Total fees","Exchange To Amount","Transaction Type","Transaction Details Type"
CARD-3293693509,31-12-2025,"31-12-2025 20:09:08.357",-39.19,EUR,"Card transaction of 39.19 EUR issued by Moi HELSINKI",,216.78,,,,,,,"Moi HELSINKI",9010,"MATTI ESIMERKKI",,,0.00,,DEBIT,CARD
"""
    stream = StringIO(content)
    transactions = parse_wise(stream)

    assert len(transactions) == 1
    assert transactions[0].id == "CARD-3293693509"
    assert transactions[0].amount == Decimal("-39.19")
    assert transactions[0].date == date(2025, 12, 31)


def test_parse_wise_unescapes_safety_apostrophes():
    content = """"TransferWise ID",Date,"Date Time",Amount,Currency,Description,"Payment Reference","Running Balance","Exchange From","Exchange To","Exchange Rate","Payer Name","Payee Name","Payee Account Number",Merchant,"Card Last Four Digits","Card Holder Full Name",Attachment,Note,"Total fees","Exchange To Amount","Transaction Type","Transaction Details Type","Kirjanpito Escaped"
'-ABC,31-12-2025,"31-12-2025 20:09:08.357",100.00,EUR,"'=Invoice","'+REF123",216.78,,,,"'O'Payer","'-Payee",,"'=Shop",9010,"MATTI ESIMERKKI",,,0.00,,CREDIT,DEPOSIT,v1
"""
    stream = StringIO(content)
    transactions = parse_wise(stream)

    assert len(transactions) == 1
    tx = transactions[0]
    assert tx.id == "-ABC"
    assert tx.description == "=Invoice"
    assert tx.reference == "+REF123"
    assert tx.payee_name == "-Payee"
    assert tx.merchant == "=Shop"


def test_parse_wise_keeps_literal_apostrophes_without_marker():
    # Pankin oma tiliote: ei merkkisaraketta, joten heittomerkit ovat aitoja.
    content = """"TransferWise ID",Date,"Date Time",Amount,Currency,Description,"Payment Reference","Running Balance","Exchange From","Exchange To","Exchange Rate","Payer Name","Payee Name","Payee Account Number",Merchant,"Card Last Four Digits","Card Holder Full Name",Attachment,Note,"Total fees","Exchange To Amount","Transaction Type","Transaction Details Type"
'-ABC,31-12-2025,"31-12-2025 20:09:08.357",100.00,EUR,"'=Invoice","'+REF123",216.78,,,,"'O'Payer","'-Payee",,"'=Shop",9010,"MATTI ESIMERKKI",,,0.00,,CREDIT,DEPOSIT
"""
    tx = parse_wise(StringIO(content))[0]
    assert tx.id == "'-ABC"
    assert tx.description == "'=Invoice"
    assert tx.payee_name == "'-Payee"


def test_parse_balance_sheet():
    # Make sure we don't have leading whitespace in the multi-line string that pd.read_csv might misunderstand
    content = (
        '31.12.2025;;\n"1910 Pankkitili 1";"-1714,67"\n"1912 Bonustili";"1000,00"\n'
    )
    stream = StringIO(content)
    entries = parse_balance_sheet(stream)

    assert len(entries) == 2
    # 1910 Pankkitili 1
    e1 = next(e for e in entries if e.account_number == 1910)
    assert e1.balance == Decimal("-1714.67")
    assert e1.account_name == "Pankkitili 1"

    e2 = next(e for e in entries if e.account_number == 1912)
    assert e2.balance == Decimal("1000.00")


def test_parse_balance_sheet_edge_cases():
    content = """31.12.2025;;;
;;;
"1910 Pankkitili 1";"-1714,67"
"Vastaavaa yhteensä";"5000,00"
"1234 Date balance";"01.01.2025"
"1235 Non-numeric";"ei-saldoa"
"1081 Atk-ohjelmat";" 123,45 "
"""
    stream = StringIO(content)
    entries = parse_balance_sheet(stream)

    assert len(entries) == 3

    assert entries[0].account_number == 1910
    assert entries[0].account_name == "Pankkitili 1"
    assert entries[0].balance == Decimal("-1714.67")

    assert entries[1].account_number is None
    assert entries[1].account_name == "Vastaavaa yhteensä"
    assert entries[1].balance == Decimal("5000.00")

    assert entries[2].account_number == 1081
    assert entries[2].account_name == "Atk-ohjelmat"
    assert entries[2].balance == Decimal("123.45")


def test_parse_balance_sheet_unescapes_safety_apostrophes():
    content = """
"'1910 Pankkitili 1";"-1714,67"
"1081 '=Atk-ohjelmat";"123,45"
"'+Vastaavaa yhteensa";"5000,00"
"'O'Connor assets";"200,00"
"""
    stream = StringIO(content)
    entries = parse_balance_sheet(stream)

    assert len(entries) == 4
    assert entries[0].account_number == 1910
    assert entries[0].account_name == "Pankkitili 1"

    assert entries[1].account_number == 1081
    assert entries[1].account_name == "=Atk-ohjelmat"

    assert entries[2].account_number is None
    assert entries[2].account_name == "+Vastaavaa yhteensa"

    assert entries[3].account_number is None
    assert entries[3].account_name == "'O'Connor assets"


def test_parse_supporting_cast_orders(tmp_path):
    from parsers import parse_supporting_cast_orders

    sc_csv = tmp_path / "sc_orders.csv"
    sc_csv.write_text(
        'Email,"External Id","Created At","Purchased At",Status,Type,"Charge Amount","Charge ID","Customer ID","Invoice ID","Subscription ID","Plan Amount","Plan Discount","Product Amount","Product Discount","Order Discount","Total Discount",Total,"IP Address","IP Country","IP Subdivision","IP City","IP Postal Code",Currency,"Application Fee","Processor Fee","Source Key","Refund Amount",Processor,"Landing URL","HTTP Referrer","Promo Code","UTM Source","UTM Medium","UTM Campaign","UTM Term","UTM Content","1st Plan ID","1st Plan Price","1st Plan Interval","1st Plan Name","2nd Plan ID","2nd Plan Price","2nd Plan Interval","2nd Plan Name"\n'
        "test@example.com,,2026-01-15T10:00:00Z,2026-01-15T10:00:00Z,success,rebill,9.99,ch_1,cus_1,in_1,sub_1,9.99,0,0,0,0,0,9.99,,,,,,eur,1.20,0.40,,,stripe,,,,,,,,,,,,,,,,\n"
        "test2@example.com,,2026-01-20T10:00:00Z,2026-01-20T10:00:00Z,failed,rebill,9.99,ch_2,cus_2,in_2,sub_2,9.99,0,0,0,0,0,9.99,,,,,,eur,1.20,0.40,,,stripe,,,,,,,,,,,,,,,,\n",
        encoding="utf-8",
    )

    monthly_data = parse_supporting_cast_orders(str(sc_csv))
    assert "2026-01" in monthly_data
    assert monthly_data["2026-01"]["gross"] == Decimal("9.99")
    assert monthly_data["2026-01"]["app_fee"] == Decimal("1.20")
    assert monthly_data["2026-01"]["proc_fee"] == Decimal("0.40")
    assert monthly_data["2026-01"]["count"] == 1


@pytest.mark.parametrize("column", ["debit", "credit"])
def test_parse_ledger_still_reads_na_amounts_as_zero(column):
    debit, credit = ("N/A", "") if column == "debit" else ("", "N/A")
    csv = f"""Tilin numero;Tilin nimi;Pvm;Tosite;Asiakas/Toimittaja;Selite;"Debet €";"Kredit €";"Saldo €"
1910;Pankkitili;01.01.2025;T1/25;;Kulu;{debit};{credit};NA
"""
    entry = parse_ledger(StringIO(csv))[0]
    assert entry.debit == 0 and entry.credit == 0


def test_parse_ledger_keeps_text_cells_that_look_like_na_tokens():
    csv_text = """Tilin numero;Tilin nimi;Pvm;Tosite;Asiakas/Toimittaja;Selite;"Debet €";"Kredit €";"Saldo €"
8380;NA;01.01.2025;NULL;N/A;None;N/A;;5,00
"""
    (entry,) = parse_ledger(StringIO(csv_text))
    assert entry.account_name == "NA"
    assert entry.voucher_id == "NULL"
    assert entry.partner == "N/A"
    assert entry.description == "None"
    assert entry.debit == 0  # a monetary N/A still reads as zero
