"""Tuloslaskelman CSV- ja PDF-raportin erät 9000- kuten PMA:n kaavassa.

Aiemmin RAHOITUSTUOTOT JA -KULUT -otsikko haki olematonta ryhmää (aina 0,00),
tuloverot listattiin rahoituserien alle ja viimeinen rivi oli nimetty
"ennen veroja", vaikka verot oli jo vähennetty.
"""

import csv
import os
import sys
from decimal import Decimal
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import reports
from reports import calculate_pl_from_journal_rows, export_pdf_reports, export_reports

D = Decimal
ROWS = [
    {"Tili": "3000", "Debet": D("0"), "Kredit": D("10000")},
    {"Tili": "4000", "Debet": D("2000"), "Kredit": D("0")},
    {"Tili": "9160", "Debet": D("0"), "Kredit": D("50")},  # korkotuotto
    {"Tili": "9440", "Debet": D("30"), "Kredit": D("0")},  # korkokulu
    {"Tili": "9750", "Debet": D("300"), "Kredit": D("0")},  # poistoero
    {"Tili": "9900", "Debet": D("1000"), "Kredit": D("0")},  # tuloverot
]


def _csv_rows(tmp_path):
    pl = calculate_pl_from_journal_rows(ROWS)
    pl_path = tmp_path / "pl.csv"
    export_reports([], pl, {"assets": {}, "liabilities": {}}, pl_path, tmp_path / "bs.csv")
    with open(pl_path, encoding="utf-8") as f:
        rows = [r for r in csv.reader(f, delimiter=";") if r]
    return pl, rows


def _amount(text):
    return D(text.replace("\xa0", "").replace(" ", "").replace(",", "."))


def test_csv_sections_and_subtotals(tmp_path):
    pl, rows = _csv_rows(tmp_path)
    labels = [r[0].strip() for r in rows]
    values = {r[0].strip(): _amount(r[1]) for r in rows if len(r) > 1 and r[1]}

    assert values["RAHOITUSTUOTOT JA -KULUT"] == D("20.00")
    # Rahoituskulu näytetään negatiivisena, joten erän tilit summautuvat nettoon
    assert values["9440 Tuntematon tili"] == D("-30.00")
    assert values["VOITTO (-TAPPIO) ENNEN TILINPÄÄTÖSSIIRTOJA JA VEROJA"] == D("8020.00")
    assert values["TILINPÄÄTÖSSIIRROT"] == D("300.00")
    assert values["TULOVEROT"] == D("1000.00")
    assert values["TILIKAUDEN VOITTO (-TAPPIO)"] == pl["tulos"] == D("6720.00")

    # Järjestys: rahoitus -> välisumma -> siirrot -> verot -> tulos, ja
    # verotili 9900 on TULOVEROT-otsikon alla, ei rahoituserissä.
    order = [
        "RAHOITUSTUOTOT JA -KULUT",
        "VOITTO (-TAPPIO) ENNEN TILINPÄÄTÖSSIIRTOJA JA VEROJA",
        "TILINPÄÄTÖSSIIRROT",
        "TULOVEROT",
        "9900 Tuntematon tili",
        "TILIKAUDEN VOITTO (-TAPPIO)",
    ]
    assert [labels.index(x) for x in order] == sorted(labels.index(x) for x in order)


def test_pdf_uses_same_structure(tmp_path):
    pl = calculate_pl_from_journal_rows(ROWS)
    captured = []

    def fake_pdf(title, rows, *args, **kwargs):
        if title == "Tuloslaskelma":
            captured.extend(rows)

    with patch.object(reports, "_generate_pdf_file", side_effect=fake_pdf):
        export_pdf_reports(
            pl, {"assets": {}, "liabilities": {}},
            str(tmp_path / "pl.pdf"), str(tmp_path / "bs.pdf"), "2026",
        )
    values = {label: val for label, val, _type in captured}
    assert values["RAHOITUSTUOTOT JA -KULUT"] == D("20.00")
    assert values["9440 Tuntematon tili"] == D("-30.00")
    assert values["VOITTO (-TAPPIO) ENNEN TILINPÄÄTÖSSIIRTOJA JA VEROJA"] == D("8020.00")
    assert values["TULOVEROT"] == D("1000.00")
    assert values["TILIKAUDEN VOITTO (-TAPPIO)"] == D("6720.00")
