"""Uudelleennumerointi ei saa hävittää alkusaldotositteen tunnistetta.

vat_report.py ja financial_statement.py tunnistavat alkusaldot AS-etuliitteestä
ja jättävät ne pois ALV-ilmoituksesta. --finalize numeroi kaikki tositteet
uudelleen muotoon N/vv, jolloin AS1/26 muuttui muotoon 1/26 ja edellisen
tilikauden ALV-saldot ilmoitettiin uudelleen. Oikealla aineistolla se olisi
nostanut vuoden 2026 kohtaa 308 5 303,95 eurolla eli koko vuoden 2025
ALV-positiolla - ja lukitseminen pakottaa finalize=True, joten virhe olisi
syntynyt juuri tilikautta suljettaessa.

Takuu syntyy kahdesta testistä yhdessä: tämä varmistaa että AS-etuliite
säilyy uudelleennumeroinnissa, ja tests/test_vat_report.py varmistaa että
AS-alkuinen tosite jätetään pois ALV-ilmoituksesta.
"""

import csv
import os
import shutil
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rebuild_accounting import main as rebuild_main

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def build_two_year_root(tmp_path):
    """Kaksi tilikautta, jotta 2026 saa alkusaldot vuodelta 2025."""
    root = tmp_path / "root"
    os.makedirs(root, exist_ok=True)

    shutil.copy(
        os.path.join(PROJECT_ROOT, "tilikartta.csv"), os.path.join(root, "tilikartta.csv")
    )
    config = os.path.join(PROJECT_ROOT, "rebuild_config.json")
    if os.path.exists(config):
        shutil.copy(config, os.path.join(root, "rebuild_config.json"))

    for year, rows in (
        (
            "2025",
            [
                "01.03.2025;T100/25;2871 Ostovelat;Dummy;0,00;100,00",
                "01.03.2025;T100/25;8510 Matkapuhelinkulut;Dummy;100,00;0,00",
            ],
        ),
        (
            "2026",
            [
                "01.03.2026;T200/26;2871 Ostovelat;Dummy;0,00;50,00",
                "01.03.2026;T200/26;8510 Matkapuhelinkulut;Dummy;50,00;0,00",
            ],
        ),
    ):
        year_dir = root / year
        os.makedirs(year_dir, exist_ok=True)
        with open(year_dir / "päiväkirja.csv", "w", encoding="utf-8") as f:
            f.write("Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n")
            f.writelines(r + "\n" for r in rows)

    return root


def vouchers_in(ledger_path):
    with open(ledger_path, "r", encoding="utf-8") as f:
        return [r["Tosite"].strip() for r in csv.DictReader(f, delimiter=";")]


def test_finalize_keeps_the_opening_balance_voucher_identifiable(tmp_path):
    root = build_two_year_root(tmp_path)

    with patch("rebuild_accounting.root_dir", str(root)):
        rebuild_main(year="2026", finalize=True)

    ledger = root / "2026" / "pääkirja_cleaned.csv"
    names = vouchers_in(str(ledger))

    opening = [n for n in names if n.startswith("AS")]
    assert opening, (
        "alkusaldotosite menetti AS-etuliitteensä uudelleennumeroinnissa; "
        f"tositteet olivat {sorted(set(names))}"
    )

    # Muut tositteet numeroidaan yhä juoksevasti.
    ordinary = [n for n in names if not n.startswith("AS")]
    assert ordinary, "tavallisia tositteita ei löytynyt lainkaan"
    assert all(n.endswith("/26") for n in ordinary)
