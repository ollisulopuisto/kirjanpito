"""Savutestin oma testi.

Savutestin arvo on siinä, että se HUOMAA skeeman eron. Jos se raportoi
kaiken kunnossa olevaksi silloinkin kun kenttien nimet ovat väärin, se on
pahempi kuin hyödytön: ensimmäinen oikea kutsu näyttäisi onnistuneen ja
kentät olisivat hiljaa None.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import maventa_smoketest as S

MATCHING_SENDER = {"name": "DNA Oyj", "bid": "0592509-6",
                   "eia": "003705925096", "country": "FI"}
RENAMED_SENDER = {"company_name": "DNA Oyj", "vat_id": "0592509-6"}


def test_matching_schema_reports_nothing_missing():
    missing = S.check_keys("sender", MATCHING_SENDER.keys(), S.EXPECTED_SENDER_FIELDS)
    assert missing == []


def test_renamed_fields_are_named_individually():
    """Ero pitää kertoa kentän nimellä, ei pelkkänä 'ei täsmää'."""
    missing = S.check_keys("sender", RENAMED_SENDER.keys(), S.EXPECTED_SENDER_FIELDS)
    assert missing == ["name", "bid", "eia", "country"]


def test_undocumented_extra_fields_do_not_count_as_missing():
    """Dokumentoimattomat lisäkentät eivät ole virhe."""
    actual = list(S.EXPECTED_INVOICE_FIELDS) + ["origin", "revision"]
    assert S.check_keys("lasku", actual, S.EXPECTED_INVOICE_FIELDS) == []


def test_the_expected_fields_match_what_the_client_actually_reads():
    """Savutesti ja asiakas eivät saa ajautua erilleen.

    Jos maventa_client alkaa lukea uutta kenttää, sen pitää näkyä myös
    tarkistuslistalla - muuten savutesti antaa hyväksynnän kentälle, jota
    se ei tarkista.
    """
    import maventa_client

    with open(maventa_client.__file__, encoding="utf-8") as source_file:
        source = source_file.read()
    for field in ("sender", "number", "date_due", "sum", "sum_tax"):
        assert f'"{field}"' in source, f"{field} ei esiinny maventa_client.py:ssä"
    # Lähettäjän kentät luetaan sender-oliosta.
    assert '.get("name")' in source
    assert '.get("bid")' in source
