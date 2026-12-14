from datetime import date
from decimal import Decimal

from logic import Tasmauttaja
from models import Paakirjavienti


def test_tarkista_vastatilit_mt_t_warning():
    # T-tosite, vastatili 3000 -> pitäisi antaa virhe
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
            account_number=3000,
            account_name="Myynti",
            date=date(2025, 1, 1),
            voucher_id="T1/25",
            description="C",
            credit=Decimal("100.00"),
            balance=Decimal(0),
        ),
    ]
    tasmauttaja = Tasmauttaja(paakirja, [], [])
    virheet = tasmauttaja.tarkista_vastatilit()
    assert len(virheet) == 1


def test_tarkista_vastatilit_hy_ok():
    # HY-tosite (jossain päin Kitsasta voi tulla muilla koodeilla, mutta oletetaan että ei ole T/MT)
    # Tässä esimerkissä käytetään prefixiä "KL" jota löytyi datasta
    paakirja = [
        Paakirjavienti(
            account_number=1910,
            account_name="Pankki",
            date=date(2025, 1, 1),
            voucher_id="KL1/25",
            description="D",
            debit=Decimal("100.00"),
            balance=Decimal("100.00"),
        ),
        Paakirjavienti(
            account_number=3000,
            account_name="Myynti",
            date=date(2025, 1, 1),
            voucher_id="KL1/25",
            description="C",
            credit=Decimal("100.00"),
            balance=Decimal(0),
        ),
    ]
    tasmauttaja = Tasmauttaja(paakirja, [], [])
    virheet = tasmauttaja.tarkista_vastatilit()
    # Pitäisi olla 0, koska ei ole T/MT
    assert len(virheet) == 0


def test_tarkista_vastatilit_t_saamiset_ok():
    # T-tosite, vastatili 1701 -> ok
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
            account_number=1701,
            account_name="Myyntisaamiset",
            date=date(2025, 1, 1),
            voucher_id="T1/25",
            description="C",
            credit=Decimal("100.00"),
            balance=Decimal(0),
        ),
    ]
    tasmauttaja = Tasmauttaja(paakirja, [], [])
    virheet = tasmauttaja.tarkista_vastatilit()
    assert len(virheet) == 0
