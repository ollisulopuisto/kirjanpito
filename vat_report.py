import collections
import csv
import os
from decimal import Decimal

from csv_safety import escape_row
from vat_rate_review import RATE_FIELDS, possible_vat_rates, verified_allocation


def get_tili_num(row):
    tili = row.get("Tili", "")
    parts = tili.split()
    if not parts:
        return ""
    return parts[0].strip()


def resolve_vat_category(desc, account_num, config):
    desc_lower = desc.lower()

    # Check rules first
    vat_cat = None
    for rule in config.get("outgoing_rules", []):
        if any(k.lower() in desc_lower for k in rule["keywords"]) and "vat_category" in rule:
            vat_cat = rule["vat_category"]
            break

    # Override for asset/goods accounts
    if account_num in ["1201", "7680"] and any(
        k in desc_lower for k in ["smartech", "proshop", "audiophonics", "amazon"]
    ):
        return "eu_goods"

    if vat_cat:
        if vat_cat == "eu_service" and account_num in ["1201", "7680"]:
            return "eu_goods"
        return vat_cat

    # Fallbacks
    if any(
        k in desc_lower
        for k in [
            "hetzner",
            "google workspace",
            "gsuite",
            "google toukokuu",
            "g-suite",
            "github",
            "netflix",
            "dropbox",
            "information architect",
        ]
    ):
        return "eu_service"
    elif "bloomsbury" in desc_lower:
        return "noneu_goods"
    else:
        return "noneu_service"


def calculate_vat(journal_rows, config, *, review=None, verified_splits=None):
    import bank_accounts

    # Rahatilit eivät ole käännetyn verotuksen veropohjaa.
    registry = bank_accounts.load(config)
    transit = bank_accounts.transit_account(config).split()[0]
    not_base = {"1763", "2939", "2871", "2941", transit} | {a.ledger for a in registry}

    # Group rows by Tosite
    vouchers = collections.defaultdict(list)
    for row in journal_rows:
        vouchers[row["Tosite"]].append(row)

    report = {
        "301": Decimal("0.00"),
        "301_standard": Decimal("0.00"),
        "301_14": Decimal("0.00"),
        "301_10": Decimal("0.00"),
        "304": Decimal("0.00"),
        "305": Decimal("0.00"),
        "306": Decimal("0.00"),
        "307": Decimal("0.00"),
        "308": Decimal("0.00"),
        "309": Decimal("0.00"),
        "311": Decimal("0.00"),
        "312": Decimal("0.00"),
        "313": Decimal("0.00"),
        "314": Decimal("0.00"),
        "315": Decimal("0.00"),
        "318": Decimal("0.00"),
        "319": Decimal("0.00"),
        "320": Decimal("0.00"),
    }

    remaining_evidence = set(verified_splits or {})
    for tosite, rows in vouchers.items():
        if tosite.startswith("AS"):
            continue
        vat_receivable_deb = Decimal("0.00")
        vat_payable_kred = Decimal("0.00")
        sales_rows = []

        for r in rows:
            tili = get_tili_num(r)
            deb = Decimal(str(r.get("Debet", 0.0)))
            kred = Decimal(str(r.get("Kredit", 0.0)))
            if tili == "1763":
                vat_receivable_deb += deb - kred
            elif tili == "2939":
                vat_payable_kred += kred - deb
            elif tili.startswith("3"):
                sales_rows.append(r)

        # Total deductible VAT is simply the net of 1763 across all vouchers
        report["307"] += vat_receivable_deb

        # Check if reverse charge
        is_rev = False
        if (abs(vat_receivable_deb) > Decimal("0.01") and abs(vat_payable_kred) > Decimal("0.01")) and abs(vat_receivable_deb - vat_payable_kred) < Decimal("0.05"):
            is_rev = True

        if is_rev:
            vat_val = vat_payable_kred
            base_val = Decimal("0.00")
            desc = rows[0]["Selite"]
            main_acc = ""

            for r in rows:
                tili = get_tili_num(r)
                if tili not in not_base:
                    deb = Decimal(str(r.get("Debet", 0.0)))
                    kred = Decimal(str(r.get("Kredit", 0.0)))
                    base_val += deb - kred
                    if not main_acc:
                        main_acc = tili

            cat = resolve_vat_category(desc, main_acc, config)

            if cat == "eu_service":
                report["314"] += base_val
                report["306"] += vat_val
            elif cat == "eu_goods":
                report["313"] += base_val
                report["305"] += vat_val
            elif cat == "noneu_goods":
                report["315"] += base_val
                report["304"] += vat_val
            elif cat == "construction":
                report["320"] += base_val
                report["318"] += vat_val
            else:  # noneu_service
                report["301"] += vat_val
                report["301_standard"] += vat_val
        else:
            # Check if domestic sales (has credit to 2939 and credit to sales account starting with 3)
            sales_kred = sum(
                Decimal(str(r.get("Kredit", 0.0))) - Decimal(str(r.get("Debet", 0.0)))
                for r in sales_rows
            )

            if vat_payable_kred != Decimal("0.00"):
                bucket = "301_standard"
                if sales_kred:
                    ratio = vat_payable_kred / sales_kred
                    if abs(ratio - Decimal("0.255")) < Decimal("0.02") or abs(
                        ratio - Decimal("0.24")
                    ) < Decimal("0.02"):
                        pass
                    elif Decimal("0.12") <= ratio < Decimal("0.16"):
                        # 14 % ja 13,5 % (2026-): 0,12 kuuluu tänne, ettei pyöristetty
                        # 13,5 %:n pikkumyynti valu yleiskantaan; 10 %:n alue pysyy ennallaan.
                        bucket = "301_14"
                    elif abs(ratio - Decimal("0.10")) < Decimal("0.02"):
                        bucket = "301_10"

                dates = {r.get("Pvm", "") for r in rows}
                supplied = verified_splits is not None and tosite in verified_splits
                split = None
                if supplied:
                    remaining_evidence.discard(tosite)
                if supplied and sales_kred:
                    split = verified_allocation(verified_splits[tosite], dates, sales_kred, vat_payable_kred)
                if split is not None:
                    for field, amount in split:
                        report[field] += amount
                else:
                    report[bucket] += vat_payable_kred
                    if review is not None:
                        possible = possible_vat_rates(sales_kred, vat_payable_kred)
                        if supplied or len(sales_rows) > 1 or len(possible) != 1 or RATE_FIELDS[possible[0]] != bucket:
                            reason = ("Lähde-erittely ei täsmää" if supplied
                                      else "Ei myyntirivejä" if not sales_rows
                                      else "Useita myyntirivejä, tarkista lähde-erittely" if len(sales_rows) > 1
                                      else "Useita mahdollisia verokantoja" if len(possible) > 1
                                      else "Yhtä täsmäävää verokantaa ei voitu vahvistaa")
                            review.append((tosite, ", ".join(sorted(str(day) for day in dates)),
                                           str(sales_kred), str(vat_payable_kred), bucket,
                                           ", ".join(possible), reason))

                report["301"] += vat_payable_kred

            # 0-rate / EU / construction sales (vat_payable_kred is 0)
            if sales_kred != Decimal("0.00") and vat_payable_kred == Decimal("0.00"):
                for r in sales_rows:
                    tili = get_tili_num(r)
                    val = Decimal(str(r.get("Kredit", 0.0))) - Decimal(
                        str(r.get("Debet", 0.0))
                    )
                    if tili in ["3350", "3360"]:
                        report["311"] += val
                    elif tili == "3390":
                        report["312"] += val
                    elif tili == "3110":
                        report["319"] += val
                    else:
                        report["309"] += val

    if review is not None:
        for tosite in sorted(remaining_evidence):
            review.append((tosite, "", "", "", "", "", "Ei vastaavaa verollista kotimaan myyntiä"))

    # Calculate 308: Payable VAT / Refundable VAT
    report["308"] = (
        report["301"]
        + report["304"]
        + report["305"]
        + report["306"]
        + report["318"]
        - report["307"]
    )
    return report


def _year_key(year="2025") -> str:
    return str(year or "2025").strip()[:4]


def standard_vat_rate_label(year="2025") -> str:
    return "24 %:n vero" if _year_key(year) < "2025" else "25,5 %:n vero"


def reduced_14_vat_rate_label(year="2025") -> str:
    return "14 %:n vero" if _year_key(year) < "2026" else "13,5 %:n vero"


def generate_vat_report_csv(report, filepath, year="2025"):
    os.makedirs(os.path.dirname(filepath), exist_ok=True)

    standard_rate_label = standard_vat_rate_label(year)
    reduced_14_label = reduced_14_vat_rate_label(year)

    with open(filepath, mode="w", encoding="utf-8", newline="") as f:
        # csv_safety.escape_row estää solujen tulkitsemisen kaavoiksi taulukkolaskennassa.
        class SafeWriter:
            def __init__(self, w):
                self._w = w

            def writerow(self, row):
                self._w.writerow(escape_row(row))

        writer = SafeWriter(csv.writer(f, delimiter=";"))
        writer.writerow(["Koodi", "Selite", "Summa"])
        writer.writerow(
            ["301_standard", standard_rate_label, f"{report.get('301_standard', Decimal('0.00')):.2f}"]
        )
        writer.writerow(["301_14", reduced_14_label, f"{report.get('301_14', Decimal('0.00')):.2f}"])
        writer.writerow(["301_10", "10 %:n vero", f"{report.get('301_10', Decimal('0.00')):.2f}"])
        writer.writerow(
            ["301", "Vero kotimaan myynnistä yhteensä", f"{report.get('301', Decimal('0.00')):.2f}"]
        )
        writer.writerow(
            ["305", "Vero tavaraostoista muista EU-maista", f"{report.get('305', Decimal('0.00')):.2f}"]
        )
        writer.writerow(
            ["306", "Vero palveluostoista muista EU-maista", f"{report.get('306', Decimal('0.00')):.2f}"]
        )
        writer.writerow(
            [
                "304",
                "Vero tavaroiden maahantuonneista EU:n ulkopuolelta",
                f"{report.get('304', Decimal('0.00')):.2f}",
            ]
        )
        writer.writerow(
            [
                "318",
                "Vero rakentamispalvelun ja metalliromun ostoista",
                f"{report.get('318', Decimal('0.00')):.2f}",
            ]
        )
        writer.writerow(["307", "Verokauden vähennettävä vero", f"{report.get('307', Decimal('0.00')):.2f}"])
        writer.writerow(
            [
                "308",
                "Maksettava vero / Palautukseen oikeuttava vero",
                f"{report.get('308', Decimal('0.00')):.2f}",
            ]
        )
        writer.writerow(
            ["309", "0-verokannan alainen liikevaihto", f"{report.get('309', Decimal('0.00')):.2f}"]
        )
        writer.writerow(
            ["311", "Tavaroiden myynnit muihin EU-maihin", f"{report.get('311', Decimal('0.00')):.2f}"]
        )
        writer.writerow(
            ["312", "Palveluiden myynnit muihin EU-maihin", f"{report.get('312', Decimal('0.00')):.2f}"]
        )
        writer.writerow(["313", "Tavaraostot muista EU-maista", f"{report.get('313', Decimal('0.00')):.2f}"])
        writer.writerow(
            ["314", "Palveluostot muista EU-maista", f"{report.get('314', Decimal('0.00')):.2f}"]
        )
        writer.writerow(
            [
                "315",
                "Tavaroiden maahantuonnit EU:n ulkopuolelta",
                f"{report.get('315', Decimal('0.00')):.2f}",
            ]
        )
        writer.writerow(
            [
                "319",
                "Rakentamispalvelun ja metalliromun myynnit (käännetty verovelvollisuus)",
                f"{report.get('319', Decimal('0.00')):.2f}",
            ]
        )
        writer.writerow(
            ["320", "Rakentamispalvelun ja metalliromun ostot", f"{report.get('320', Decimal('0.00')):.2f}"]
        )


def generate_vat_report_pdf(
    report, filepath, year, company_name="Esimerkki Yritys Oy", business_id="1234567-8"
):
    """
    Generates a styled PDF of the VAT return using ReportLab.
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

    os.makedirs(os.path.dirname(filepath), exist_ok=True)

    margin = 54
    doc = SimpleDocTemplate(
        filepath,
        pagesize=A4,
        rightMargin=margin,
        leftMargin=margin,
        topMargin=margin,
        bottomMargin=margin,
    )

    styles = getSampleStyleSheet()

    # Custom styles matching our "Visual Excellence" / "Rich Aesthetics" guidelines
    title_style = ParagraphStyle(
        "DocTitle",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=20,
        leading=24,
        textColor=colors.HexColor("#1A365D"),
        spaceAfter=6,
    )

    meta_style = ParagraphStyle(
        "DocMeta",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=10,
        leading=14,
        textColor=colors.HexColor("#4A5568"),
        spaceAfter=15,
    )

    text_style = ParagraphStyle(
        "RowText",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=10,
        leading=13,
        textColor=colors.HexColor("#2D3748"),
    )

    text_bold = ParagraphStyle(
        "RowTextBold",
        parent=text_style,
        fontName="Helvetica-Bold",
        textColor=colors.HexColor("#1A365D"),
    )

    section_heading_style = ParagraphStyle(
        "SectionHeading",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=11,
        leading=14,
        textColor=colors.HexColor("#2B6CB0"),
    )

    amount_style = ParagraphStyle(
        "RowAmount", parent=text_style, fontName="Helvetica", alignment=TA_RIGHT
    )

    amount_bold = ParagraphStyle("RowAmountBold", parent=text_bold, alignment=TA_RIGHT)

    story = []

    # Title
    story.append(Paragraph("Arvonlisäveroilmoitus (ALV)", title_style))

    # Metadata block
    meta_lines = []
    if company_name:
        meta_lines.append(f"<b>Yritys:</b> {company_name}")
    if business_id:
        meta_lines.append(f"<b>Y-tunnus:</b> {business_id}")
    if year:
        meta_lines.append(f"<b>Ilmoituskausi:</b> {year} (Koko vuosi)")

    story.append(Paragraph("<br/>".join(meta_lines), meta_style))
    story.append(Spacer(1, 10))

    standard_rate_label = standard_vat_rate_label(year)
    reduced_14_label = reduced_14_vat_rate_label(year)

    # Table rows
    rows = [
        # Group 1
        ("heading", "Vero kotimaan myynneistä verokannoittain", None, "heading"),
        ("301_standard", standard_rate_label, report.get("301_standard", Decimal("0.00")), "tax_due"),
        ("301_14", reduced_14_label, report.get("301_14", Decimal("0.00")), "tax_due"),
        ("301_10", "10 %:n vero", report.get("301_10", Decimal("0.00")), "tax_due"),
        ("301", "Vero kotimaan myynnistä yhteensä", report.get("301", Decimal("0.00")), "subtotal"),
        # Group 2
        ("heading", "Vero ostoista ja maahantuonneista", None, "heading"),
        ("305", "Vero tavaraostoista muista EU-maista", report.get("305", Decimal("0.00")), "tax_due"),
        ("306", "Vero palveluostoista muista EU-maista", report.get("306", Decimal("0.00")), "tax_due"),
        (
            "304",
            "Vero tavaroiden maahantuonneista EU:n ulkopuolelta",
            report.get("304", Decimal("0.00")),
            "tax_due",
        ),
        (
            "318",
            "Vero rakentamispalvelun ja metalliromun ostoista",
            report.get("318", Decimal("0.00")),
            "tax_due",
        ),
        # Group 3
        ("heading", "Vähennettävä vero", None, "heading"),
        ("307", "Verokauden vähennettävä vero", report.get("307", Decimal("0.00")), "tax_deductible"),
        # Total
        (
            "308",
            "Maksettava vero / Palautukseen oikeuttava vero",
            report.get("308", Decimal("0.00")),
            "total",
        ),
        # Group 4
        ("heading", "Myynnit, ostot ja maahantuonnit", None, "heading"),
        ("309", "0-verokannan alainen liikevaihto", report.get("309", Decimal("0.00")), "info"),
        ("311", "Tavaroiden myynnit muihin EU-maihin", report.get("311", Decimal("0.00")), "info"),
        ("312", "Palveluiden myynnit muihin EU-maihin", report.get("312", Decimal("0.00")), "info"),
        ("313", "Tavaraostot muista EU-maista", report.get("313", Decimal("0.00")), "info"),
        ("314", "Palveluostot muista EU-maista", report.get("314", Decimal("0.00")), "info"),
        (
            "315",
            "Tavaroiden maahantuonnit EU:n ulkopuolelta",
            report.get("315", Decimal("0.00")),
            "info",
        ),
        (
            "319",
            "Rakentamispalvelun ja metalliromun myynnit (käännetty verovelvollisuus)",
            report.get("319", Decimal("0.00")),
            "info",
        ),
        ("320", "Rakentamispalvelun ja metalliromun ostot", report.get("320", Decimal("0.00")), "info"),
    ]

    table_data = []
    # Header row
    table_data.append(
        [
            Paragraph("<b>Koodi</b>", text_bold),
            Paragraph("<b>Selite</b>", text_bold),
            Paragraph("<b>Summa (€)</b>", amount_bold),
        ]
    )

    t_styles = [
        ("LINEBELOW", (0, 0), (-1, 0), 1.5, colors.HexColor("#1A365D")),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]

    for idx, (code, label, val, row_type) in enumerate(rows, start=1):
        if row_type == "heading":
            p_code = Paragraph("", text_style)
            p_label = Paragraph(f"<b>{label}</b>", section_heading_style)
            p_val = Paragraph("", amount_style)
            table_data.append([p_code, p_label, p_val])
            t_styles.append(("SPAN", (0, idx), (-1, idx)))
            t_styles.append(
                ("BACKGROUND", (0, idx), (-1, idx), colors.HexColor("#EDF2F7"))
            )
            t_styles.append(("TOPPADDING", (0, idx), (-1, idx), 8))
            t_styles.append(("BOTTOMPADDING", (0, idx), (-1, idx), 8))
            continue

        val_str = f"{val:.2f}".replace(".", ",")

        if row_type == "total":
            p_code = Paragraph(f"<b>{code}</b>", text_bold)
            p_label = Paragraph(f"<b>{label}</b>", text_bold)
            p_val = Paragraph(f"<b>{val_str}</b>", amount_bold)
            t_styles.append(
                ("BACKGROUND", (0, idx), (-1, idx), colors.HexColor("#CBD5E0"))
            )
            t_styles.append(
                ("LINEABOVE", (0, idx), (-1, idx), 1.5, colors.HexColor("#1A365D"))
            )
            t_styles.append(
                ("LINEBELOW", (0, idx), (-1, idx), 2.0, colors.HexColor("#1A365D"))
            )
            t_styles.append(("TOPPADDING", (0, idx), (-1, idx), 8))
            t_styles.append(("BOTTOMPADDING", (0, idx), (-1, idx), 8))
        elif row_type == "subtotal":
            p_code = Paragraph(f"<b>{code}</b>", text_bold)
            p_label = Paragraph(f"<b>{label}</b>", text_bold)
            p_val = Paragraph(f"<b>{val_str}</b>", amount_bold)
            t_styles.append(
                ("BACKGROUND", (0, idx), (-1, idx), colors.HexColor("#E2E8F0"))
            )
            t_styles.append(
                ("LINEABOVE", (0, idx), (-1, idx), 1.0, colors.HexColor("#718096"))
            )
            t_styles.append(
                ("LINEBELOW", (0, idx), (-1, idx), 1.0, colors.HexColor("#718096"))
            )
        else:
            p_code = Paragraph(
                code,
                text_bold if row_type in ("tax_due", "tax_deductible") else text_style,
            )
            p_label = Paragraph(
                label,
                text_bold if row_type in ("tax_due", "tax_deductible") else text_style,
            )
            p_val = Paragraph(
                val_str,
                amount_bold
                if row_type in ("tax_due", "tax_deductible")
                else amount_style,
            )
            if idx % 2 == 0:
                t_styles.append(
                    ("BACKGROUND", (0, idx), (-1, idx), colors.HexColor("#F7FAFC"))
                )
            if row_type == "tax_deductible":
                t_styles.append(
                    ("LINEBELOW", (0, idx), (-1, idx), 1.0, colors.HexColor("#CBD5E0"))
                )

        table_data.append([p_code, p_label, p_val])

    # Table columns widths: 50 pt for code, 337 pt for description, 100 pt for amount (Total: 487)
    table = Table(table_data, colWidths=[70, 317, 100])
    table.setStyle(TableStyle(t_styles))
    story.append(table)

    doc.build(story)
