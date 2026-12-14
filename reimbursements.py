"""Kulukorvaukset: omalla kortilla maksetut kuitit yhtenä eränä.

Kuitti kirjataan kirjausikkunassa vastatilille 2941 (Velat osakkaille,
"oma kortti"), jolloin yhtiö on velkaa osakkaalle. Erä maksaa tämän velan:

1. ensin kuittaamalla osakaslainaa (1755) vastaan velkakirjan 5 §:n mukaan
   (D 2941 / K 1755). Rahaa ei liiku, ja kuittaus on lainan takaisinmaksu,
   jonka osakas saa vähentää pääomatuloistaan (TVL 54 c §). Yhtiö ilmoittaa
   sen vuosi-ilmoituksella 7851 (suorituslaji 2).
2. loput maksuluonnoksena Wiseen osakkaan omalle tilille.

Maksettava on tilin 2941 kredit-saldo eikä kuittien summa. Jos osakas on
yhtiölle velkaa samalla tilillä (ylinosto), kuitit kuittaavat ensin sen, ja
kuittien summan maksaminen loisi uuden osakaslainan.

Erään kuuluvat kuitit ovat ne, jotka on kirjattu sen jälkeen, kun 2941:n
saldo oli viimeksi nolla tai osakkaan hyväksi. Silloin yhtiö ei ollut
velkaa mitään, joten sitä myöhemmät kuitit ovat maksamatta.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import uuid
from dataclasses import dataclass, field
from decimal import Decimal

OWNER_PAYABLE = "2941 Velat osakkaille"
OWNER_LOAN = "1755 Saamiset osakkailta ja omaisilta"
ZERO = Decimal("0.00")


def _num(entry) -> int:
    return int(getattr(entry, "account_number", 0) or 0)


def _voucher(entry) -> str:
    return str(getattr(entry, "voucher_id", "") or "")


def _is_bank(voucher: str) -> bool:
    # Tiliotteelta syntyneet: T123/26 (myös ALV-purkin siirrot). TR = palkkaverojen veloitus.
    return (voucher.startswith("T") and not voucher.startswith("TR")) or voucher.startswith("ALV")


@dataclass
class Receipt:
    voucher: str
    day: dt.date
    description: str
    amount: Decimal


@dataclass
class Plan:
    owed: Decimal  # yhtiö velkaa osakkaalle (2941 kredit-saldo, >= 0)
    loan: Decimal  # osakkaan laina yhtiöltä (1755 debet-saldo, >= 0)
    offset: Decimal
    cash: Decimal
    receipts: list[Receipt] = field(default_factory=list)
    owner_debt_2941: Decimal = ZERO  # osakas velkaa samalla tilillä (ylinosto)

    @property
    def receipts_total(self) -> Decimal:
        return sum((r.amount for r in self.receipts), ZERO)


def _receipt_vouchers(entries) -> dict[str, list]:
    """Tositteet, jotka hyvittävät 2941:tä kuluja vastaan (kuitit, km-korvaukset).

    Pois: pankkitositteet, avaavat saldot, palkat (5000-6999), kuittaukset
    (1755) ja SVOP (2061).
    """
    by_voucher: dict[str, list] = {}
    for e in entries or []:
        by_voucher.setdefault(_voucher(e), []).append(e)
    out = {}
    for voucher, rows in by_voucher.items():
        if not voucher or _is_bank(voucher) or voucher.upper().startswith("AS"):
            continue
        credit = sum((Decimal(r.credit or 0) for r in rows if _num(r) == 2941), ZERO)
        if credit <= 0:
            continue
        debits = {_num(r) for r in rows if Decimal(r.debit or 0) > 0}
        if any(5000 <= a < 7000 or a in (1755, 2061) for a in debits):
            continue
        out[voucher] = rows
    return out


def plan(entries) -> Plan:
    entries = list(entries or [])
    owner = [e for e in entries if _num(e) == 2941]
    balance = sum((Decimal(e.credit or 0) - Decimal(e.debit or 0) for e in owner), ZERO)
    loan = sum((Decimal(e.debit or 0) - Decimal(e.credit or 0) for e in entries if _num(e) == 1755), ZERO)

    # Viimeinen päivä, jonka lopussa yhtiö ei ollut velkaa osakkaalle.
    daily: dict[dt.date, Decimal] = {}
    for e in owner:
        daily[e.date] = daily.get(e.date, ZERO) + Decimal(e.credit or 0) - Decimal(e.debit or 0)
    running, settled = ZERO, None
    for day in sorted(daily):
        running += daily[day]
        if running <= 0:
            settled = day

    receipts = []
    for voucher, rows in _receipt_vouchers(entries).items():
        day = rows[0].date
        if settled is not None and day <= settled:
            continue
        amount = sum((Decimal(r.credit or 0) for r in rows if _num(r) == 2941), ZERO)
        text = next((r.description for r in rows if _num(r) == 2941), rows[0].description)
        receipts.append(Receipt(voucher, day, text, amount))
    receipts.sort(key=lambda r: (r.day, r.voucher))

    owed = max(balance, ZERO)
    loan = max(loan, ZERO)
    offset = min(owed, loan)
    return Plan(owed=owed, loan=loan, offset=offset, cash=owed - offset, receipts=receipts,
                owner_debt_2941=max(-balance, ZERO))


def _eur(value: Decimal) -> str:
    return f"{value:,.2f} €".replace(",", " ").replace(".", ",")


def summary_lines(p: Plan) -> list[tuple[str, str]]:
    """(väri, teksti) Etusivulle. Tyhjä, kun yhtiö ei ole velkaa osakkaalle.

    Kuitti, joka vain pienensi osakkaan omaa velkaa tilillä 2941, on jo
    kuitattu sillä eikä näy maksamattomana.
    """
    if not p.receipts and p.owed <= 0:
        return []
    out = []
    if p.receipts:
        first, last = p.receipts[0].day, p.receipts[-1].day
        text = (f"Kuitteja maksamatta {len(p.receipts)} kpl, {_eur(p.receipts_total)} "
                f"({first:%d.%m.}–{last:%d.%m.%Y})")
        out.append(("", text))
    parts = []
    if p.offset:
        parts.append(f"kuitataan osakaslainaa vastaan {_eur(p.offset)}")
    if p.cash:
        parts.append(f"maksetaan tilillesi {_eur(p.cash)}")
    out.append(("yellow", f"Yhtiö on velkaa sinulle {_eur(p.owed)}: " + ", ".join(parts) + "  [b]"))
    return out


def offset_rows(p: Plan, tosite: str, day: dt.date) -> list[dict]:
    """D 2941 / K 1755: kulukorvausten kuittaus osakaslainaa vastaan."""
    vouchers = ", ".join(r.voucher for r in p.receipts) or "-"
    text = (f"Kulukorvausten kuittaus osakaslainaa vastaan (velkakirja 5 §), "
            f"kuitit {vouchers}")
    pvm = day.strftime("%d.%m.%Y")
    return [
        {"Pvm": pvm, "Tosite": tosite, "Tili": OWNER_PAYABLE, "Selite": text, "Debet €": p.offset, "Kredit €": ZERO},
        {"Pvm": pvm, "Tosite": tosite, "Tili": OWNER_LOAN, "Selite": text, "Debet €": ZERO, "Kredit €": p.offset},
    ]


def batch_dir(root: str, year) -> str:
    return os.path.join(root, str(year), "kulukorvaukset")


def transaction_id(day: dt.date, cash: Decimal, stamp: str) -> str:
    """Wisen idempotenssiavain erälle: sama erä ei synny kahdesti, uusi erä saa uuden."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"urn:kirjanpito:kulukorvaus:{day}:{cash:.2f}:{stamp}"))


def save_batch(root: str, year, record: dict) -> str:
    from paths import atomic_write

    directory = batch_dir(root, year)
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, "erat.json")
    try:
        with open(path, encoding="utf-8") as f:
            batches = json.load(f)
    except (OSError, ValueError):
        batches = []
    batches.append(record)
    atomic_write(path, json.dumps(batches, ensure_ascii=False, indent=2, default=str))
    return path


def statement_pdf(path: str, p: Plan, day: dt.date, offset_voucher: str | None,
                  transfer_id, company: str, owner: str) -> str:
    """Kulukorvauslaskelma tositteeksi: kuitit, kuittaus ja maksu."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import (
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    styles = getSampleStyleSheet()
    doc = SimpleDocTemplate(path, pagesize=A4, title="Kulukorvauslaskelma")
    rows = [["Tosite", "Päivä", "Selite", "Summa"]]
    for r in p.receipts:
        rows.append([r.voucher, f"{r.day:%d.%m.%Y}", Paragraph(r.description, styles["BodyText"]), _eur(r.amount)])
    rows.append(["", "", "Kuitit yhteensä", _eur(p.receipts_total)])
    if p.receipts_total != p.owed:
        rows.append(["", "", "Erotus: aiemmat tapahtumat tilillä 2941", _eur(p.owed - p.receipts_total)])
    rows.append(["", "", "Yhtiö velkaa osakkaalle (2941)", _eur(p.owed)])
    table = Table(rows, colWidths=[55, 65, 290, 75])
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.black),
        ("ALIGN", (3, 0), (3, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    story = [
        Paragraph(f"Kulukorvauslaskelma {day:%d.%m.%Y}", styles["Title"]),
        Paragraph(f"{company} – {owner}", styles["Normal"]),
        Spacer(1, 12),
        table,
        Spacer(1, 12),
        Paragraph(
            f"Kuitataan osakaslainaa vastaan {_eur(p.offset)}"
            + (f" (tosite {offset_voucher}, velkakirja 5 §). " if offset_voucher else ". ")
            + f"Osakaslaina ennen kuittausta {_eur(p.loan)}, jälkeen {_eur(p.loan - p.offset)}.",
            styles["Normal"],
        ),
        Paragraph(
            f"Maksetaan osakkaan tilille {_eur(p.cash)}"
            + (f" (Wise-siirto {transfer_id})." if transfer_id else "."),
            styles["Normal"],
        ),
    ]
    doc.build(story)
    return path
