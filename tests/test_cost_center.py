import csv
import sqlite3
from decimal import Decimal

import db


def test_resolve_cost_center_priority():
    from cost_center import resolve_cost_center

    config = {
        "cost_centers": {
            "vouchers": {"ML44/26": "Podcast"},
            "rules": [
                {"cost_center": "Podcast", "keywords": ["spotify", "röde"]},
                {"cost_center": "Vikasietotila", "keywords": ["transistor", "supporting cast"]},
            ],
        }
    }

    # 1. Explicit row value wins over voucher override and keyword rules
    row_explicit = {
        "Tosite": "ML44/26",
        "Selite": "Spotify payout",
        "Tili": "3390 Palveluiden myynti EU-maihin",
        "Kustannuspaikka": "Muu projekti",
    }
    assert resolve_cost_center(row_explicit, config) == "Muu projekti"

    # 2. Voucher override wins over keyword rules
    row_voucher = {
        "Tosite": "ML44/26",
        "Selite": "Transistor.fm",
        "Tili": "7660 Atk-ohjelmistot",
    }
    assert resolve_cost_center(row_voucher, config) == "Podcast"

    # 3. Keyword rule matches case-insensitively on Selite
    row_keyword = {
        "Tosite": "T312/26",
        "Selite": "RASMUS SANTERI FORSBERG Röde Go",
        "Tili": "7680 Atk-laitehankinnat",
    }
    assert resolve_cost_center(row_keyword, config) == "Podcast"

    # 4. Unmatched returns empty string
    row_none = {
        "Tosite": "T001/26",
        "Selite": "HSL Mobiili",
        "Tili": "7800 Matkaliput",
    }
    assert resolve_cost_center(row_none, config) == ""


def test_apply_cost_centers_mutates_and_returns_rows():
    from cost_center import apply_cost_centers

    config = {
        "cost_centers": {
            "rules": [{"cost_center": "Podcast", "keywords": ["spotify"]}]
        }
    }
    rows = [
        {"Tosite": "T1/26", "Selite": "Spotify AB", "Tili": "3390 Palveluiden myynti"},
        {"Tosite": "T2/26", "Selite": "HSL", "Tili": "7800 Matkaliput"},
    ]
    out = apply_cost_centers(rows, config)
    assert out[0]["Kustannuspaikka"] == "Podcast"
    assert out[1]["Kustannuspaikka"] == ""


def test_summarize_by_cost_center_computes_pl_per_center():
    from cost_center import summarize_by_cost_center

    journal_rows = [
        # Balance sheet rows must be ignored in P&L summary
        {
            "Tosite": "ML44/26",
            "Tili": "1910 Pankkitili 1",
            "Debet": Decimal("584.00"),
            "Kredit": Decimal("0.00"),
            "Kustannuspaikka": "Podcast",
        },
        {
            "Tosite": "ML44/26",
            "Tili": "3390 Palveluiden myynti EU-maihin",
            "Debet": Decimal("0.00"),
            "Kredit": Decimal("584.00"),
            "Kustannuspaikka": "Podcast",
        },
        {
            "Tosite": "T312/26",
            "Tili": "7680 Atk-laitehankinnat",
            "Debet": Decimal("100.00"),
            "Kredit": Decimal("0.00"),
            "Kustannuspaikka": "Podcast",
        },
        {
            "Tosite": "T010/26",
            "Tili": "3000 Myynti",
            "Debet": Decimal("0.00"),
            "Kredit": Decimal("500.00"),
            "Kustannuspaikka": "",
        },
    ]

    summary = summarize_by_cost_center(journal_rows)
    assert "Podcast" in summary
    assert "Kohdistamaton" in summary

    pp = summary["Podcast"]
    assert pp["revenue"] == Decimal("584.00")
    assert pp["expenses"] == Decimal("100.00")
    assert pp["net_profit"] == Decimal("484.00")

    unassigned = summary["Kohdistamaton"]
    assert unassigned["revenue"] == Decimal("500.00")
    assert unassigned["expenses"] == Decimal("0.00")
    assert unassigned["net_profit"] == Decimal("500.00")


def test_export_cost_center_report_csv_escapes_formulas(tmp_path):
    from cost_center import export_cost_center_report_csv, summarize_by_cost_center

    journal_rows = [
        {
            "Tosite": "T1/26",
            "Tili": "3000 Myynti",
            "Debet": Decimal("0.00"),
            "Kredit": Decimal("100.00"),
            "Kustannuspaikka": "=CMD|'/C calc'!A0",
        }
    ]
    summary = summarize_by_cost_center(journal_rows)
    out_csv = tmp_path / "kustannuspaikat.csv"
    export_cost_center_report_csv(summary, str(out_csv))

    with open(out_csv, encoding="utf-8") as f:
        rows = list(csv.reader(f, delimiter=";"))

    assert rows[0] == ["Kustannuspaikka", "Liikevaihto €", "Kulut €", "Rahoitus €", "Tulos €"]
    assert rows[1][0].startswith("'=")
    assert rows[1][1] == "100,00"


def test_db_migration_and_roundtrip_cost_center(tmp_path):
    db_path = str(tmp_path / "legacy.db")

    # Create legacy schema without kustannuspaikka column
    conn = sqlite3.connect(db_path)
    with conn:
        conn.execute("CREATE TABLE vouchers (year TEXT, tosite TEXT, deleted INTEGER DEFAULT 0, PRIMARY KEY (year, tosite))")
        conn.execute(
            """
            CREATE TABLE journal_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                year TEXT, tosite TEXT, pvm TEXT, tili TEXT, selite TEXT, debet REAL, kredit REAL
            )
            """
        )
    conn.close()

    # init_db should migrate safely without dropping data
    db.init_db(db_path)

    db.insert_voucher_and_entries(
        db_path,
        "2026",
        "ML44/26",
        [
            {
                "Pvm": "23.11.2026",
                "Tili": "3390 Palveluiden myynti EU-maihin",
                "Selite": "Spotify AB",
                "Debet": 0.0,
                "Kredit": 584.0,
                "Kustannuspaikka": "Podcast",
            }
        ],
    )

    entries = db.get_active_journal_entries(db_path, "2026")
    assert len(entries) == 1
    assert entries[0]["kustannuspaikka"] == "Podcast"


def test_keywords_match_selite_only_and_ignore_blank():
    from cost_center import resolve_cost_center

    config = {
        "cost_centers": {
            "rules": [
                {"cost_center": "X", "keywords": [" ", "", None, "atk"]},
            ]
        }
    }
    # Whitespace/blank keywords must not match everything
    assert resolve_cost_center({"Selite": "HSL Mobiili", "Tili": "7800"}, config) == ""
    # Account name must not be searched
    row = {"Selite": "foo", "Tili": "7660 Atk-ohjelmistot"}
    assert resolve_cost_center(row, config) == ""


def test_malformed_config_does_not_crash():
    from cost_center import resolve_cost_center

    row = {"Tosite": "1", "Selite": "x"}
    assert resolve_cost_center(row, {"cost_centers": {"rules": "oops", "vouchers": []}}) == ""
    assert resolve_cost_center(row, {"cost_centers": "oops"}) == ""


def test_apply_cost_centers_is_voucher_level():
    from cost_center import apply_cost_centers

    config = {"cost_centers": {"rules": [{"cost_center": "PP", "keywords": ["spotify"]}]}}
    rows = [
        {"Tosite": "T1", "Selite": "Spotify AB", "Tili": "3390"},
        {"Tosite": "T1", "Selite": "ALV", "Tili": "2939"},
        {"Tosite": "T2", "Selite": "HSL", "Tili": "7800"},
    ]
    apply_cost_centers(rows, config)
    assert [r["Kustannuspaikka"] for r in rows] == ["PP", "PP", ""]


def test_explicit_row_value_kept_inside_voucher():
    from cost_center import apply_cost_centers

    rows = [
        {"Tosite": "T1", "Selite": "a", "Kustannuspaikka": "A"},
        {"Tosite": "T1", "Selite": "b", "Kustannuspaikka": "B"},
        {"Tosite": "T1", "Selite": "c"},
    ]
    apply_cost_centers(rows, {})
    # Ristiriitaisella tositteella kohdistamaton rivi ei peri arvausta
    assert [r["Kustannuspaikka"] for r in rows] == ["A", "B", ""]


def test_inheritance_is_independent_of_row_order():
    from cost_center import apply_cost_centers

    config = {
        "cost_centers": {
            "rules": [
                {"cost_center": "PP", "keywords": ["spotify"]},
                {"cost_center": "VS", "keywords": ["transistor"]},
            ]
        }
    }
    rows = [
        {"Tosite": "T1", "Selite": "Transistor fee"},
        {"Tosite": "T1", "Selite": "Spotify payout"},
        {"Tosite": "T1", "Selite": "ALV"},
    ]
    forward = [r["Kustannuspaikka"] for r in apply_cost_centers([dict(r) for r in rows], config)]
    backward = [
        r["Kustannuspaikka"]
        for r in reversed(apply_cost_centers([dict(r) for r in reversed(rows)], config))
    ]
    assert forward == backward == ["VS", "PP", ""]


def test_rule_with_date_and_amount_identifies_transaction_without_voucher_id():
    from decimal import Decimal

    from cost_center import apply_cost_centers

    config = {
        "cost_centers": {
            "rules": [
                {"cost_center": "PP", "date": "23.11.2026", "amount": "584,00"},
            ]
        }
    }
    rows = [
        {"Pvm": "23.11.2026", "Tosite": "T999/26", "Selite": "x", "Debet": Decimal(0), "Kredit": Decimal("584.00")},
        {"Pvm": "23.11.2026", "Tosite": "T999/26", "Selite": "x", "Debet": Decimal("584.00"), "Kredit": Decimal(0)},
        {"Pvm": "24.11.2026", "Tosite": "T1000/26", "Selite": "x", "Debet": Decimal("584.00"), "Kredit": Decimal(0)},
        {"Pvm": "23.11.2026", "Tosite": "T1001/26", "Selite": "x", "Debet": Decimal("10.00"), "Kredit": Decimal(0)},
    ]
    apply_cost_centers(rows, config)
    assert [r["Kustannuspaikka"] for r in rows] == ["PP", "PP", "", ""]


def test_rule_criteria_are_anded_and_rule_needs_a_criterion():
    from decimal import Decimal

    from cost_center import resolve_cost_center

    row = {"Pvm": "01.01.2026", "Selite": "Spotify", "Debet": Decimal(5), "Kredit": Decimal(0)}
    both = {"cost_centers": {"rules": [{"cost_center": "X", "keywords": ["spotify"], "amount": "6"}]}}
    assert resolve_cost_center(row, both) == ""
    empty = {"cost_centers": {"rules": [{"cost_center": "X"}]}}
    assert resolve_cost_center(row, empty) == ""
    ok = {"cost_centers": {"rules": [{"cost_center": "X", "keywords": ["spotify"], "amount": 5}]}}
    assert resolve_cost_center(row, ok) == "X"


def test_unknown_voucher_keys_reports_stale_entries():
    from cost_center import unknown_voucher_keys

    config = {"cost_centers": {"vouchers": {"T1/26": "A", "T9/26": "B"}}}
    rows = [{"Tosite": "T1/26"}]
    assert unknown_voucher_keys(rows, config) == ["T9/26"]
    assert unknown_voucher_keys(rows, {}) == []


def test_unparsable_amount_makes_rule_never_match():
    from cost_center import resolve_cost_center

    row = {"Selite": "Spotify", "Debet": "5", "Kredit": "0"}
    cfg = {"cost_centers": {"rules": [{"cost_center": "X", "keywords": ["spotify"], "amount": "abc"}]}}
    assert resolve_cost_center(row, cfg) == ""
