"""Pankkitilit: mistä tiliotteet tulevat ja mille kirjanpitotilille ne kirjataan.

Yksi luettelo, jota nouto (enable_banking_wise), jälleenrakennus ja
täsmäytys lukevat. Ennen tätä neljä Wise-tiliä oli kovakoodattu
rebuild_accounting.py:hyn ja logic.py:hyn erikseen, eikä uutta pankkia
voinut lisätä koskematta koodiin.

rebuild_config.json:

    "bank_accounts": [
      {"ledger": "1910", "name": "Pankkitili 1", "statement_id": "100000002",
       "role": "checking", "voucher_prefix": "T", "bank": "wise"},
      {"ledger": "1920", "name": "Pankkitili 2", "statement_id": "79977000012349",
       "role": "checking", "voucher_prefix": "HO", "bank": "holvi",
       "iban": "FI9579977000012349"}
    ]

ROOLIT

- checking: käyttötili. Tapahtumat sovitetaan alkuperäiseen päiväkirjaan,
  osto- ja myyntilaskuihin ja sääntöihin.
- savings: säästötili / Wisen jar. Siirrot päätililtä ohitetaan (ne kirjaa
  käyttötili), korot kirjataan.
- fx: valuuttatili. Summat muunnetaan euroiksi EKP:n kurssilla.

statement_id on tiliotetiedoston nimen tunnus (statement_<id>_<VAL>_...).
Wisellä se on saldon numero; muilla pankeilla IBANin numero-osa
(statement_key), koska tiedostonimen tunnus on aina numeroita.
"""

from dataclasses import dataclass

ROLES = ("checking", "savings", "fx")

DEFAULT_ACCOUNTS = [
    {"ledger": "1910", "name": "Pankkitili 1", "statement_id": "100000002",
     "role": "checking", "voucher_prefix": "T", "bank": "wise",
     "label": "Checking Account (EUR)"},
    {"ledger": "1911", "name": "ALV-tili", "statement_id": "100000004",
     "role": "savings", "voucher_prefix": "ALV", "bank": "wise",
     "label": "ALV Savings Account (EUR)"},
    {"ledger": "1912", "name": "Bonustili", "statement_id": "100000003",
     "role": "savings", "voucher_prefix": "BON", "bank": "wise",
     "label": "Bonus Account (EUR)"},
    {"ledger": "1984", "name": "Valuuttatili", "statement_id": "100000001",
     "role": "fx", "voucher_prefix": "USD", "bank": "wise", "currency": "USD",
     "label": "USD Account (USD)"},
]

# Rahansiirrot omien pankkitilien välillä kulkevat tämän kautta: kumpikin
# pankki kirjaa oman puolensa, ja tili nollautuu kun molemmat ovat mukana.
DEFAULT_TRANSIT_ACCOUNT = "1995 Rahansiirrot matkalla"


@dataclass(frozen=True)
class BankAccount:
    ledger: str
    name: str
    statement_id: str
    role: str = "checking"
    voucher_prefix: str = ""
    bank: str = ""
    currency: str = "EUR"
    iban: str = ""
    label: str = ""
    # Säästötilin tavoitesaldo: "alv" = kertynyt ALV-velka,
    # "kustannuspaikka" = kustannuspaikan (cost_center) kertynyt tulos.
    sync: str = ""
    cost_center: str = ""

    @property
    def ledger_label(self) -> str:
        """Tili kirjausriviä varten, esim. "1910 Pankkitili 1"."""
        return f"{self.ledger} {self.name}"

    @property
    def display(self) -> str:
        return self.label or f"{self.name} ({self.currency})"


def _parse(raw: dict) -> BankAccount:
    ledger = str(raw.get("ledger") or "").strip()
    statement_id = str(raw.get("statement_id") or "").strip()
    role = str(raw.get("role") or "checking").strip()
    if not ledger.isdigit():
        raise ValueError(f"bank_accounts: kirjanpitotili puuttuu tai ei ole numero: {raw!r}")
    if not statement_id.isdigit():
        raise ValueError(f"bank_accounts: statement_id puuttuu tai ei ole numero: {raw!r}")
    if role not in ROLES:
        raise ValueError(f"bank_accounts: tuntematon rooli {role!r} (sallitut: {', '.join(ROLES)})")
    return BankAccount(
        ledger=ledger,
        name=str(raw.get("name") or ledger),
        statement_id=statement_id,
        role=role,
        voucher_prefix=str(raw.get("voucher_prefix") or f"P{ledger}-"),
        bank=str(raw.get("bank") or "").lower(),
        currency=str(raw.get("currency") or "EUR").upper(),
        iban=str(raw.get("iban") or "").replace(" ", "").upper(),
        label=str(raw.get("label") or ""),
        sync=str(raw.get("sync") or "").lower(),
        cost_center=str(raw.get("cost_center") or ""),
    )


def load(config: dict | None) -> list[BankAccount]:
    """Pankkitilit asetuksista, tai oletukset jos niitä ei ole annettu."""
    raw = (config or {}).get("bank_accounts") or DEFAULT_ACCOUNTS
    accounts = [_parse(r) for r in raw]
    seen_ledger, seen_id = set(), set()
    for a in accounts:
        if a.ledger in seen_ledger:
            raise ValueError(f"bank_accounts: tili {a.ledger} on kahdesti")
        if a.statement_id in seen_id:
            raise ValueError(f"bank_accounts: statement_id {a.statement_id} on kahdesti")
        seen_ledger.add(a.ledger)
        seen_id.add(a.statement_id)
    return accounts


def primary(accounts: list[BankAccount]) -> BankAccount:
    """Pääkäyttötili: ensimmäinen checking-tili, tai ensimmäinen tili."""
    return next((a for a in accounts if a.role == "checking"), accounts[0])


def ledger_numbers(accounts: list[BankAccount], role: str | None = None) -> set[int]:
    """Pankkitilien kirjanpitotilit kokonaislukuina, valinnaisesti roolin mukaan."""
    return {int(a.ledger) for a in accounts if role is None or a.role == role}


def load_from_file(root_dir: str) -> list[BankAccount]:
    """rebuild_config.json:n pankkitilit; oletukset jos tiedostoa ei ole."""
    import json
    import os

    path = os.path.join(root_dir, "rebuild_config.json")
    if not os.path.exists(path):
        return load(None)
    with open(path, encoding="utf-8") as f:
        return load(json.load(f))


def transit_account(config: dict | None) -> str:
    return str((config or {}).get("transit_account") or DEFAULT_TRANSIT_ACCOUNT)


def statement_key(iban: str) -> str:
    """Tiliotetunnus IBANista: numero-osa ilman maatunnusta ja tarkistetta.

    FI95 7997 7000 0123 49 -> 79977000012349. Numeroita, koska tiedoston
    nimen tunnus luetaan muodossa statement_(\\d+)_.
    """
    clean = (iban or "").replace(" ", "").upper()
    digits = "".join(c for c in clean[4:] if c.isdigit())
    return digits
