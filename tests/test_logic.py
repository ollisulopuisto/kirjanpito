from datetime import date
from decimal import Decimal

from logic import Tasmauttaja
from models import Paakirjavienti, Pankkitapahtuma, Tasevienti


def test_tasmauttaja_tasmaamattomat():
    paakirja = [
        Paakirjavienti(
            account_number=1910,
            account_name="Pankki",
            date=date(2025, 1, 1),
            voucher_id="T1/25",
            description="Löytyy",
            credit=Decimal("100.00"),
            balance=Decimal(0),
        )
    ]
    pankki = [
        Pankkitapahtuma(
            id="1",
            date=date(2025, 1, 1),
            amount=Decimal("-100.00"),
            currency="EUR",
            description="Löytyy",
            amount_eur=Decimal("-100.00"),
        ),
        Pankkitapahtuma(
            id="2",
            date=date(2025, 1, 2),
            amount=Decimal("-50.00"),
            currency="EUR",
            description="Puuttuu",
            amount_eur=Decimal("-50.00"),
        ),
    ]

    tasmauttaja = Tasmauttaja(paakirja, pankki, [])
    tasmaamattomat = tasmauttaja.etsi_tasmaamattomat_pankkitapahtumat()

    assert len(tasmaamattomat) == 1
    assert tasmaamattomat[0][0].id == "2"


def test_tasmauttaja_tuplat():
    paakirja = [
        Paakirjavienti(
            account_number=1910,
            account_name="Pankki",
            date=date(2025, 1, 1),
            voucher_id="T1/25",
            description="Tuotu",
            credit=Decimal("10.00"),
            balance=Decimal(0),
        ),
        Paakirjavienti(
            account_number=1910,
            account_name="Pankki",
            date=date(2025, 1, 1),
            voucher_id="OL1/25",
            description="Manuaalinen",
            credit=Decimal("10.00"),
            balance=Decimal(0),
        ),
    ]
    pankki = []

    tasmauttaja = Tasmauttaja(paakirja, pankki, [])
    tuplat = [d for d in tasmauttaja.etsi_potentiaaliset_tuplat()]

    assert len(tuplat) >= 1


def test_paakirja_vs_tase():
    paakirja = [
        Paakirjavienti(
            account_number=1910,
            account_name="Pankki",
            date=date(2025, 1, 1),
            voucher_id="T1/25",
            description="D",
            debit=Decimal("100.00"),
            balance=Decimal("100.00"),
        ),
        Paakirjavienti(
            account_number=1910,
            account_name="Pankki",
            date=date(2025, 1, 2),
            voucher_id="T2/25",
            description="C",
            credit=Decimal("20.00"),
            balance=Decimal("80.00"),
        ),
    ]
    tase = [
        Tasevienti(
            account_number=1910, account_name="Pankki", balance=Decimal("80.00")
        ),  # Täsmää
        Tasevienti(
            account_number=1701, account_name="Myynti", balance=Decimal("50.00")
        ),  # Erotus (ei pääkirjassa)
    ]

    tasmauttaja = Tasmauttaja(paakirja, [], tase)
    erot = tasmauttaja.tarkista_paakirja_vs_tase()

    # 1701 on taseessa mutta ei pääkirjassa -> ero (0 vs 50)
    assert any(e[0] == 1701 for e in erot)


def test_sisaiset_siirrot():
    paakirja = [
        # Siirto tililtä 1910 tilille 1912
        Paakirjavienti(
            account_number=1910,
            account_name="P1",
            date=date(2025, 1, 1),
            voucher_id="T1",
            description="Siirto",
            credit=Decimal("50.00"),
            balance=Decimal(0),
        ),
        # Vastakirjaus tilillä 1912
        Paakirjavienti(
            account_number=1912,
            account_name="B",
            date=date(2025, 1, 1),
            voucher_id="T1",
            description="Siirto",
            debit=Decimal("50.00"),
            balance=Decimal(0),
        ),
        # Epätasapainoinen siirto
        Paakirjavienti(
            account_number=1910,
            account_name="P1",
            date=date(2025, 1, 2),
            voucher_id="T2",
            description="Siirto bonustilille",
            credit=Decimal("30.00"),
            balance=Decimal(0),
        ),
    ]

    tasmauttaja = Tasmauttaja(paakirja, [], [])
    erot = tasmauttaja.etsi_sisaiset_siirtoerot()

    assert len(erot) == 1
    assert erot[0][0].date == date(2025, 1, 2)
    assert erot[0][0].account_number == 1910


def test_etsi_sisaiset_siirtoerot_monen_tilin_tosite():
    # Tosite T21/25, jossa siirto Pankkitililtä (1910) ALV-tilille (1911)
    # Ja samalla tositteella siirto Bonustilille (1912)
    paakirja = [
        Paakirjavienti(
            account_number=1910,
            account_name="Pankkitili",
            date=date(2025, 6, 4),
            voucher_id="T21/25",
            description="Moved 5,200.00 EUR to ALV",
            debit=Decimal(0),
            credit=Decimal(5200),
            balance=Decimal(0),
        ),
        Paakirjavienti(
            account_number=1911,
            account_name="ALV-tili",
            date=date(2025, 6, 4),
            voucher_id="T21/25",
            description="Moved 5,200.00 EUR to ALV",
            debit=Decimal(5200),
            credit=Decimal(0),
            balance=Decimal(0),
        ),
        Paakirjavienti(
            account_number=1910,
            account_name="Pankkitili",
            date=date(2025, 6, 4),
            voucher_id="T21/25",
            description="Moved 2,500.00 EUR to Bonuksia",
            debit=Decimal(0),
            credit=Decimal(2500),
            balance=Decimal(0),
        ),
        Paakirjavienti(
            account_number=1912,
            account_name="Bonustili",
            date=date(2025, 6, 4),
            voucher_id="T21/25",
            description="Moved 2,500.00 EUR to Bonuksia",
            debit=Decimal(2500),
            credit=Decimal(0),
            balance=Decimal(0),
        ),
    ]
    tasmauttaja = Tasmauttaja(paakirja, [], [])
    erot = tasmauttaja.etsi_sisaiset_siirtoerot()
    assert len(erot) == 0


def test_tarkista_vastatilit_sallii_alv_ja_valuutta():
    paakirja = [
        Paakirjavienti(
            account_number=1910,
            account_name="Pankkitili",
            date=date(2025, 6, 4),
            voucher_id="T21/25",
            description="Moved to ALV",
            debit=Decimal(0),
            credit=Decimal(5200),
            balance=Decimal(0),
        ),
        Paakirjavienti(
            account_number=1911,
            account_name="ALV-tili",
            date=date(2025, 6, 4),
            voucher_id="T21/25",
            description="Moved from Pankkitili",
            debit=Decimal(5200),
            credit=Decimal(0),
            balance=Decimal(0),
        ),
    ]
    tasmauttaja = Tasmauttaja(paakirja, [], [])
    virheet = tasmauttaja.tarkista_vastatilit()
    assert len(virheet) == 0


def test_etsi_sisaiset_siirtoerot_valuuttatili():
    # Siirto Pankkitililtä (1910) Valuuttatilille (1984) eri tositteilla mutta samana päivänä
    paakirja = [
        Paakirjavienti(
            account_number=1910,
            account_name="Pankkitili",
            date=date(2025, 7, 5),
            voucher_id="T100",
            description="Siirto valuuttatilille",
            credit=Decimal("145.41"),
            balance=Decimal(0),
        ),
        Paakirjavienti(
            account_number=1984,
            account_name="Valuuttatili",
            date=date(2025, 7, 5),
            voucher_id="MT16/25",
            description="Spirit rahojen palautus",
            debit=Decimal("145.41"),
            balance=Decimal(0),
        ),
    ]
    tasmauttaja = Tasmauttaja(paakirja, [], [])
    erot = tasmauttaja.etsi_sisaiset_siirtoerot()
    assert len(erot) == 0


def test_tasmaamattomat_sanoma_split():
    # Sanoma-tapaus: Yksi tilioterivi, kaksi pääkirjavientiä samalla tositteella
    pt = Pankkitapahtuma(
        id="1",
        date=date(2025, 4, 24),
        amount=Decimal("4467.80"),
        currency="EUR",
        description="Sanoma",
    )
    paakirja = [
        Paakirjavienti(
            account_number=1910,
            account_name="P1",
            date=date(2025, 4, 24),
            voucher_id="T6/25",
            description="Osa 1",
            debit=Decimal("3614.40"),
            credit=Decimal(0),
            balance=Decimal(0),
        ),
        Paakirjavienti(
            account_number=1910,
            account_name="P1",
            date=date(2025, 4, 24),
            voucher_id="T6/25",
            description="Osa 2",
            debit=Decimal("853.40"),
            credit=Decimal(0),
            balance=Decimal(0),
        ),
    ]
    tasmauttaja = Tasmauttaja(paakirja, [pt], [])
    tasmaamattomat = tasmauttaja.etsi_tasmaamattomat_pankkitapahtumat()
    assert len(tasmaamattomat) == 0


def test_tasmaamattomat_ml_warning():
    # Tapaus: Lasku kirjattu suoraan pankkitilille
    pt = Pankkitapahtuma(
        id="2",
        date=date(2025, 5, 1),
        amount=Decimal("100.00"),
        currency="EUR",
        description="Asiakas",
    )
    paakirja = [
        Paakirjavienti(
            account_number=1910,
            account_name="P1",
            date=date(2025, 5, 1),
            voucher_id="ML10/25",
            description="Myyntilasku",
            debit=Decimal("100.00"),
            credit=Decimal(0),
            balance=Decimal(0),
        )
    ]
    tasmauttaja = Tasmauttaja(paakirja, [pt], [])
    tasmaamattomat = tasmauttaja.etsi_tasmaamattomat_pankkitapahtumat()
    assert len(tasmaamattomat) == 1
    # Check that "laskuna (ML/OL)" is in the error message
    assert any("laskuna (ML/OL)" in t[1] for t in tasmaamattomat)


def test_double_entry_warning():
    # Tapaus: Sekä ML että T samalla summalla pankkitilillä
    paakirja = [
        Paakirjavienti(
            account_number=1910,
            account_name="P1",
            date=date(2025, 8, 1),
            voucher_id="ML50/25",
            description="Myyntilasku",
            debit=Decimal("8032.00"),
            credit=Decimal(0),
            balance=Decimal(0),
        ),
        Paakirjavienti(
            account_number=1910,
            account_name="P1",
            date=date(2025, 8, 5),
            voucher_id="T50/25",
            description="Suoritus",
            debit=Decimal("8032.00"),
            credit=Decimal(0),
            balance=Decimal(0),
        ),
    ]
    tasmauttaja = Tasmauttaja(paakirja, [], [])
    tuplat = tasmauttaja.etsi_potentiaaliset_tuplat()
    assert len(tuplat) == 1
    assert "DOUBLE ENTRY" in tuplat[0][2]


def test_tasmaamattomat_currency_conversion():
    # Tapaus: USD tiliote, EUR pääkirja
    pt = Pankkitapahtuma(
        id="3",
        date=date(2025, 7, 5),
        amount=Decimal("167.98"),
        currency="USD",
        description="Spirit Air",
        amount_eur=Decimal("145.41"),  # Muunnettu summa
    )
    paakirja = [
        Paakirjavienti(
            account_number=1910,
            account_name="P1",
            date=date(2025, 7, 5),
            voucher_id="T100",
            description="Spirit rahojen palautus",
            debit=Decimal("145.41"),
            credit=Decimal(0),
            balance=Decimal(0),
        )
    ]
    tasmauttaja = Tasmauttaja(paakirja, [pt], [])
    tasmaamattomat = tasmauttaja.etsi_tasmaamattomat_pankkitapahtumat()
    # Pitäisi löytyä täsmällinen osuma pt.amount_eur perusteella
    assert len(tasmaamattomat) == 0


def test_etsi_tositenumero_aukot():
    paakirja = [
        Paakirjavienti(
            account_number=1910,
            account_name="Pankki",
            date=date(2025, 1, 1),
            voucher_id="T1/25",
            description="Tapahtuma 1",
            debit=Decimal("100.00"),
            balance=Decimal("100.00"),
        ),
        Paakirjavienti(
            account_number=1910,
            account_name="Pankki",
            date=date(2025, 1, 2),
            voucher_id="T3/25",
            description="Tapahtuma 3",
            debit=Decimal("100.00"),
            balance=Decimal("200.00"),
        ),
        # Test OL prefix
        Paakirjavienti(
            account_number=2871,
            account_name="Ostovelat",
            date=date(2025, 1, 1),
            voucher_id="OL10/25",
            description="Lasku 10",
            credit=Decimal("50.00"),
            balance=Decimal("-50.00"),
        ),
        Paakirjavienti(
            account_number=2871,
            account_name="Ostovelat",
            date=date(2025, 1, 2),
            voucher_id="OL12/25",
            description="Lasku 12",
            credit=Decimal("50.00"),
            balance=Decimal("-100.00"),
        ),
    ]
    tasmauttaja = Tasmauttaja(paakirja, [], [])
    aukot = tasmauttaja.etsi_tositenumero_aukot()

    assert len(aukot) == 2

    t_gap = next(a for a in aukot if a[2] == "Pankkitapahtuma")
    assert t_gap[0] == "T1/25"
    assert t_gap[1] == "T3/25"

    ol_gap = next(a for a in aukot if a[2] == "Ostolasku")
    assert ol_gap[0] == "OL10/25"
    assert ol_gap[1] == "OL12/25"


def test_etsi_puuttuvat_pdf_tositteet(tmp_path):
    tositteet_dir = tmp_path / "tositteet"
    tositteet_dir.mkdir()
    (tositteet_dir / "T001_25.pdf").write_text("dummy pdf content")

    paakirja = [
        Paakirjavienti(
            account_number=1910,
            account_name="Pankki",
            date=date(2025, 1, 1),
            voucher_id="T1/25",
            description="Löytyy kuitti",
            debit=Decimal("100.00"),
            balance=Decimal("100.00"),
        ),
        Paakirjavienti(
            account_number=1910,
            account_name="Pankki",
            date=date(2025, 1, 2),
            voucher_id="T2/25",
            description="Puuttuu kuitti",
            credit=Decimal("50.00"),
            balance=Decimal("50.00"),
        ),
    ]
    tasmauttaja = Tasmauttaja(paakirja, [], [])
    puuttuvat = tasmauttaja.etsi_puuttuvat_pdf_tositteet(str(tmp_path))

    assert len(puuttuvat) == 1
    assert puuttuvat[0][0] == "T2/25"
    assert puuttuvat[0][3] == "Puuttuu kuitti"


def test_etsi_sisaiset_siirtoerot_date_bucketed_cross_voucher_matching():
    # Multiple internal transfers across different dates and vouchers
    # Verifies date-bucketed matching parity: same-date counterpart matches, different-date does not
    d1 = date(2025, 3, 10)
    d2 = date(2025, 3, 11)
    d3 = date(2025, 3, 12)

    paakirja = [
        # Transfer pair on d1 across different vouchers
        Paakirjavienti(
            account_number=1910,
            account_name="Pankkitili",
            date=d1,
            voucher_id="T10",
            description="Siirto Bonustilille",
            credit=Decimal("300.00"),
            balance=Decimal(0),
        ),
        Paakirjavienti(
            account_number=1912,
            account_name="Bonustili",
            date=d1,
            voucher_id="MT5",
            description="Moved 300 to Bonus",
            debit=Decimal("300.00"),
            balance=Decimal(0),
        ),
        # Unmatched transfer on d2 (counterpart is on d3, not on d2)
        Paakirjavienti(
            account_number=1910,
            account_name="Pankkitili",
            date=d2,
            voucher_id="T11",
            description="Siirto ALV-tilille",
            credit=Decimal("500.00"),
            balance=Decimal(0),
        ),
        Paakirjavienti(
            account_number=1911,
            account_name="ALV-tili",
            date=d3,
            voucher_id="MT6",
            description="Moved 500 to ALV",
            debit=Decimal("500.00"),
            balance=Decimal(0),
        ),
    ]

    t = Tasmauttaja(paakirja, [], [])
    erot = t.etsi_sisaiset_siirtoerot()

    # The pair on d1 matches cleanly across vouchers T10 and MT5.
    # The entries on d2 and d3 do not match on date, so both are reported as unmatched transfer errors.
    assert len(erot) == 2
    erot_vouchers = {e[0].voucher_id for e in erot}
    assert erot_vouchers == {"T11", "MT6"}


def test_bank_reconciliation_includes_opening_balance():
    """Avaava saldo (AS1/26) ei ole tiliotteen tapahtuma eikä saa näkyä erotuksena."""
    def row(voucher, d, debit="0", credit="0", balance="0"):
        return Paakirjavienti(account_number=1910, account_name="Pankkitili 1", date=d,
                              voucher_id=voucher, description="x", debit=Decimal(debit),
                              credit=Decimal(credit), balance=Decimal(balance))

    paakirja = [
        row("AS1/26", date(2026, 1, 1), debit="216.78", balance="216.78"),
        row("T001/26", date(2026, 1, 1), credit="16.20", balance="200.58"),
    ]
    pankki = [Pankkitapahtuma(id="CARD-1", date=date(2026, 1, 1), amount=Decimal("-16.20"),
                              currency="EUR", description="Card", account_id="100000002")]
    t = Tasmauttaja(paakirja, pankki, [])
    assert t.avaava_saldo() == Decimal("216.78")
    ledger, bank, ok = t.tarkista_pankin_juokseva_saldo()
    assert (ledger, bank, ok) == (Decimal("200.58"), Decimal("200.58"), True)
    assert t.tarkista_juoksevan_saldon_jatkuvuus() == []
