"""Päiväkirja-CSV:n valinnainen Kustannuspaikka-sarake.

Sarakkeen lukijat ja kirjoittajat käytiin läpi: kaikki lukijat lukevat sarakkeita
nimellä (csv.DictReader), paitsi invoice_booking.append_voucher, joka kirjoitti
kiinteällä sarakelistalla ja olisi sijoittanut arvot väärille sarakkeille.
"""

import csv
import json
import os
import shutil
import sys
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import invoice_booking as ib
from rebuild_accounting import main as rebuild_main

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def proposal():
    rows = [
        {"Pvm": "01.03.2026", "Tosite": "OL1/26", "Tili": "7660 Ohjelmistot",
         "Selite": "Lasku", "Debet €": Decimal("10.00"), "Kredit €": Decimal("0.00")},
        {"Pvm": "01.03.2026", "Tosite": "OL1/26", "Tili": "2871 Ostovelat",
         "Selite": "Lasku", "Debet €": Decimal("0.00"), "Kredit €": Decimal("10.00")},
    ]
    return SimpleNamespace(rows=rows, balances=True, needs_account=False, invoice=None, tosite="OL1/26")


def read(path):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f, delimiter=";"))


def test_append_voucher_follows_the_files_own_header(tmp_path):
    path = tmp_path / "päiväkirja.csv"
    path.write_text(
        "Pvm;Tosite;Tili;Selite;Debet €;Kredit €;Kustannuspaikka;Kirjanpito Escaped\n"
        "01.01.2026;T1/26;3000 Myynti;Vanha;;5,00;Alpha;\n",
        encoding="utf-8",
    )
    ib.append_voucher(str(path), proposal())
    rows = read(path)
    assert rows[0]["Kustannuspaikka"] == "Alpha"
    new = rows[1:]
    assert [r["Debet €"] for r in new] == ["10,00", ""]
    assert [r["Kredit €"] for r in new] == ["", "10,00"]
    # Marker ei saa päätyä Kustannuspaikka-sarakkeeseen
    assert [r["Kustannuspaikka"] for r in new] == ["", ""]
    assert [r["Kirjanpito Escaped"] for r in new] == ["v1", "v1"]


def test_append_voucher_handles_bom_header(tmp_path):
    path = tmp_path / "päiväkirja.csv"
    path.write_bytes(
        "﻿Pvm;Tosite;Tili;Selite;Debet €;Kredit €;Kirjanpito Escaped\n".encode()
    )
    ib.append_voucher(str(path), proposal())
    assert len(read(path)) == 2


def build_root(tmp_path, journal_lines, config=None):
    root = tmp_path / "root"
    os.makedirs(root / "2027")
    shutil.copy(os.path.join(PROJECT_ROOT, "tilikartta.csv"), root / "tilikartta.csv")
    with open(root / "rebuild_config.json", "w", encoding="utf-8") as f:
        json.dump(config or {}, f)
    with open(root / "2027" / "päiväkirja.csv", "w", encoding="utf-8") as f:
        f.write("\n".join(journal_lines) + "\n")
    return root


def test_cleaned_journal_has_the_column_and_source_value_wins_over_rules(tmp_path):
    root = build_root(
        tmp_path,
        [
            "Pvm;Tosite;Tili;Selite;Debet €;Kredit €;Kustannuspaikka",
            "01.03.2027;T1/27;2871 Ostovelat;Spotify;0,00;50,00;Alpha",
            "01.03.2027;T1/27;8510 Matkapuhelinkulut;Spotify;50,00;0,00;Alpha",
            "02.03.2027;T2/27;2871 Ostovelat;Spotify;0,00;20,00;",
            "02.03.2027;T2/27;8510 Matkapuhelinkulut;Spotify;20,00;0,00;",
        ],
        {"cost_centers": {"rules": [{"cost_center": "Beta", "keywords": ["spotify"]}]}},
    )
    with patch("rebuild_accounting.root_dir", str(root)):
        rebuild_main(year="2027", finalize=False)

    rows = read(root / "2027" / "päiväkirja_cleaned.csv")
    by_tosite = {}
    for r in rows:
        by_tosite.setdefault(r["Tosite"], set()).add(r["Kustannuspaikka"])
    assert by_tosite["T1/27"] == {"Alpha"}
    assert by_tosite["T2/27"] == {"Beta"}
    assert list(rows[0].keys())[-2:] == ["Kustannuspaikka", "Kirjanpito Escaped"]


def test_cost_center_text_is_escaped_and_survives_the_round_trip(tmp_path):
    root = build_root(
        tmp_path,
        [
            "Pvm;Tosite;Tili;Selite;Debet €;Kredit €;Kustannuspaikka",
            "01.03.2027;T1/27;2871 Ostovelat;x;0,00;5,00;=SUM(A1)",
            "01.03.2027;T1/27;8510 Matkapuhelinkulut;x;5,00;0,00;=SUM(A1)",
        ],
    )
    with patch("rebuild_accounting.root_dir", str(root)):
        rebuild_main(year="2027", finalize=False)
    raw = (root / "2027" / "päiväkirja_cleaned.csv").read_text(encoding="utf-8")
    assert ";'=SUM(A1);" in raw  # suojattu heittomerkillä kaavatulkintaa vastaan
    from csv_safety import row_marked, unescape_if_marked

    first = read(root / "2027" / "päiväkirja_cleaned.csv")[0]
    assert unescape_if_marked(first["Kustannuspaikka"], row_marked(first)) == "=SUM(A1)"


def test_journal_without_the_column_still_works(tmp_path):
    root = build_root(
        tmp_path,
        [
            "Pvm;Tosite;Tili;Selite;Debet €;Kredit €",
            "01.03.2027;T1/27;2871 Ostovelat;x;0,00;5,00",
            "01.03.2027;T1/27;8510 Matkapuhelinkulut;x;5,00;0,00",
        ],
    )
    with patch("rebuild_accounting.root_dir", str(root)):
        rebuild_main(year="2027", finalize=False)
    rows = read(root / "2027" / "päiväkirja_cleaned.csv")
    assert {r["Kustannuspaikka"] for r in rows} == {""}


def test_voucher_level_override_from_the_tui_applies_to_all_rows(tmp_path):
    root = build_root(
        tmp_path,
        [
            "Pvm;Tosite;Tili;Selite;Debet €;Kredit €",
            "01.03.2027;T1/27;2871 Ostovelat;x;0,00;5,00",
            "01.03.2027;T1/27;8510 Matkapuhelinkulut;x;5,00;0,00",
            "02.03.2027;T2/27;2871 Ostovelat;y;0,00;7,00",
            "02.03.2027;T2/27;8510 Matkapuhelinkulut;y;7,00;0,00",
        ],
    )
    with open(root / "2027" / "rebuild_overrides.json", "w", encoding="utf-8") as f:
        json.dump({"T1/27": {"Kustannuspaikka": "Gamma", "1": {"Kustannuspaikka": "Delta"}}}, f)
    with patch("rebuild_accounting.root_dir", str(root)):
        rebuild_main(year="2027", finalize=False)
    rows = read(root / "2027" / "päiväkirja_cleaned.csv")
    t1 = [r["Kustannuspaikka"] for r in rows if r["Tosite"] == "T1/27"]
    assert sorted(t1) == ["Delta", "Gamma"]  # rivikohtainen voittaa tositetason
    assert {r["Kustannuspaikka"] for r in rows if r["Tosite"] == "T2/27"} == {""}


def test_marker_backup_is_recognised_after_an_optional_column_was_added(tmp_path):
    from migrate_legacy_csv import migrate_journal

    path = tmp_path / "päiväkirja.csv"
    path.write_text(
        "Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n"
        "01.01.2026;T1/26;3000 Myynti;'=cmd;;5,00\n",
        encoding="utf-8",
    )
    ib.append_voucher(str(path), proposal())  # luo .bak ja merkkisarakkeen
    assert os.path.exists(str(path) + ".bak")

    with open(path, encoding="utf-8", newline="") as f:
        records = list(csv.reader(f, delimiter=";"))
    marker_idx = records[0].index("Kirjanpito Escaped")
    for i, rec in enumerate(records):
        rec.insert(marker_idx, "Kustannuspaikka" if i == 0 else "")
    with open(path, "w", encoding="utf-8", newline="") as f:
        csv.writer(f, delimiter=";").writerows(records)

    assert migrate_journal(str(path)) == "migrated"
