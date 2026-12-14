import sqlite3
from decimal import Decimal

from shareholder_withdrawals import (
    calculate_tax_free_withdrawals,
    format_shareholder_summary,
    get_shareholder_balances,
)


def test_calculate_tax_free_withdrawals():
    """Esimerkki 5.12.2026: osakas on velkaa yhtiölle myös SVOP-kuittauksen jälkeen."""
    balances = {
        "saamiset_osakkailta": Decimal("4426.08"),
        "velat_osakkaille": Decimal("-245.75"),
        "svop": Decimal("4108.10"),
        "retained_earnings": Decimal("-1266.83"),
        # Päivärahat ovat jo 2941:ssä; niitä ei lasketa uudelleen.
        "unpaid_per_diems": [{"year": "2025", "pvm": "05.10.2025", "tosite": "479/25",
                              "selite": "(MAKSAMATTA)", "amount": Decimal("665.00")}],
    }
    res = calculate_tax_free_withdrawals(balances, 2026)
    assert res["overdraft"] == Decimal("245.75")
    assert res["shareholder_debt"] == Decimal("4671.83")
    assert res["svop_cap"] == Decimal("2841.27")
    assert res["svop_offset"] == Decimal("2841.27")
    assert res["debt_after_svop"] == Decimal("1830.56")
    assert res["withdrawable"] == Decimal("0.00")
    assert res["total_tax_free_capacity"] == Decimal("0.00")
    assert res["benefits"]["liikunta_kulttuuri_cap"] == Decimal("540.00")
    assert any("TVL 53 a §" in r for r in res["recommendations"])


def test_withdrawable_when_company_owes_owner():
    res = calculate_tax_free_withdrawals(
        {"saamiset_osakkailta": 0, "velat_osakkaille": Decimal("1000"), "svop": Decimal("500"),
         "retained_earnings": Decimal("200")}, 2025)
    assert res["svop_cap"] == Decimal("500")  # voitto ei kasvata SVOP-palautusta
    assert res["withdrawable"] == Decimal("1500")
    assert res["svop_offset"] == 0
    assert res["benefits"]["liikunta_kulttuuri_cap"] == Decimal("400.00")


def test_get_shareholder_balances_from_sqlite(tmp_path):
    db_file = tmp_path / "test.db"
    conn = sqlite3.connect(db_file)
    conn.execute("""
        CREATE TABLE journal_entries (
            id INTEGER PRIMARY KEY,
            year TEXT,
            tosite TEXT,
            pvm TEXT,
            tili TEXT,
            selite TEXT,
            debet REAL,
            kredit REAL
        )
    """)
    # Insert 1755 (saamiset osakkailta)
    conn.execute(
        "INSERT INTO journal_entries (year, tosite, pvm, tili, selite, debet, kredit) "
        "VALUES ('2026', 'AS1/26', '01.01.2026', '1755 Saamiset osakkailta', 'Alkusaldot', 4426.08, 0.0)"
    )
    # Insert 2941 (velat osakkaille)
    conn.execute(
        "INSERT INTO journal_entries (year, tosite, pvm, tili, selite, debet, kredit) "
        "VALUES ('2026', 'AS1/26', '01.01.2026', '2941 Velat osakkaille', 'Alkusaldot', 0.0, 1778.83)"
    )
    # Insert 2061 (SVOP)
    conn.execute(
        "INSERT INTO journal_entries (year, tosite, pvm, tili, selite, debet, kredit) "
        "VALUES ('2026', 'AS1/26', '01.01.2026', '2061 Sijoitetun vapaan pääoman rahasto', 'Alkusaldot', 0.0, 4108.10)"
    )
    # Insert 2025 unpaid per diem
    conn.execute(
        "INSERT INTO journal_entries (year, tosite, pvm, tili, selite, debet, kredit) "
        "VALUES ('2025', '479/25', '05.10.2025', '7890 Ulkomaan päivärahat', 'Päivärahat 29.9.–5.10.2025 (MAKSAMATTA)', 665.00, 0.0)"
    )
    conn.commit()
    conn.close()

    balances = get_shareholder_balances(str(db_file), year="2026")

    assert balances["saamiset_osakkailta"] == Decimal("4426.08")
    assert balances["velat_osakkaille"] == Decimal("1778.83")
    assert balances["svop"] == Decimal("4108.10")
    assert len(balances["unpaid_per_diems"]) == 1
    assert balances["unpaid_per_diems"][0]["amount"] == Decimal("665.00")


def test_format_shareholder_summary():
    from textual.content import Content

    balances = {"saamiset_osakkailta": Decimal("4426.08"), "velat_osakkaille": Decimal("-245.75"),
                "svop": Decimal("4108.10"), "retained_earnings": Decimal("-1266.83")}
    summary = calculate_tax_free_withdrawals(balances, 2026)
    text = format_shareholder_summary(summary, year="2026")
    Content.from_markup(text)
    assert "OSAKKAAN NOSTOT MUUTEN KUIN PALKKANA" in text
    assert "2 841,27" in text and "1 830,56" in text and "-245,75" in text
    assert "polkupy" not in text.lower()
    plain = format_shareholder_summary(summary, year="2026", rich_markup=False)
    assert "[" not in plain


def test_benefits_and_allowances_tracking(tmp_path):
    db_file = tmp_path / "test_benefits.db"
    conn = sqlite3.connect(db_file)
    conn.execute("""
        CREATE TABLE journal_entries (
            id INTEGER PRIMARY KEY,
            year TEXT,
            tosite TEXT,
            pvm TEXT,
            tili TEXT,
            selite TEXT,
            debet REAL,
            kredit REAL
        )
    """)
    # 7073: Liikunta ja kulttuuri (150 €)
    conn.execute(
        "INSERT INTO journal_entries (year, tosite, pvm, tili, selite, debet, kredit) "
        "VALUES ('2026', 'T1/26', '15.01.2026', '7073 Henkilökunnan liikunta- ja kulttuurisetelit', 'Smartum', 150.00, 0.0)"
    )
    # 7870: Kilometrikorvaukset (120 €)
    conn.execute(
        "INSERT INTO journal_entries (year, tosite, pvm, tili, selite, debet, kredit) "
        "VALUES ('2026', 'T2/26', '20.02.2026', '7870 Kilometrikorvaukset', 'Työajot Tampere', 120.00, 0.0)"
    )
    # 8340: Koulutus (280 €)
    conn.execute(
        "INSERT INTO journal_entries (year, tosite, pvm, tili, selite, debet, kredit) "
        "VALUES ('2026', 'T3/26', '10.03.2026', '8340 Koulutus', 'Verkkokurssi', 280.00, 0.0)"
    )
    conn.commit()
    conn.close()

    balances = get_shareholder_balances(str(db_file), year="2026")
    calc = calculate_tax_free_withdrawals(balances, 2026)

    assert calc["benefits"]["liikunta_kulttuuri_used"] == Decimal("150.00")
    assert calc["benefits"]["liikunta_kulttuuri_remaining"] == Decimal("390.00")  # 540 € (2026)
    assert calc["benefits"]["kilometrikorvaukset_used"] == Decimal("120.00")
    assert calc["benefits"]["koulutus_used"] == Decimal("280.00")

    summary_text = format_shareholder_summary(calc, year="2026")
    assert "Liikunta ja kulttuuri" in summary_text
    assert "Työsuhdepolkupyörä" not in summary_text


def test_tax_planning_tips():
    from shareholder_withdrawals import get_tax_planning_tips

    tips = get_tax_planning_tips()
    assert len(tips) >= 5
    # Verify key topics are covered
    topics = " ".join([t["title"] + " " + t["text"] for t in tips])
    assert "Pääomalaina" in topics or "pääomalaina" in topics
    assert "Omien osakkeiden" in topics or "omat osakkeet" in topics
    assert "Työhuone" in topics or "työhuone" in topics
    assert "Holding" in topics or "holding" in topics
