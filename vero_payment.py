"""Oma-aloitteisten ja muiden yleisviitteellä maksettavien verojen maksuluonnos.

Verohallinnon marraskuun 2025 viiteuudistuksesta alkaen osakeyhtiö maksaa
oma-aloitteiset verot (ALV, ennakonpidätys, työnantajan sairausvakuutusmaksu)
ja yhteisön tuloveron yhdellä yrityskohtaisella yleisviitteellä. OmaVero
käyttää tilillä olevan hyvityksen (käyttämättömät maksut) eräpäiväjärjestyksessä
vanhimmasta erästä alkaen.

Oletuksena maksetaan ensimmäiselle eräpäivälle, jolle jää hyvitysten jälkeen
maksettavaa, kaikki siihen päivään mennessä erääntyvät erät yhteensä:

1. OmaVeron saldoerittelyn (vero_sync) jo tiedossa olevat erät ja erääntynyt saldo,
2. tulorekisterin palkkojen ennakonpidätys ja sotu (payroll_taxes), siltä osin
   kuin ne eivät vielä näy OmaVeron saldoerittelyssä,
3. päättyneiden ALV-kausien maksamaton ALV pääkirjasta, jos kausi ei vielä näy
   OmaVerossa (keskeneräisen kauden arviota ei makseta etukäteen),
vähennettynä OmaVerossa jo olevilla käyttämättömillä maksuilla.
"""

from __future__ import annotations

import datetime as dt
import json
import os
from dataclasses import dataclass
from decimal import Decimal

import cashflow
import fi_validate
from dashboard import tax_position

RECIPIENT = "Verohallinto"
ZERO = Decimal("0.00")
CENT = Decimal("0.01")

TAX_LABELS = {
    "VAT": "Arvonlisävero",
    "WTH": "Ennakonpidätys",
    "SOC": "Työnantajan sairausvakuutusmaksu",
    "CIT": "Yhteisön tulovero",
    "XCR": "Muut oma-aloitteiset verot",
}


@dataclass(frozen=True)
class Item:
    due: dt.date
    label: str
    amount: Decimal
    source: str  # "omavero" | "palkka" | "kirjanpito"


@dataclass(frozen=True)
class Plan:
    due_date: dt.date
    items: list[Item]
    gross: Decimal
    unused_credit: Decimal
    amount: Decimal

    @property
    def invoice_number(self) -> str:
        """Wisen idempotenssiavaimen erottaja: eri eräpäivä saa eri siirron."""
        return f"VERO-{self.due_date.isoformat()}"


def _dec(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(CENT)


def _date(value) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def _eur(value: Decimal) -> str:
    return f"{value:,.2f} €".replace(",", "\u202f").replace(".", ",")


def format_iban(iban: str) -> str:
    s = fi_validate.normalise(iban)
    return " ".join(s[i : i + 4] for i in range(0, len(s), 4))


def format_reference(reference: str) -> str:
    s = fi_validate.normalise(reference)
    return " ".join(s[i : i + 4] for i in range(0, len(s), 4))


def resolve_account(config: dict | None, root: str) -> tuple[str, str]:
    """Verohallinnon (IBAN, RF-viite) asetuksista tai aiemmasta verkkolaskusta."""
    section = (config or {}).get("verohallinto") if isinstance(config, dict) else None
    iban = (section or {}).get("iban") or ""
    ref = (section or {}).get("reference") or ""

    if not iban or not ref:
        found = _discover_from_einvoices(root)
        if found:
            iban = iban or found[0]
            ref = ref or found[1]

    norm_iban = fi_validate.normalise(iban)
    norm_ref = fi_validate.normalise(ref)
    if not norm_iban or not fi_validate.is_valid_iban(norm_iban):
        raise ValueError(f"Verohallinnon IBAN puuttuu tai on virheellinen ({iban!r}).")
    if not norm_ref or not fi_validate.is_valid_reference(norm_ref):
        raise ValueError(f"Verohallinnon viitenumero puuttuu tai on virheellinen ({ref!r}).")
    return norm_iban, norm_ref


def load_config_account(root: str) -> tuple[str, str]:
    path = os.path.join(root, "rebuild_config.json")
    try:
        with open(path, encoding="utf-8") as f:
            config = json.load(f) or {}
    except (OSError, ValueError):
        config = {}
    return resolve_account(config, root)


def _discover_from_einvoices(root: str) -> tuple[str, str] | None:
    from finvoice_parser import parse_finvoice

    if not root or not os.path.isdir(root):
        return None
    years = sorted((d for d in os.listdir(root) if d.isdigit()), reverse=True)
    for y in years:
        v_dir = os.path.join(root, y, "tositteet", "verkkolaskut")
        if not os.path.isdir(v_dir):
            continue
        for name in sorted(os.listdir(v_dir), reverse=True):
            if not name.lower().endswith(".xml") or "verohallinto" not in name.lower():
                continue
            try:
                with open(os.path.join(v_dir, name), "rb") as f:
                    inv = parse_finvoice(f.read())
            except (OSError, ValueError):
                continue
            if fi_validate.is_valid_iban(inv.iban or "") and fi_validate.is_valid_reference(inv.reference_number or ""):
                return fi_validate.normalise(inv.iban), fi_validate.normalise(inv.reference_number)
    return None


def pending_draft(drafts, reference: str) -> dict | None:
    """Avoin Wise-maksuluonnos Verohallinnon viitteellä, jos sellainen odottaa."""
    target = fi_validate.normalise(reference)
    if not target:
        return None
    for d in drafts or []:
        if fi_validate.normalise(d.get("reference") or "") == target:
            return d
    return None


def _omavero_has_payroll(upcoming: list[dict], year: int, month: int, tax_type: str, pay_due: dt.date) -> bool:
    ym = f"{year:04d}-{month:02d}"
    due_ym = f"{pay_due.year:04d}-{pay_due.month:02d}"
    for u in upcoming:
        if u.get("tax_type") != tax_type or _dec(u.get("amount")) <= ZERO:
            continue
        period = str(u.get("period") or "")
        if period:
            if period[:7] == ym:
                return True
        elif str(u.get("due") or "")[:7] == due_ym:
            return True
    return False


def _closed_vat_items(
    entries: list,
    today: dt.date,
    configured_period: str | None,
    upcoming: list[dict],
) -> list[Item]:
    if not entries:
        return []
    pos = tax_position(entries)
    remaining_payable = pos["payable"] - pos["payroll"]
    if remaining_payable <= ZERO:
        return []

    turnover = ZERO
    for e in entries:
        num = int(getattr(e, "account_number", 0) or 0)
        if 3000 <= num < 4000:
            turnover += Decimal(getattr(e, "credit", 0) or 0) - Decimal(getattr(e, "debit", 0) or 0)
    period = (
        configured_period
        if configured_period in cashflow.VAT_PERIODS
        else cashflow.vat_period_for_turnover(turnover)
    )

    vat_by_period: dict[tuple[dt.date, dt.date], Decimal] = {}
    for e in entries:
        num = int(getattr(e, "account_number", 0) or 0)
        if num not in (2939, 1763) or str(getattr(e, "voucher_id", "")).upper().startswith("AS"):
            continue
        bounds = cashflow.vat_period_bounds(period, e.date)
        net = Decimal(getattr(e, "credit", 0) or 0) - Decimal(getattr(e, "debit", 0) or 0)
        vat_by_period[bounds] = vat_by_period.get(bounds, ZERO) + net

    api_vat_periods = {str(u.get("period") or "")[:10] for u in upcoming if u.get("tax_type") == "VAT"}
    api_vat_dues = {str(u.get("due") or "")[:10] for u in upcoming if u.get("tax_type") == "VAT"}

    out: list[Item] = []
    for (start, end), raw in sorted(vat_by_period.items()):
        # Keskeneräisen verokauden ALV-arviota ei makseta etukäteen.
        if end >= today or raw <= ZERO:
            continue
        due = cashflow.vat_due_date(period, end)
        if end.isoformat() in api_vat_periods or due.isoformat() in api_vat_dues:
            continue
        amt = min(raw, remaining_payable).quantize(CENT)
        if amt <= ZERO:
            continue
        remaining_payable -= amt
        label = (
            f"ALV {start:%m/%Y}"
            if period == "kuukausi"
            else f"ALV {(start.month - 1) // 3 + 1}/{start.year}"
            if period == "neljannes"
            else f"ALV {start.year}"
        )
        out.append(Item(due=due, label=label, amount=amt, source="kirjanpito"))
    return out


def plan(
    today: dt.date,
    vero_status: dict | None = None,
    payroll_months: list | None = None,
    entries: list | None = None,
    configured_vat_period: str | None = None,
) -> Plan | None:
    """Seuraava eräpäivä, jolle jää käyttämättömien maksujen jälkeen maksettavaa."""
    st = vero_status if isinstance(vero_status, dict) else {}
    upcoming = [u for u in (st.get("upcoming") or []) if isinstance(u, dict)]
    unused = max(_dec(st.get("unused_payments")), ZERO)

    items: list[Item] = []
    itemized_total = ZERO
    for u in upcoming:
        amt = _dec(u.get("amount"))
        if amt <= ZERO:
            continue
        itemized_total += amt
        due = _date(u.get("due")) or today
        tax_type = str(u.get("tax_type") or "")
        base = TAX_LABELS.get(tax_type, tax_type or "Vero")
        period = _date(u.get("period"))
        suffix = f" {period:%m/%Y}" if period else ""
        items.append(Item(due=due, label=f"{base}{suffix} (OmaVero)", amount=amt, source="omavero"))

    total_debt = _dec(st.get("total_debt"))
    if total_debt - itemized_total >= CENT:
        items.append(
            Item(
                due=today,
                label="Erääntynyt verovelka (OmaVero)",
                amount=total_debt - itemized_total,
                source="omavero",
            )
        )

    for m in payroll_months or []:
        if m.paid_on is not None or m.total <= ZERO:
            continue
        if m.withholding > ZERO and not _omavero_has_payroll(upcoming, m.year, m.month, "WTH", m.pay_due):
            items.append(
                Item(
                    due=m.pay_due,
                    label=f"Ennakonpidätys {m.label}",
                    amount=_dec(m.withholding),
                    source="palkka",
                )
            )
        if m.sotu > ZERO and not _omavero_has_payroll(upcoming, m.year, m.month, "SOC", m.pay_due):
            items.append(
                Item(
                    due=m.pay_due,
                    label=f"Työnantajan sairausvakuutusmaksu {m.label}",
                    amount=_dec(m.sotu),
                    source="palkka",
                )
            )

    items.extend(_closed_vat_items(entries or [], today, configured_vat_period, upcoming))
    if not items:
        return None

    items.sort(key=lambda i: (max(i.due, today), i.due, i.label))
    milestones = sorted({max(i.due, today) for i in items})
    for due in milestones:
        included = [i for i in items if max(i.due, today) <= due]
        gross = sum((i.amount for i in included), ZERO)
        net = gross - unused
        if net >= CENT:
            return Plan(
                due_date=due,
                items=included,
                gross=gross,
                unused_credit=min(unused, gross),
                amount=net.quantize(CENT),
            )
    return None


def modal_body(p: Plan, iban: str, reference: str) -> str:
    lines = [f"Eräpäivään {p.due_date:%d.%m.%Y} mennessä maksettavat verot:"]
    for it in p.items:
        lines.append(f"  {it.due:%d.%m.%Y}  {it.label:<44} {_eur(it.amount):>12}")
    if p.unused_credit > ZERO:
        lines.append(f"              {'Käyttämättömät maksut OmaVerossa':<44} {_eur(-p.unused_credit):>12}")
    lines.append(f"  {'Maksettava yhteensä':<56} {_eur(p.amount):>12}")
    lines.extend([
        "",
        f"Saaja    {RECIPIENT}",
        f"IBAN     {format_iban(iban)}",
        f"Viite    {format_reference(reference)}",
        f"Eräpäivä {p.due_date:%d.%m.%Y}",
        "",
        (
            'Wiseen luodaan siirto, jota EI makseta. Se näkyy Wisen etusivulla '
            'tehtävänä "Waiting for you to pay", ja maksat sen sieltä saldosta. '
            "Maksamaton luonnos peruuntuu noin 14 päivässä."
        ),
    ])
    return "\n".join(lines)
