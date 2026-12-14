"""Säästötilien (Wisen jarien) tavoitesaldot kirjanpidosta.

Jariin pannaan sivuun rahaa, jolla on kirjanpidossa vastine: ALV-tilille
kertynyt arvonlisävero, kustannuspaikan tilille (esim. Podcast) sen
kertynyt tulos. Raha on käytettävissä, jos kassa vaatii, joten ero ei ole
virhe vaan muistutus: paljonko siirtää jariin tai jarista.

Tavoite määritellään rebuild_config.json:n bank_accounts-rivillä:
"sync": "alv" tai "sync": "kustannuspaikka" + "cost_center": "<nimi>".
"""

import csv
import os
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

TOLERANCE = Decimal("1.00")


def _dec(value) -> Decimal:
    s = str(value or "").replace("\xa0", "").replace(" ", "").replace(",", ".")
    try:
        return Decimal(s) if s else Decimal(0)
    except InvalidOperation:
        return Decimal(0)


def cost_center_result(root_dir: str, name: str, up_to_year: int) -> tuple[Decimal, int]:
    """Kustannuspaikan kertynyt tulos kaikilta tilikausilta vuoteen asti.

    Tulos = tuloslaskelmatilien (3000-9899) kredit - debet riveiltä, joiden
    Kustannuspaikka on name. Tuloverot (99xx) eivät kuulu kustannuspaikalle.
    Palauttaa (tulos, rivien määrä); rivimäärä 0 kertoo, ettei kohdistuksia ole.
    """
    total, rows = Decimal(0), 0
    if not os.path.isdir(root_dir):
        return total, rows
    for entry in sorted(os.listdir(root_dir)):
        if not (entry.isdigit() and len(entry) == 4 and int(entry) <= up_to_year):
            continue
        path = os.path.join(root_dir, entry, "päiväkirja_cleaned.csv")
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8") as f:
            for r in csv.DictReader(f, delimiter=";"):
                if (r.get("Kustannuspaikka") or "").strip() != name:
                    continue
                try:
                    num = int(str(r.get("Tili", "")).split()[0])
                except (ValueError, IndexError):
                    continue
                if 3000 <= num < 9900:
                    total += _dec(r.get("Kredit €")) - _dec(r.get("Debet €"))
                    rows += 1
    return total, rows


@dataclass
class JarStatus:
    name: str
    ledger: str
    balance: Decimal
    target: Decimal | None  # None: tavoitetta ei voi laskea (ei kohdistuksia)
    basis: str  # mistä tavoite tulee, ihmiselle
    bank_balance: Decimal | None = None  # pankin oma saldo (Wise API), jos tiedossa
    bank_seen: datetime | None = None
    bank_diff: Decimal | None = None  # pankki - kirjanpito samana hetkenä

    @property
    def difference(self) -> Decimal | None:
        """Positiivinen: jariin pitäisi siirtää lisää. Negatiivinen: jarissa on ylimääräistä."""
        return None if self.target is None else self.target - self.balance

    @property
    def in_sync(self) -> bool:
        return self.difference is not None and abs(self.difference) <= TOLERANCE


def bank_vs_ledger(bank_amount: Decimal, seen_at: datetime, dated: list[tuple[date, Decimal]]) -> Decimal:
    """Pankin saldo miinus kirjanpidon saldo pankin hakuhetkellä.

    Kirjanpidossa on vain päivämäärä, joten hakupäivän tapahtumat voivat
    olla saldossa tai eivät. Valitaan pienempi ero: kumpi tahansa voi olla
    oikea, ja suurempi syntyisi vain ajoituksesta.

    Ero on aito, kun pankissa on rahaa, jota tiliote ei näytä, esim. Wise
    Interest -rahaston tuotto (kirjataan KO-tositteella 1911 / 9220).
    """
    day = seen_at.date()
    before = sum((a for d, a in dated if d < day), Decimal(0))
    incl = before + sum((a for d, a in dated if d == day), Decimal(0))
    return min((bank_amount - before, bank_amount - incl), key=abs)


def jar_statuses(registry, balances: dict, vat_payable: Decimal, root_dir: str, year: int,
                 bank: dict | None = None, dated: dict | None = None) -> list[JarStatus]:
    """bank: {ledger: (saldo, haettu)}, dated: {ledger: [(pvm, muutos)]} vertailuun."""
    out = []
    for a in registry:
        if a.role != "savings" or not a.sync:
            continue
        balance = balances.get(a.ledger, Decimal(0))
        if a.sync == "alv":
            out.append(JarStatus(a.name, a.ledger, balance, max(vat_payable, Decimal(0)), "kertynyt ALV-velka"))
        elif a.sync == "kustannuspaikka" and a.cost_center:
            result, rows = cost_center_result(root_dir, a.cost_center, year)
            target = max(result, Decimal(0)) if rows else None
            basis = f"kustannuspaikan {a.cost_center} tulos" if rows else (
                f"kustannuspaikalle {a.cost_center} ei ole kohdistettu kirjauksia"
            )
            out.append(JarStatus(a.name, a.ledger, balance, target, basis))
    for st in out:
        if bank and st.ledger in bank and dated is not None:
            amount, seen = bank[st.ledger]
            st.bank_balance, st.bank_seen = amount, seen
            st.bank_diff = bank_vs_ledger(amount, seen, dated.get(st.ledger, []))
    return out
