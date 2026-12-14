"""Tilivälit tuloslaskelmassa ja veroilmoituksessa.

Kolme vikaa, jotka eivät osu tilikausiin 2025 ja 2026 - niillä ei ole
vientejä näillä väleillä - mutta jotka odottavat ensimmäistä vuotta, jolla
on. Kaikki kolme vääristävät veroilmoitusta, eivät pelkkää esitystä.
"""

import os
import sys
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from reports import calculate_pl_from_journal_rows

EMPTY_BS = {
    "assets": {},
    "liabilities": {},
    "total_assets": Decimal("0.00"),
    "total_liabilities": Decimal("0.00"),
}


def pl(*entries):
    """Laskee tuloslaskelman annetuista vienneistä."""
    return calculate_pl_from_journal_rows(ledger(*entries))


def ledger(*entries):
    """(tilinumero, nimi, debet, kredit) -> pääkirjarivit."""
    return [
        {
            "Tilin numero": num,
            "Tilin nimi": name,
            "Debet €": f"{deb:.2f}".replace(".", ","),
            "Kredit €": f"{kred:.2f}".replace(".", ","),
            "Saldo €": "0,00",
            "Pvm": "01.06.2026",
            "Tosite": "T1/26",
        }
        for num, name, deb, kred in entries
    ]


def test_income_tax_accounts_are_not_dropped():
    """Ketju päättyi ehtoon 9000 <= num < 9900.

    Tilit 9900-9999 eivät päätyneet ryhmiin eivätkä tililistaan mutta
    säilyivät taseessa, jolloin tase lakkasi täsmäämästä.
    """
    result = pl(("3000", "Myynti", 0, 10000), ("9900", "Ennakkoverot", 2000, 0))
    assert "9900" in result["accounts"], "tuloverotili katosi kokonaan"
    assert result["groups"]["TULOVEROT"] == Decimal("2000.00")


def test_financial_expenses_are_expenses_not_income():
    """Tilit 9300-9690 ovat korkokuluja ja arvonalentumisia."""
    result = pl(("3000", "Myynti", 0, 10000),
                ("9460", "Korkokulut rahoituslaitoslainoista", 500, 0))
    assert result["groups"]["RAHOITUSKULUT"] == Decimal("500.00")
    assert result["groups"]["RAHOITUSTUOTOT"] == Decimal("0.00")


def test_financial_income_below_9300_still_counts_as_income():
    result = pl(("9220", "Korkotuotot pankkisaamisista", 0, 12))
    assert result["groups"]["RAHOITUSTUOTOT"] == Decimal("12.00")


def test_result_subtracts_financial_expenses_and_taxes():
    result = pl(("3000", "Myynti", 0, 10000), ("9220", "Korkotuotot", 0, 100),
                ("9460", "Korkokulut", 400, 0), ("9900", "Ennakkoverot", 1000, 0))
    # 10000 + 100 - 400 - 1000
    assert result["tulos"] == Decimal("8700.00")


def test_depreciation_is_not_counted_twice():
    """muut_henkilosivukulut summasi kaikki 6-alkuiset paitsi 61xx.

    Se sisälsi myös poistot (68xx), jotka laskettiin erikseen omana
    eränään - eli kuluihin kahdesti, jolloin verotettava tulo jäi liian
    pieneksi juuri poistojen verran.
    """
    from tax_report import calculate_tax_report

    report = calculate_tax_report(
        pl(("3000", "Myynti", 0, 10000), ("6820", "Poistot koneista", 1000, 0)),
        EMPTY_BS,
    )

    assert report["poistot"] == Decimal("1000.00")
    assert report["muut_henkilosivukulut"] == Decimal("0.00")
    assert report["kulut_yhteensa"] == Decimal("1000.00")


def test_financial_expenses_reach_the_tax_return():
    """rahoituskulut oli kovakoodattu nollaksi."""
    from tax_report import calculate_tax_report

    report = calculate_tax_report(
        pl(("3000", "Myynti", 0, 10000), ("9460", "Korkokulut", 250, 0)),
        EMPTY_BS,
    )
    assert report["rahoituskulut"] == Decimal("250.00")
