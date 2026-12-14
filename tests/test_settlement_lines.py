"""Wisen kautta maksettujen laskujen vientirivit.

Myyntilaskun suoritus hyvitti myyntisaamisia summalla b_amt - fee, vaikka
palkkio veloitettiin samalla tositteella erikseen tilille 8560. Tosite meni
epätasapainoon tasan 2 x fee verran.

Vika ei ollut osunut oikeaan aineistoon: yksikään tosite tilikausilla 2025 ja
2026 ei koske sekä tiliä 1701 että 8560, ja kaikki 104 palkkiollista tositetta
kulkivat ostolaskuhaaran kautta, joka oli oikein. Ensimmäinen Wisen kautta
maksettu myyntilasku olisi kaatanut täsmäytyksen.

Haarat olivat tosite tositteelta kirjoitettuna main():n sisällä, jolloin niitä
ei voinut testata muuten kuin ajamalla koko rakennus. Ne ovat nyt omana
funktionaan, jotta epäsymmetria ostoon nähden ei pääse palaamaan huomaamatta.
"""

import os
import sys
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rebuild_accounting import settlement_lines

LIAB = "2871 Ostovelat"
RECV = "1701 Myyntisaamiset"


def call(b_amt, fee, is_purchase, counter_acc=None):
    if counter_acc is None:
        counter_acc = LIAB if is_purchase else RECV
    return settlement_lines(
        "01.06.2026",
        "T001/26",
        "Asiakas Oy lasku 123",
        Decimal(b_amt),
        Decimal(fee),
        counter_acc,
        is_purchase=is_purchase,
        bank_account="1910 Pankkitili 1",
    )


def totals(lines):
    debet = sum((r["Debet €"] for r in lines), Decimal("0.00"))
    kredit = sum((r["Kredit €"] for r in lines), Decimal("0.00"))
    return debet, kredit


def amount_on(lines, account_prefix):
    """(debet, kredit) tilille, jonka numero alkaa annetulla merkkijonolla."""
    rows = [r for r in lines if r["Tili"].startswith(account_prefix)]
    return totals(rows)


def test_sales_receipt_with_fee_balances():
    """Tämä oli itse vika: tosite oli auki 2 x fee verran."""
    lines = call("100.00", "5.00", is_purchase=False)
    debet, kredit = totals(lines)
    assert debet == kredit, f"tosite epätasapainossa: {debet} vs {kredit}"


def test_sales_receipt_clears_the_gross_receivable():
    """Asiakas maksoi 105, Wise piti 5, pankille tuli 100.

    Saaminen kuittaantuu bruttona - se on summa, jonka asiakas oli velkaa,
    ei se mitä pankkitilille jäi.
    """
    lines = call("100.00", "5.00", is_purchase=False)
    assert amount_on(lines, "1701") == (Decimal("0.00"), Decimal("105.00"))
    assert amount_on(lines, "1910") == (Decimal("100.00"), Decimal("0.00"))
    assert amount_on(lines, "8560") == (Decimal("5.00"), Decimal("0.00"))


def test_purchase_payment_clears_the_net_liability():
    """Peilikuva: lasku oli 95, Wise otti 5, pankilta lähti 100."""
    lines = call("-100.00", "5.00", is_purchase=True)
    debet, kredit = totals(lines)
    assert debet == kredit
    assert amount_on(lines, "2871") == (Decimal("95.00"), Decimal("0.00"))
    assert amount_on(lines, "1910") == (Decimal("0.00"), Decimal("100.00"))
    assert amount_on(lines, "8560") == (Decimal("5.00"), Decimal("0.00"))


def test_fee_is_always_an_expense_to_us():
    """Palkkio veloitetaan tilille 8560 kumpaankin suuntaan.

    Osto ja myynti eroavat vain siinä, kumpaan suuntaan palkkio siirtää
    vastatilin summaa pankin liikkeeseen nähden.
    """
    for b_amt, is_purchase in (("100.00", False), ("-100.00", True)):
        lines = call(b_amt, "5.00", is_purchase)
        assert amount_on(lines, "8560") == (Decimal("5.00"), Decimal("0.00"))


def test_no_fee_row_when_there_is_no_fee():
    for b_amt, is_purchase in (("100.00", False), ("-100.00", True)):
        lines = call(b_amt, "0.00", is_purchase)
        assert not [r for r in lines if r["Tili"].startswith("8560")]
        debet, kredit = totals(lines)
        assert debet == kredit


def test_every_direction_and_fee_combination_balances():
    """Tositteen tasapaino on ehto, joka ei saa riippua haarasta.

    Mukana myös palautukset (raha vastakkaiseen suuntaan), joissa palkkiota
    ei kirjata lainkaan.
    """
    for b_amt in ("100.00", "-100.00", "0.01", "-0.01"):
        for fee in ("0.00", "5.00", "0.01", "100.00"):
            for is_purchase in (True, False):
                lines = call(b_amt, fee, is_purchase)
                debet, kredit = totals(lines)
                assert debet == kredit, (
                    f"epätasapaino: b_amt={b_amt} fee={fee} "
                    f"is_purchase={is_purchase}: {debet} vs {kredit}"
                )


def test_refunds_do_not_record_a_fee():
    """Palautushaarat jättävät palkkion kirjaamatta.

    Tämä on tietoinen nykytila, ei korjattu vika: tosite pysyy tasapainossa,
    mutta jos Wise veloitti palautuksesta palkkion, se ei päädy kuluksi.
    Testi kiinnittää käytöksen, jotta muutos näkyy muutoksena.
    """
    for b_amt, is_purchase in (("100.00", True), ("-100.00", False)):
        lines = call(b_amt, "5.00", is_purchase)
        assert not [r for r in lines if r["Tili"].startswith("8560")]
        debet, kredit = totals(lines)
        assert debet == kredit


def test_counter_account_is_the_one_found_on_the_original_voucher():
    """Ostolaskun velkatili tulee alkuperäiseltä tositteelta (2871 tai 2941)."""
    lines = call("-100.00", "0.00", is_purchase=True, counter_acc="2941 Velat osakkaille")
    assert amount_on(lines, "2941") == (Decimal("100.00"), Decimal("0.00"))
