"""Pankkitilit tulevat konfiguraatiosta: muu kuin Wisen 1910 toimii samoin."""

from datetime import date
from decimal import Decimal

import bank_accounts
from logic import Tasmauttaja
from models import Paakirjavienti, Pankkitapahtuma
from vat_report import calculate_vat

HOLVI = {"bank_accounts": [
    {"ledger": "1920", "name": "Holvi", "statement_id": "79977000012349", "bank": "holvi"},
    {"ledger": "1930", "name": "Säästö", "statement_id": "555", "role": "savings"},
]}


def entry(account, voucher, amount, day=1, name="Tili"):
    return Paakirjavienti(
        account_number=account, account_name=name, date=date(2026, 3, day),
        voucher_id=voucher, description="Hetzner",
        debit=max(amount, Decimal(0)), credit=max(-amount, Decimal(0)), balance=amount,
    )


def test_reconciliation_uses_the_configured_main_account(monkeypatch):
    monkeypatch.setattr(bank_accounts, "load_from_file", lambda root: bank_accounts.load(HOLVI))
    ledger = [
        entry(1920, "AS1/26", Decimal("50.00")),
        entry(1920, "T1/26", Decimal("-20.00"), day=2),
        entry(7660, "T1/26", Decimal("20.00"), day=2, name="Atk"),
    ]
    tx = Pankkitapahtuma(id="1", date=date(2026, 3, 2), amount=Decimal("-20.00"),
                         currency="EUR", description="Hetzner", account_id="79977000012349")
    t = Tasmauttaja(ledger, [tx], [])

    assert t.pankkitili == 1920
    assert [e.voucher_id for e in t.pankki_paakirja] == ["AS1/26", "T1/26"]
    assert t.avaava_saldo() == Decimal("50.00")
    # 7660 on kulutili suoraan pankkia vastaan: sääntö 4 koskee tiliä 1920.
    assert [acc for _, acc, _ in t.tarkista_vastatilit()] == [7660]
    # Oma säästötili on aina sallittu vastatili.
    assert 1930 in t.pankkitilit


def test_reverse_charge_base_excludes_configured_bank_accounts():
    rows = [
        {"Tosite": "T1/26", "Tili": "7660 Atk", "Selite": "Hetzner", "Debet": Decimal("100.00"), "Kredit": Decimal("0.00")},
        {"Tosite": "T1/26", "Tili": "1920 Holvi", "Selite": "Hetzner", "Debet": Decimal("0.00"), "Kredit": Decimal("100.00")},
        {"Tosite": "T1/26", "Tili": "1763 ALV-saamiset", "Selite": "Hetzner", "Debet": Decimal("25.50"), "Kredit": Decimal("0.00")},
        {"Tosite": "T1/26", "Tili": "2939 ALV-velka", "Selite": "Hetzner", "Debet": Decimal("0.00"), "Kredit": Decimal("25.50")},
    ]
    config = {**HOLVI, "outgoing_rules": [{"keywords": ["Hetzner"], "account": "7660 Atk",
              "vat_type": "standard", "is_reverse_charge": True, "vat_category": "eu_service"}]}
    report = calculate_vat(rows, config)
    assert report["314"] == Decimal("100.00")
    assert report["306"] == Decimal("25.50")
