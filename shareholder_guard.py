"""Suojat osakkaan rahanostoille.

1. Ennenaikainen varojenjako: SVOP:n palautus tai osinko on mahdollinen vasta,
   kun tilinpäätös on vahvistettu (OYL 13:5). Vuonna 2025 "SVOP-purku"
   kirjattiin ennen ensimmäistä vahvistettua tilinpäätöstä, joten siitä tuli
   osakaslaina, eikä sitä huomattu.
2. Vuodenvaihde: vuoden aikana nostettu ja 31.12. maksamaton osakaslaina on
   osakkaan pääomatuloa (TVL 53 a §), ja siitä annetaan vuosi-ilmoitus 7851.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from dataclasses import dataclass
from decimal import Decimal

# Tilit, joille osakkaan nostot ja SVOP-palautukset kirjataan.
OWNER_ACCOUNTS = ("1755", "2941", "2061")
OPENING_PREFIX = "AS"
DISTRIBUTION_WORDS = (
    "svop-purk",
    "svopin purk",
    "svop purk",
    "svop-palautus",
    "svop palautus",
    "svopin palautus",
    "pääomanpalautus",
    "varojenjako",
    "varojen jako",
    "osinko",
    "osingonjako",
)


@dataclass(frozen=True)
class PrematureDistribution:
    day: dt.date
    voucher: str
    description: str
    amount: Decimal


def confirmed_dates(config: dict | None) -> list[dt.date]:
    """Tilinpäätösten vahvistamispäivät configin kohdasta tilinpaatokset_vahvistettu."""
    out = []
    for value in ((config or {}).get("tilinpaatokset_vahvistettu") or {}).values():
        try:
            out.append(dt.date.fromisoformat(str(value)))
        except ValueError:
            continue
    return sorted(out)


def _parse_day(text: str) -> dt.date | None:
    for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(str(text), fmt).date()
        except ValueError:
            continue
    return None


def _num(value) -> Decimal:
    return Decimal(str(value or 0))


def premature_distributions(rows, confirmed: list[dt.date]) -> list[PrematureDistribution]:
    """Varojenjaolta näyttävät viennit ennen ensimmäistä vahvistettua tilinpäätöstä.

    rows: (pvm, tosite, tili, selite, debet, kredit). Mukaan otetaan vain osakkaan
    tilit ja SVOP, jotta pankkitilin vastavienti ei tuplaa osumaa. Lisäksi
    jokainen SVOP:n (2061) debet-vienti on palautus, selitteestä riippumatta.
    """
    first = confirmed[0] if confirmed else None
    found: dict[str, PrematureDistribution] = {}
    for pvm, voucher, account, description, debit, credit in rows:
        account = str(account or "")
        if not account.startswith(OWNER_ACCOUNTS) or str(voucher).startswith(OPENING_PREFIX):
            continue
        day = _parse_day(pvm)
        if day is None or (first is not None and day >= first):
            continue
        text = str(description or "").lower()
        svop_debit = account.startswith("2061") and _num(debit) > 0
        if not (svop_debit or any(w in text for w in DISTRIBUTION_WORDS)):
            continue
        amount = _num(debit) - _num(credit)
        if voucher in found:
            continue
        found[voucher] = PrematureDistribution(day, str(voucher), str(description or ""), abs(amount))
    return sorted(found.values(), key=lambda p: (p.day, p.voucher))


def owner_debt(rows) -> tuple[Decimal, Decimal]:
    """(alkusaldo, nykyinen) osakkaan velka yhtiölle: 1755 + tilin 2941 ylinosto.

    rows: (pvm, tosite, tili, selite, debet, kredit).
    """

    def owed(only_opening: bool) -> Decimal:
        receivable = payable = Decimal(0)
        for _pvm, voucher, account, _desc, debit, credit in rows:
            if only_opening and not str(voucher).startswith(OPENING_PREFIX):
                continue
            account = str(account or "")
            if account.startswith("1755"):
                receivable += _num(debit) - _num(credit)
            elif account.startswith("2941"):
                payable += _num(credit) - _num(debit)
        return receivable + max(-payable, Decimal(0))

    return owed(True), owed(False)


def new_loans(rows) -> Decimal:
    """Tänä vuonna syntynyt osakaslaina: tilin 1755 uudet debet-viennit + tilin 2941 ylinosto.

    Vanhan lainan takaisinmaksu (esim. SVOP-kuittaus) ei kuittaa uusia nostoja,
    koska laina verotetaan nostovuoden mukaan.
    """
    drawn = Decimal(0)
    payable = Decimal(0)
    for _pvm, voucher, account, _desc, debit, credit in rows:
        account = str(account or "")
        if account.startswith("1755") and not str(voucher).startswith(OPENING_PREFIX):
            drawn += _num(debit)
        elif account.startswith("2941"):
            payable += _num(credit) - _num(debit)
    return drawn + max(-payable, Decimal(0))


def year_end_warning(new: Decimal, opening: Decimal, current: Decimal, year, today: dt.date) -> str | None:
    """Joulukuussa: vuoden aikana syntynyt osakaslaina. Tammi-helmikuussa: 7851-muistutus."""
    year = int(year)
    if today.year == year and today.month == 12 and new > 0:
        return (
            f"Osakaslainaa nostettu tänä vuonna {new:.2f} €. Maksa yhtiölle ennen 31.12. "
            "tai se on pääomatuloasi (TVL 53 a §) ja yhtiö antaa vuosi-ilmoituksen 7851."
        )
    if today.year == year + 1 and today.month <= 2 and (new > 0 or current < opening):
        return (
            f"Vuosi-ilmoitus 7851 vuodelta {year} viimeistään 24.2.: "
            f"nostetut ja takaisin maksetut osakaslainat (velka 31.12. {current:.2f} €)."
        )
    return None


def warnings(rows, year, config: dict | None, today: dt.date | None = None) -> list[str]:
    """Etusivun ja rebuildin varoitukset tekstinä, ilman markupia.

    rows: vuoden viennit muodossa (pvm, tosite, tili, selite, debet, kredit).
    """
    today = today or dt.date.today()
    rows = list(rows)
    out = []
    confirmed = confirmed_dates(config)
    for p in premature_distributions(rows, confirmed):
        when = f"ennen tilinpäätöksen vahvistamista {confirmed[0]:%d.%m.%Y}" if confirmed else (
            "eikä yhtään tilinpäätöstä ole merkitty vahvistetuksi (tilinpaatokset_vahvistettu)"
        )
        out.append(
            f"{p.voucher} {p.day:%d.%m.%Y} \"{p.description}\" {p.amount:.2f} €: varojenjako {when} "
            "ei ole mahdollinen (OYL 13:5). Nosto on osakaslainaa."
        )
    opening, current = owner_debt(rows)
    msg = year_end_warning(new_loans(rows), opening, current, year, today)
    if msg:
        out.append(msg)
    return out


def db_rows(conn: sqlite3.Connection, year) -> list[tuple]:
    return conn.execute(
        "SELECT pvm, tosite, tili, selite, debet, kredit FROM journal_entries WHERE year = ? ORDER BY id",
        (str(year),),
    ).fetchall()


def journal_rows(journal) -> list[tuple]:
    """rebuild_accountingin final_journal-dictit samaan muotoon."""

    def amount(value):
        try:
            return Decimal(str(value or 0).replace(",", ".").replace("\u00a0", "").replace(" ", ""))
        except ArithmeticError:
            return Decimal(0)

    return [
        (r.get("Pvm"), r.get("Tosite"), r.get("Tili"), r.get("Selite"), amount(r.get("Debet")), amount(r.get("Kredit")))
        for r in journal
    ]
