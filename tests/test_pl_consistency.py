"""Tuloslaskelman tulos täsmää kaikkiin 3000+ tileihin, myös tilinpäätössiirtoihin.

Tilit 9700-9899 (poistoeron ja varausten muutokset, konserniavustukset)
puuttuivat reports.calculate_pl_from_journal_rows:n ryhmistä, joten sen
tulos erosi taseen tilikauden tuloksesta. rebuild_accounting.py:ssä oli
lisäksi oma kopio laskennasta, joka luki kaikki tilit 9000-9899
rahoitustuotoiksi ja pudotti tuloverot.
"""

import csv
import json
import os
import shutil
import sys
from decimal import Decimal
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rebuild_accounting import main as rebuild_main
from reports import calculate_pl_from_journal_rows

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

ENTRIES = [
    ("3000 Myynti", "0,00", "10000,00"),
    ("4000 Ostot", "1000,00", "0,00"),
    ("8510 Matkapuhelinkulut", "500,00", "0,00"),
    ("9220 Korkotuotot pankkisaamisista", "0,00", "100,00"),
    ("9460 Korkokulut rahoituslaitoslainoista", "400,00", "0,00"),
    ("9750 Aineettomien hyödykkeiden poistoeron muutos", "300,00", "0,00"),
    ("9880 Saadut konserniavustukset", "0,00", "200,00"),
    ("9900 Ennakkoverot", "1000,00", "0,00"),
]
# 10000 - 1000 - 500 + 100 - 400 - 300 + 200 - 1000
EXPECTED = Decimal("7100.00")


def journal_rows():
    return [
        {"Tili": tili, "Debet €": deb, "Kredit €": kred, "Pvm": "01.06.2026", "Tosite": "T1/26"}
        for tili, deb, kred in ENTRIES
    ]


def test_tilinpaatossiirrot_have_their_own_group_and_reduce_result():
    result = calculate_pl_from_journal_rows(journal_rows())
    # 9750 debet 300 (kulu) ja 9880 kredit 200 (tuotto): netto kulu 100
    assert result["groups"]["TILINPÄÄTÖSSIIRROT"] == Decimal("100.00")
    assert "9750" in result["accounts"] and "9880" in result["accounts"]
    assert result["tulos"] == EXPECTED


def test_result_equals_signed_net_of_all_accounts_from_3000():
    rows = journal_rows()
    net = Decimal(0)
    for r in rows:
        net += Decimal(r["Kredit €"].replace(",", ".")) - Decimal(r["Debet €"].replace(",", "."))
    assert calculate_pl_from_journal_rows(rows)["tulos"] == net == EXPECTED


def test_rebuild_pl_report_matches_independent_net_and_balance_sheet(tmp_path):
    root = tmp_path / "root"
    os.makedirs(root / "2027")
    shutil.copy(os.path.join(PROJECT_ROOT, "tilikartta.csv"), root / "tilikartta.csv")
    with open(root / "rebuild_config.json", "w", encoding="utf-8") as f:
        json.dump({}, f)

    lines = ["Pvm;Tosite;Tili;Selite;Debet €;Kredit €"]
    for tili, deb, kred in ENTRIES:
        lines.append(f"01.06.2027;T1/27;{tili};x;{deb};{kred}")
    # Tase-puoli, jotta tosite on tasapainossa
    lines.append("01.06.2027;T1/27;2871 Ostovelat;x;0,00;7100,00")
    lines.append("01.06.2027;T1/27;2941 Velat osakkaille;x;0,00;4400,00")
    lines.append("01.06.2027;T1/27;1701 Myyntisaamiset;x;11500,00;0,00")
    with open(root / "2027" / "päiväkirja.csv", "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    with patch("rebuild_accounting.root_dir", str(root)):
        rebuild_main(year="2027", finalize=False)

    with open(root / "2027" / "raportit" / "tuloslaskelma_cleaned.csv", encoding="utf-8") as f:
        pl_rows = {r[0]: r for r in csv.reader(f, delimiter=";") if r}
    with open(root / "2027" / "raportit" / "tase_cleaned.csv", encoding="utf-8") as f:
        bs_rows = [r for r in csv.reader(f, delimiter=";") if r]

    def amount(text):
        return Decimal(text.replace("\xa0", "").replace(" ", "").replace(",", "."))

    pl_result = amount(pl_rows["TILIKAUDEN VOITTO (-TAPPIO)"][1])
    bs_result = next(amount(r[1]) for r in bs_rows if r[0].strip().startswith("2371"))
    # Riippumaton odotusarvo: kaikkien 3000+ tilien etumerkillinen netto
    assert pl_result == EXPECTED
    assert pl_result == bs_result
