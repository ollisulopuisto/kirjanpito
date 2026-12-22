"""Myyntilaskun tulostus PDF:ksi.

Verkkolasku kelpaa vain vastaanottajalle, jolla on verkkolaskuosoite. Muille
lasku lähetetään sähköpostin liitteenä tai paperilla, ja silloin tarvitaan
sama sisältö luettavassa muodossa. Sama PDF on myös se kappale, jonka
lähettäjä itse säilyttää: kirjanpitolaki vaatii tositteen myös lähtevästä
laskusta, eikä verkkolaskuoperaattori ole arkisto.

Sisältö on sama SalesInvoice kuin finvoice_builderilla, jotta paperi ja
verkkolasku eivät voi erota toisistaan. Arvonlisäverolain 209 e § luettelee
laskun pakolliset merkinnät: päiväys, juokseva numero, myyjän ja ostajan
tiedot, myyjän Y-tunnus, tavaroiden tai palvelujen kuvaus, veron peruste
verokannoittain, verokanta ja veron määrä. Ne ovat kaikki tässä.

reportlab lukee tekstin pienoismerkkauksena, joten & ja < rikkoisivat
tulosteen. Kaikki teksti menee escape():n läpi.
"""

from decimal import Decimal
from xml.sax.saxutils import escape

# Sama värimaailma kuin reports.py:n raporteissa.
INK = "#1A365D"
BODY = "#2D3748"
MUTED = "#4A5568"
RULE = "#CBD5E0"


def _eur(value):
    """1234.5 -> "1 234,50". Tuhaterottimena kova välilyönti."""
    if value is None:
        return ""
    text = f"{Decimal(value):,.2f}"
    return text.replace(",", " ").replace(".", ",")


def _num(value):
    """Määrä ilman turhia nollia: 1, 2,5, 10."""
    d = Decimal(value).normalize()
    if d == d.to_integral_value():
        d = d.to_integral_value()
    return f"{d:f}".replace(".", ",")


def _pct(value):
    return f"{Decimal(value).normalize():f}".replace(".", ",") + " %"


def _fi_date(day):
    return day.strftime("%d.%m.%Y")


def _lines(*values):
    """Rivinvaihdoin erotettu lohko, tyhjät pois, teksti suojattuna."""
    return "<br/>".join(escape(str(v)) for v in values if v)


def _row_text(row):
    """Kuvaus, selite ja alennus samaan soluun, jottei sarakkeita tarvita lisää."""
    parts = [escape(row.description)]
    if row.note:
        parts.append(f"<i>{escape(row.note)}</i>")
    if row.discount:
        if row.discounted_price is not None:
            label = f"Alennettu hinta {_eur(row.discounted_price)} €"
        else:
            label = f"Alennus {_pct(row.discount_percent)}"
        parts.append(f"{escape(label)} (−{_eur(row.discount)} €)")
    return "<br/>".join(parts)


def seller_address_lines(invoice, seller=None):
    """Myyjän osoitelohko. Osoite ei ole SalesInvoicessa, se tulee erikseen."""
    seller = seller or {}
    return [
        *str(seller.get("katuosoite") or "").splitlines(),
        " ".join(
            part
            for part in (seller.get("postinumero"), seller.get("postitoimipaikka"))
            if part
        ).strip(),
        f"Y-tunnus {invoice.seller_y_tunnus}",
        seller.get("email"),
        seller.get("puhelin"),
    ]


def render_invoice_pdf(invoice, pdf_path, seller=None, notes=None):
    """Kirjoittaa laskun PDF-tiedostoksi. Palauttaa polun.

    `seller` on valinnainen sanakirja myyjän osoitetiedoille ja
    maksuehtoteksteille; `notes` on laskun loppuun tuleva vapaa teksti.
    """
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.platypus import (
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    seller = seller or {}
    margin = 54
    doc = SimpleDocTemplate(
        pdf_path,
        pagesize=A4,
        rightMargin=margin,
        leftMargin=margin,
        topMargin=margin,
        bottomMargin=margin,
        title=f"Lasku {invoice.invoice_number}",
        author=invoice.seller_name,
    )

    base = getSampleStyleSheet()
    text = ParagraphStyle(
        "Body",
        parent=base["Normal"],
        fontName="Helvetica",
        fontSize=9.5,
        leading=13,
        textColor=colors.HexColor(BODY),
    )
    bold = ParagraphStyle("BodyBold", parent=text, fontName="Helvetica-Bold",
                          textColor=colors.HexColor(INK))
    right = ParagraphStyle("BodyRight", parent=text, alignment=TA_RIGHT)
    right_bold = ParagraphStyle("BodyRightBold", parent=bold, alignment=TA_RIGHT)
    muted = ParagraphStyle("Muted", parent=text, fontSize=8.5, leading=11,
                           textColor=colors.HexColor(MUTED))
    seller_style = ParagraphStyle("Seller", parent=bold, fontSize=15, leading=19)
    doc_title = ParagraphStyle("DocTitle", parent=bold, fontSize=20, leading=24,
                               alignment=TA_RIGHT)

    story = []

    # --- Otsikko: myyjä vasemmalla, laskun tyyppi oikealla ---------------
    story.append(
        Table(
            [[Paragraph(escape(invoice.seller_name), seller_style),
              Paragraph("LASKU", doc_title)]],
            colWidths=[280, 207],
            style=TableStyle([
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("LINEBELOW", (0, 0), (-1, 0), 1.5, colors.HexColor(INK)),
            ]),
        )
    )
    story.append(Spacer(1, 12))

    # --- Myyjän tiedot ja laskun perustiedot -----------------------------
    meta = [
        ("Laskun numero", invoice.invoice_number),
        ("Laskun päivä", _fi_date(invoice.invoice_date)),
        ("Eräpäivä", _fi_date(invoice.due_date)),
        ("Maksuehto", seller.get("maksuehto")),
        ("Viitenumero", invoice.reference_number),
        ("Asiakkaan viite", invoice.buyer_reference),
        ("Valuutta", invoice.currency),
    ]
    meta_rows = [
        [Paragraph(escape(label), muted), Paragraph(escape(str(value)), text)]
        for label, value in meta
        if value
    ]
    meta_table = Table(
        meta_rows,
        colWidths=[85, 122],
        style=TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 1),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
        ]),
    )
    story.append(
        Table(
            [[Paragraph(_lines(*seller_address_lines(invoice, seller)), text),
              meta_table]],
            colWidths=[280, 207],
            style=TableStyle([
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ]),
        )
    )
    story.append(Spacer(1, 18))

    # --- Ostaja -----------------------------------------------------------
    buyer_city = " ".join(
        part for part in (invoice.buyer_postcode, invoice.buyer_city) if part
    ).strip()
    story.append(Paragraph("Laskun saaja", muted))
    story.append(
        Paragraph(
            _lines(
                invoice.buyer_name,
                invoice.buyer_street,
                buyer_city,
                f"Y-tunnus {invoice.buyer_y_tunnus}" if invoice.buyer_y_tunnus else None,
                f"Verkkolaskuosoite {invoice.buyer_ovt}" if invoice.buyer_ovt else None,
            ),
            text,
        )
    )
    story.append(Spacer(1, 18))

    # --- Rivit ------------------------------------------------------------
    header = ["Kuvaus", "Määrä", "Yksikkö", "à hinta", "ALV %", "Veroton", "ALV", "Yhteensä"]
    rows = [[Paragraph(f"<b>{escape(h)}</b>", bold if i == 0 else right_bold)
             for i, h in enumerate(header)]]
    for row in invoice.rows:
        rows.append([
            Paragraph(_row_text(row), text),
            Paragraph(_num(row.quantity), right),
            Paragraph(escape(row.unit), right),
            Paragraph(_eur(row.unit_price), right),
            Paragraph(_pct(row.vat_rate), right),
            Paragraph(_eur(row.net), right),
            Paragraph(_eur(row.vat), right),
            Paragraph(_eur(row.total), right),
        ])
    story.append(
        Table(
            rows,
            colWidths=[138, 38, 46, 58, 42, 58, 52, 55],
            repeatRows=1,
            style=TableStyle([
                ("LINEBELOW", (0, 0), (-1, 0), 1, colors.HexColor(INK)),
                ("LINEBELOW", (0, 1), (-1, -2), 0.25, colors.HexColor(RULE)),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 3),
                ("RIGHTPADDING", (0, 0), (-1, -1), 3),
            ]),
        )
    )
    story.append(Spacer(1, 10))

    # --- Verokannoittain ja loppusummat -----------------------------------
    vat_rows = [[Paragraph("<b>Veroerittely</b>", bold),
                 Paragraph("<b>Veron peruste</b>", right_bold),
                 Paragraph("<b>Vero</b>", right_bold)]]
    for rate, (net, vat) in sorted(invoice.vat_breakdown().items()):
        vat_rows.append([
            Paragraph(_pct(rate), text),
            Paragraph(_eur(net), right),
            Paragraph(_eur(vat), right),
        ])

    totals = [
        ["Veroton yhteensä", _eur(invoice.net_total)],
        ["Arvonlisävero", _eur(invoice.vat_total)],
        ["Maksettava yhteensä", _eur(invoice.total)],
    ]
    total_rows = []
    for idx, (label, value) in enumerate(totals):
        style_l = bold if idx == len(totals) - 1 else text
        style_r = right_bold if idx == len(totals) - 1 else right
        total_rows.append([Paragraph(escape(label), style_l),
                           Paragraph(f"{value} {escape(invoice.currency)}", style_r)])

    story.append(
        Table(
            [[
                Table(vat_rows, colWidths=[70, 85, 70], style=TableStyle([
                    ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.HexColor(RULE)),
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("TOPPADDING", (0, 0), (-1, -1), 2),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
                ])),
                Table(
                    total_rows,
                    colWidths=[125, 100],
                    style=TableStyle([
                        ("LINEABOVE", (0, len(totals) - 1), (-1, len(totals) - 1),
                         1, colors.HexColor(INK)),
                        ("LEFTPADDING", (0, 0), (-1, -1), 0),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                        ("TOPPADDING", (0, 0), (-1, -1), 3),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                    ]),
                ),
            ]],
            colWidths=[262, 225],
            style=TableStyle([
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ]),
        )
    )
    story.append(Spacer(1, 20))

    # --- Maksutiedot ------------------------------------------------------
    pay_rows = [[Paragraph("<b>Maksutiedot</b>", bold), Paragraph("", text)]]
    for label, value in (
        ("Saaja", invoice.seller_name),
        ("IBAN", invoice.seller_iban),
        ("BIC", invoice.seller_bic),
        ("Viitenumero", invoice.reference_number),
        ("Eräpäivä", _fi_date(invoice.due_date)),
        ("Maksettava", f"{_eur(invoice.total)} {invoice.currency}"),
    ):
        if not value:
            continue
        pay_rows.append([Paragraph(escape(label), muted),
                         Paragraph(escape(str(value)), text)])
    story.append(
        Table(
            pay_rows,
            colWidths=[85, 402],
            style=TableStyle([
                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor(RULE)),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]),
        )
    )

    reasons = invoice.vat_exemption_reasons()
    exempt = f"Arvonlisäveroton myynti: {'; '.join(reasons)}." if reasons else None
    footer = [exempt, notes, seller.get("huomautus")]
    if any(footer):
        story.append(Spacer(1, 14))
        story.append(Paragraph(_lines(*footer), muted))

    doc.build(story)
    return pdf_path


__all__ = ["render_invoice_pdf", "seller_address_lines"]
