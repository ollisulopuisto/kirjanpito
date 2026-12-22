"""Kululasku: tosite ostolle, josta ei saatu kuittia tai joka maksettiin omilla rahoilla.

Esimerkiksi käytetty laite yksityiseltä myyjältä käteisellä. Lomakkeen
tiedoista tehdään PDF-tosite kuittikansioon, ja se kirjataan samalla
kirjausikkunalla kuin muutkin kuitit, vastatilinä 2941 (yhtiö on velkaa
osakkaalle). Korvaus maksetaan kulukorvauserällä (reimbursements).

Liitteiksi käyvät kuvat (esim. kuvakaappaus myynti-ilmoituksesta tai
viesteistä) ja PDF:t. Ne liitetään tositteen perään omille sivuilleen.
"""

from __future__ import annotations

import datetime as dt
import os
import re
import shlex
from dataclasses import dataclass, field
from decimal import Decimal
from xml.sax.saxutils import escape

from models import IncomingInvoice

OWNER_PAYABLE = 2941
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp")
PAYMENT_METHODS = (
    "Käteinen (nostettu omalta tililtä)",
    "Oma pankkikortti",
    "Tilisiirto omalta tililtä",
)


class ExpenseClaimError(ValueError):
    pass


@dataclass
class ExpenseClaim:
    day: dt.date
    seller: str
    description: str
    amount: Decimal
    vat_rate: Decimal = Decimal(0)  # osuutena, 0.255 = 25,5 %
    account: str = "7690"
    payment: str = PAYMENT_METHODS[0]
    attachments: list[str] = field(default_factory=list)
    claimant: str = ""
    company: str = ""

    def validate(self) -> None:
        if not self.seller.strip():
            raise ExpenseClaimError("Myyjä puuttuu.")
        if not self.description.strip():
            raise ExpenseClaimError("Kerro, mitä ostettiin.")
        if not self.amount.is_finite() or self.amount <= 0:
            raise ExpenseClaimError("Summan pitää olla suurempi kuin nolla.")
        if not Decimal(0) <= self.vat_rate < 1:
            raise ExpenseClaimError("ALV-kanta 0–100 %.")
        for path in self.attachments:
            if not os.path.isfile(path):
                raise ExpenseClaimError(f"Liitettä ei löydy: {path}")
            if not path.lower().endswith((".pdf", *IMAGE_EXTS)):
                raise ExpenseClaimError(f"Liitteen pitää olla kuva tai PDF: {os.path.basename(path)}")


def parse_attachments(text: str) -> list[str]:
    """Polut kentästä: välilyönnein tai puolipistein erotettuna, lainattuina tai
    kenoviivoin suojattuina (päätteeseen raahattu tiedosto tulee näin)."""
    text = (text or "").replace(";", " ").strip()
    if not text:
        return []
    try:
        parts = shlex.split(text)
    except ValueError as exc:
        raise ExpenseClaimError(f"Liitepolkuja ei voitu lukea: {exc}") from exc
    return [os.path.abspath(os.path.expanduser(p)) for p in parts]


def _slug(text: str) -> str:
    slug = re.sub(r"[^\w]+", "_", text.strip().lower()).strip("_")
    return slug[:40] or "kululasku"


def target_path(directory: str, claim: ExpenseClaim) -> str:
    """Vapaa tiedostonimi: samalle päivälle ja myyjälle voi tulla useampi."""
    base = f"{claim.day:%Y-%m-%d}_kululasku_{_slug(claim.seller)}"
    path = os.path.join(directory, base + ".pdf")
    n = 2
    while os.path.exists(path):
        path = os.path.join(directory, f"{base}_{n}.pdf")
        n += 1
    return path


def _eur(value: Decimal) -> str:
    return f"{value:,.2f} €".replace(",", " ").replace(".", ",")


def build_pdf(path: str, claim: ExpenseClaim) -> str:
    """Tosite: tiedot, maksutapa, vakuutus ja liitteet omille sivuilleen."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import (
        Image,
        PageBreak,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    claim.validate()
    styles = getSampleStyleSheet()
    rate_pct = f"{claim.vat_rate * 100:.2f}".rstrip("0").rstrip(".").replace(".", ",")
    vat = (claim.amount * claim.vat_rate / (1 + claim.vat_rate)).quantize(Decimal("0.01"))

    def p(text: str) -> Paragraph:
        return Paragraph(escape(text), styles["BodyText"])

    rows = [
        ["Ostopäivä", p(f"{claim.day:%d.%m.%Y}")],
        ["Myyjä", p(claim.seller)],
        ["Mitä ostettiin", p(claim.description)],
        ["Summa", p(_eur(claim.amount))],
        ["ALV", p(f"{rate_pct} %" + (f" ({_eur(vat)})" if vat else ""))],
        ["Maksutapa", p(claim.payment)],
        ["Kulutili", p(claim.account)],
    ]
    table = Table(rows, colWidths=[110, 370])
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, 0), (-1, -2), 0.25, colors.grey),
    ]))
    who = " – ".join(x for x in (claim.company, claim.claimant) if x)
    story = [
        Paragraph("Kululasku", styles["Title"]),
        Paragraph(escape(who), styles["Normal"]) if who else Spacer(1, 0),
        Spacer(1, 12),
        table,
        Spacer(1, 12),
        Paragraph(
            "Hankinta on tehty yhtiön käyttöön ja maksettu omista varoista. "
            f"Yhtiö on velkaa summan osakkaalle (tili {OWNER_PAYABLE}); "
            "velka maksetaan kulukorvauksena.",
            styles["Normal"],
        ),
    ]
    if claim.attachments:
        names = ", ".join(os.path.basename(a) for a in claim.attachments)
        story += [Spacer(1, 6), Paragraph(escape(f"Liitteet: {names}"), styles["Normal"])]
    story += [
        Spacer(1, 36),
        Paragraph(f"Vakuutan tiedot oikeiksi. {dt.date.today():%d.%m.%Y}", styles["Normal"]),
        Spacer(1, 30),
        Paragraph("_" * 40, styles["Normal"]),
        Paragraph(escape(claim.claimant or "Osakas"), styles["Normal"]),
    ]

    frame_w, frame_h = A4[0] - 144, A4[1] - 144
    for a in claim.attachments:
        if a.lower().endswith(IMAGE_EXTS):
            img = Image(a)
            scale = min(frame_w / img.imageWidth, (frame_h - 30) / img.imageHeight, 1)
            img.drawWidth, img.drawHeight = img.imageWidth * scale, img.imageHeight * scale
            story += [PageBreak(), Paragraph(escape(f"Liite: {os.path.basename(a)}"), styles["Heading3"]), img]

    SimpleDocTemplate(path, pagesize=A4, title="Kululasku").build(story)

    pdfs = [a for a in claim.attachments if a.lower().endswith(".pdf")]
    if pdfs:
        from pypdf import PdfWriter

        writer = PdfWriter()
        for src in (path, *pdfs):
            writer.append(src)
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            writer.write(f)
        os.replace(tmp, path)
    return path


def to_invoice(claim: ExpenseClaim, path: str) -> IncomingInvoice:
    """Kirjausikkunalle: summat lomakkeelta, ei PDF:n tekstistä arvattuina."""
    vat = (claim.amount * claim.vat_rate / (1 + claim.vat_rate)).quantize(Decimal("0.01"))
    return IncomingInvoice(
        file_path=path,
        supplier_name=claim.seller.strip(),
        invoice_date=claim.day,
        total_amount=claim.amount,
        net_amount=claim.amount - vat,
        vat_amount=vat,
        vat_rate=claim.vat_rate,
        text_source="kululasku",
        suggested_credit_account=OWNER_PAYABLE,
        description=f"{claim.description.strip()} (kululasku)" if claim.description.strip() else "kululasku",
    )


def is_claim_file(path: str) -> bool:
    return "_kululasku_" in os.path.basename(path) and path.lower().endswith(".pdf")


def read_back(path: str):
    """Kululaskun tiedot sen omasta PDF:stä: (IncomingInvoice, kulutili) tai None.

    Kuittilista ja kirjausikkuna lukevat muuten PDF:n kuin vieraan kuitin, ja
    myyjä, päivä ja vastatili 2941 jäisivät arvaamatta, jos tositetta ei
    kirjattu heti lomakkeelta.
    """
    if not is_claim_file(path):
        return None
    from pypdf import PdfReader

    import invoice_fields as fields

    try:
        text = PdfReader(path).pages[0].extract_text() or ""
    except Exception:  # noqa: BLE001 - mikä tahansa lukuvirhe: luetaan tavallisena kuittina
        return None
    lines = [line.strip() for line in text.splitlines()]
    if not lines or lines[0] != "Kululasku":
        return None

    def value(label: str) -> str:
        for line in lines:
            if line.startswith(label + " "):
                return line[len(label) + 1:].strip()
        return ""

    day = fields.parse_date(value("Ostopäivä"))
    amount = fields.parse_amount(value("Summa").replace("€", "").replace(" ", ""))
    if day is None or amount is None or not value("Myyjä"):
        return None
    try:
        rate = Decimal(value("ALV").split("%")[0].strip().replace(",", ".") or "0") / 100
    except ArithmeticError:
        rate = Decimal(0)
    claim = ExpenseClaim(
        day=day,
        seller=value("Myyjä"),
        description=value("Mitä ostettiin"),
        amount=amount,
        vat_rate=rate,
        account=value("Kulutili") or "7690",
    )
    return to_invoice(claim, path), claim.account
