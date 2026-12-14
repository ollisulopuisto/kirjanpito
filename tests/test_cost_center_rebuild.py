"""Kustannuspaikat koko rebuild-putkessa, myös --finalize-uudelleennumeroinnin kanssa."""

import csv
import json
import os
import shutil
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rebuild_accounting import main as rebuild_main

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def build_root(tmp_path, config_extra, overrides=None):
    root = tmp_path / "root"
    os.makedirs(root, exist_ok=True)
    shutil.copy(os.path.join(PROJECT_ROOT, "tilikartta.csv"), root / "tilikartta.csv")
    cfg = {}
    cfg.update(config_extra)
    with open(root / "rebuild_config.json", "w", encoding="utf-8") as f:
        json.dump(cfg, f)

    year_dir = root / "2026"
    os.makedirs(year_dir, exist_ok=True)
    # Vain muut kuin pankkitositteet säilyvät päiväkirja.csv:stä sellaisenaan;
    # pankkia koskettavat tositteet rakennetaan tiliotteista.
    rows = [
        "01.03.2026;T200/26;2871 Ostovelat;Spotify lasku;0,00;50,00",
        "01.03.2026;T200/26;8510 Matkapuhelinkulut;Spotify lasku;50,00;0,00",
        "02.03.2026;T300/26;2871 Ostovelat;Muu lasku;0,00;20,00",
        "02.03.2026;T300/26;8510 Matkapuhelinkulut;Muu lasku;20,00;0,00",
    ]
    with open(year_dir / "päiväkirja.csv", "w", encoding="utf-8") as f:
        f.write("Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n")
        f.writelines(r + "\n" for r in rows)
    if overrides:
        with open(year_dir / "rebuild_overrides.json", "w", encoding="utf-8") as f:
            json.dump(overrides, f)
    return root


def read_report(root):
    path = root / "2026" / "raportit" / "kustannuspaikat.csv"
    with open(path, encoding="utf-8") as f:
        return {r[0]: r for r in csv.reader(f, delimiter=";")}


def test_voucher_override_uses_original_ids_even_when_finalizing(tmp_path):
    root = build_root(
        tmp_path,
        {"cost_centers": {"vouchers": {"T200/26": "Alpha"}}},
    )
    with patch("rebuild_accounting.root_dir", str(root)):
        rebuild_main(year="2026", finalize=True)
    report = read_report(root)
    assert report["Alpha"][2] == "50,00"


def test_keyword_rule_tags_whole_voucher(tmp_path):
    root = build_root(
        tmp_path,
        {"cost_centers": {"rules": [{"cost_center": "Beta", "keywords": ["spotify"]}]}},
    )
    with patch("rebuild_accounting.root_dir", str(root)):
        rebuild_main(year="2026", finalize=False)
    assert read_report(root)["Beta"][2] == "50,00"


def test_override_file_can_set_explicit_cost_center(tmp_path):
    root = build_root(
        tmp_path,
        {"cost_centers": {"rules": []}},
        overrides={"T300/26": {"0": {"Kustannuspaikka": "Gamma"}}},
    )
    with patch("rebuild_accounting.root_dir", str(root)):
        rebuild_main(year="2026", finalize=False)
    assert read_report(root)["Gamma"][2] == "20,00"


def test_stale_report_removed_when_config_no_longer_defines_cost_centers(tmp_path):
    root = build_root(tmp_path, {"cost_centers": {"vouchers": {"T200/26": "Alpha"}}})
    with patch("rebuild_accounting.root_dir", str(root)):
        rebuild_main(year="2026", finalize=False)
    report = root / "2026" / "raportit" / "kustannuspaikat.csv"
    assert report.exists()

    with open(root / "rebuild_config.json", "w", encoding="utf-8") as f:
        json.dump({}, f)
    with patch("rebuild_accounting.root_dir", str(root)):
        rebuild_main(year="2026", finalize=False)
    assert not report.exists()


def test_date_and_amount_rule_survives_renumbering_and_stale_voucher_key_warns(tmp_path, capsys):
    root = build_root(
        tmp_path,
        {
            "cost_centers": {
                "vouchers": {"T777/26": "Vanha"},
                "rules": [{"cost_center": "Delta", "date": "02.03.2026", "amount": "20,00"}],
            }
        },
    )
    with patch("rebuild_accounting.root_dir", str(root)):
        rebuild_main(year="2026", finalize=True)
    assert read_report(root)["Delta"][2] == "20,00"
    assert "T777/26" in capsys.readouterr().out


def test_default_financial_statement_template_splits_9xxx_ranges(tmp_path):
    root = build_root(tmp_path, {})
    with patch("rebuild_accounting.root_dir", str(root)):
        rebuild_main(year="2026", finalize=False)
    template = (root / "tilinpaatos_pohja.txt").read_text(encoding="utf-8")
    assert "{{t9000..9699}}" in template
    assert "TILINPÄÄTÖSSIIRROT: {{t9700..9899}}" in template
    assert "TULOVEROT: {{t9900..9999}}" in template
    assert "{{t9000..9999}}" not in template
