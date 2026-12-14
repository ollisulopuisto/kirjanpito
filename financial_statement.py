import datetime
import re
from decimal import Decimal, InvalidOperation


def get_account_number(row):
    """
    Extracts the account number from a ledger row (dict or object).
    Returns an integer or None if not valid.
    """
    val = None
    if isinstance(row, dict):
        val = row.get("Tili") or row.get("account_number") or row.get("Tilin numero")
    else:
        val = (
            getattr(row, "account_number", None)
            or getattr(row, "Tili", None)
            or getattr(row, "Tilin numero", None)
        )

    if val is None:
        return None

    if isinstance(val, int):
        return val

    val_str = str(val).strip()
    if not val_str:
        return None

    # Take the first whitespace-separated token (e.g., "1910 Pankki" -> "1910")
    parts = val_str.split()
    if parts:
        try:
            return int(parts[0])
        except ValueError:
            pass

    # Try parsing the whole string as a fallback
    try:
        return int(val_str)
    except ValueError:
        return None


def get_debit_credit(row):
    """
    Extracts (debit, credit) Decimals from a ledger row.
    """
    d_val = None
    c_val = None
    if isinstance(row, dict):
        d_val = row.get("Debet") or row.get("debit") or row.get("Debet €")
        c_val = row.get("Kredit") or row.get("credit") or row.get("Kredit €")
    else:
        d_val = getattr(row, "debit", None) or getattr(row, "Debet", None)
        c_val = getattr(row, "credit", None) or getattr(row, "Kredit", None)

    def parse_decimal_val(v):
        if v is None:
            return Decimal("0.00")
        if isinstance(v, Decimal):
            return v
        if isinstance(v, (int, float)):
            return Decimal(str(v))
        if isinstance(v, str):
            cleaned = v.replace(",", ".").replace("\xa0", "").strip()
            if not cleaned:
                return Decimal("0.00")
            try:
                return Decimal(cleaned)
            except InvalidOperation:
                return Decimal("0.00")
        return Decimal("0.00")

    return parse_decimal_val(d_val), parse_decimal_val(c_val)


def get_balance_contribution(account_number, debit, credit):
    """
    Calculates the balance contribution based on the account type:
    - Asset (starts with 1): Debet - Kredit
    - Liability/Equity (starts with 2): Kredit - Debet
    - Revenue (starts with 3 or 9): Kredit - Debet
    - Expense (starts with 4-8): Debet - Kredit
    """
    acc_str = str(account_number)
    if not acc_str:
        return debit - credit

    first_char = acc_str[0]
    if first_char == "1":
        return debit - credit
    elif first_char == "2" or first_char in ("3", "9"):
        return credit - debit
    elif first_char in ("4", "5", "6", "7", "8"):
        return debit - credit
    else:
        # Fallback
        return debit - credit


def calculate_item_value(item_str, ledger_rows, prev_ledger_rows):
    """
    Parses a single account/range item (e.g. s200, E200..205, e2371)
    and sums the corresponding values from the active ledger rows.
    """
    match = re.match(r"^([sdetSDET]?)(\d+)(?:\.\.(\d+))?$", item_str.strip())
    if not match:
        return Decimal("0.00")

    prefix = match.group(1) or "e"  # default is end balance 'e'
    start_acc = int(match.group(2))
    end_acc = int(match.group(3)) if match.group(3) else start_acc

    # Choose rows based on uppercase (prev year) or lowercase (current year)
    is_prev = prefix in ["S", "D", "E", "T"]
    rows = prev_ledger_rows if is_prev else ledger_rows
    if not rows:
        return Decimal("0.00")

    prefix_lower = prefix.lower()
    if prefix_lower == "t":
        prefix_lower = "e"
    total_val = Decimal("0.00")

    for row in rows:
        acc = get_account_number(row)
        if acc is not None and start_acc <= acc <= end_acc:
            debit, credit = get_debit_credit(row)

            # Check description or voucher code to see if it's opening/alkusaldo
            tosite = ""
            selite = ""
            if isinstance(row, dict):
                tosite = str(row.get("Tosite") or row.get("voucher_id") or "")
                selite = str(row.get("Selite") or row.get("description") or "")
            else:
                tosite = str(
                    getattr(row, "Tosite", None)
                    or getattr(row, "voucher_id", None)
                    or ""
                )
                selite = str(
                    getattr(row, "Selite", None)
                    or getattr(row, "description", None)
                    or ""
                )

            is_opening = (
                tosite.startswith("AS")
                or "alkusaldo" in selite.lower()
                or "alkusaldot" in selite.lower()
            )
            contrib = get_balance_contribution(acc, debit, credit)

            if prefix_lower == "s":
                if is_opening:
                    total_val += contrib
            elif prefix_lower == "d":
                if not is_opening:
                    total_val += contrib
            else:
                total_val += contrib

    return total_val


def format_pl_table_text(ledger_rows, config, prev_ledger_rows=None):
    balances = {}
    for row in ledger_rows:
        acc = get_account_number(row)
        if acc is None:
            continue
        acc_str = str(acc)
        debit, credit = get_debit_credit(row)
        contrib = get_balance_contribution(acc, debit, credit)

        acc_name = ""
        if isinstance(row, dict):
            acc_name = row.get("Tilin nimi") or row.get("account_name") or ""
        else:
            acc_name = (
                getattr(row, "Tilin nimi", None)
                or getattr(row, "account_name", None)
                or ""
            )

        balances.setdefault(acc_str, {"name": acc_name, "balance": Decimal("0.00"), "prev_balance": Decimal("0.00")})
        balances[acc_str]["balance"] += contrib

    # Accumulate previous year
    has_prev = False
    if prev_ledger_rows:
        has_prev = True
        for row in prev_ledger_rows:
            acc = get_account_number(row)
            if acc is None:
                continue
            acc_str = str(acc)
            debit, credit = get_debit_credit(row)
            contrib = get_balance_contribution(acc, debit, credit)

            acc_name = ""
            if isinstance(row, dict):
                acc_name = row.get("Tilin nimi") or row.get("account_name") or ""
            else:
                acc_name = (
                    getattr(row, "Tilin nimi", None)
                    or getattr(row, "account_name", None)
                    or ""
                )

            balances.setdefault(acc_str, {"name": acc_name, "balance": Decimal("0.00"), "prev_balance": Decimal("0.00")})
            balances[acc_str]["prev_balance"] += contrib

    decimal_sep = config.get("decimal_separator", ",")

    def fmt(val):
        s = f"{val:.2f}"
        if decimal_sep != ".":
            s = s.replace(".", decimal_sep)
        return s

    def fmt_line(label, val, prev_val, acc=""):
        acc_part = f"  {acc} " if acc else "  "
        lbl = f"{acc_part}{label}"
        lbl_padded = f"{lbl:<35}"
        if has_prev:
            return f"{lbl_padded} : {fmt(val):>10} € | {fmt(prev_val):>10} €"
        else:
            return f"{lbl_padded} : {fmt(val):>10} €"

    lines = []
    lines.append("TULOSLASKELMA")
    lines.append("=" * 40)

    def _num(acc):
        return int(acc) if str(acc).isdigit() else -1

    # Tilivälit samat kuin reports.calculate_pl_from_journal_rows:ssa.
    categories = [
        ("LIIKEVAIHTO", "3"),
        ("MATERIAALIT JA PALVELUT", "4"),
        ("HENKILÖSTÖKULUT", ("5", "6")),
        ("LIIKETOIMINNAN MUUT KULUT", ("7", "8")),
        ("RAHOITUSTUOTOT JA -KULUT", lambda a: 9000 <= _num(a) < 9700),
        ("TILINPÄÄTÖSSIIRROT", lambda a: 9700 <= _num(a) < 9900),
        ("TULOVEROT", lambda a: _num(a) >= 9900),
    ]
    # Näiden tilien saldo on jo tuloslaskelman etumerkillä (tuotto +, kulu -).
    signed_categories = (
        "LIIKEVAIHTO",
        "RAHOITUSTUOTOT JA -KULUT",
        "TILINPÄÄTÖSSIIRROT",
        "TULOVEROT",
    )

    total_tulos = Decimal("0.00")
    total_tulos_prev = Decimal("0.00")
    for cat_name, prefix in categories:
        cat_sum = Decimal("0.00")
        cat_sum_prev = Decimal("0.00")
        cat_lines = []
        for acc in sorted(balances.keys()):
            if callable(prefix):
                in_category = prefix(acc)
            else:
                in_category = acc.startswith(prefix)
            if in_category:
                val = balances[acc]["balance"]
                prev_val = balances[acc]["prev_balance"]
                if abs(val) > Decimal("0.001") or abs(prev_val) > Decimal("0.001"):
                    cat_sum += val
                    cat_sum_prev += prev_val
                    cat_lines.append(fmt_line(balances[acc]["name"], val, prev_val, acc))

        if cat_lines or abs(cat_sum) > Decimal("0.001") or abs(cat_sum_prev) > Decimal("0.001"):
            lines.append(f"\n{cat_name}:")
            lines.extend(cat_lines)
            lines.append(fmt_line(f"Yhteensä {cat_name}", cat_sum, cat_sum_prev))
            if cat_name in signed_categories:
                total_tulos += cat_sum
                total_tulos_prev += cat_sum_prev
            else:
                total_tulos -= cat_sum
                total_tulos_prev -= cat_sum_prev

    lines.append("\n" + "=" * 40)
    lines.append(fmt_line("TILIKAUDEN TULOS", total_tulos, total_tulos_prev))
    return "\n".join(lines)


def format_bs_table_text(ledger_rows, config, prev_ledger_rows=None):
    balances = {}
    for row in ledger_rows:
        acc = get_account_number(row)
        if acc is None:
            continue
        acc_str = str(acc)
        debit, credit = get_debit_credit(row)
        contrib = get_balance_contribution(acc, debit, credit)

        acc_name = ""
        if isinstance(row, dict):
            acc_name = row.get("Tilin nimi") or row.get("account_name") or ""
        else:
            acc_name = (
                getattr(row, "Tilin nimi", None)
                or getattr(row, "account_name", None)
                or ""
            )

        balances.setdefault(acc_str, {"name": acc_name, "balance": Decimal("0.00"), "prev_balance": Decimal("0.00")})
        balances[acc_str]["balance"] += contrib

    # Accumulate previous year
    has_prev = False
    if prev_ledger_rows:
        has_prev = True
        for row in prev_ledger_rows:
            acc = get_account_number(row)
            if acc is None:
                continue
            acc_str = str(acc)
            debit, credit = get_debit_credit(row)
            contrib = get_balance_contribution(acc, debit, credit)

            acc_name = ""
            if isinstance(row, dict):
                acc_name = row.get("Tilin nimi") or row.get("account_name") or ""
            else:
                acc_name = (
                    getattr(row, "Tilin nimi", None)
                    or getattr(row, "account_name", None)
                    or ""
                )

            balances.setdefault(acc_str, {"name": acc_name, "balance": Decimal("0.00"), "prev_balance": Decimal("0.00")})
            balances[acc_str]["prev_balance"] += contrib

    decimal_sep = config.get("decimal_separator", ",")

    def fmt(val):
        s = f"{val:.2f}"
        if decimal_sep != ".":
            s = s.replace(".", decimal_sep)
        return s

    def fmt_line(label, val, prev_val, acc=""):
        acc_part = f"  {acc} " if acc else "  "
        lbl = f"{acc_part}{label}"
        lbl_padded = f"{lbl:<35}"
        if has_prev:
            return f"{lbl_padded} : {fmt(val):>10} € | {fmt(prev_val):>10} €"
        else:
            return f"{lbl_padded} : {fmt(val):>10} €"

    lines = []
    lines.append("TASE")
    lines.append("=" * 40)

    # Assets
    lines.append("\nVASTAAVAA (Assets):")
    total_assets = Decimal("0.00")
    total_assets_prev = Decimal("0.00")
    for acc in sorted(balances.keys()):
        if acc.startswith("1"):
            val = balances[acc]["balance"]
            prev_val = balances[acc]["prev_balance"]
            if abs(val) > Decimal("0.001") or abs(prev_val) > Decimal("0.001"):
                total_assets += val
                total_assets_prev += prev_val
                lines.append(fmt_line(balances[acc]["name"], val, prev_val, acc))
    lines.append(fmt_line("Vastaavaa yhteensä", total_assets, total_assets_prev))

    # Liabilities & Equity
    lines.append("\nVASTATTAVAA (Liabilities & Equity):")
    total_liabilities = Decimal("0.00")
    total_liabilities_prev = Decimal("0.00")
    for acc in sorted(balances.keys()):
        if acc.startswith("2"):
            val = balances[acc]["balance"]
            prev_val = balances[acc]["prev_balance"]
            if abs(val) > Decimal("0.001") or abs(prev_val) > Decimal("0.001"):
                total_liabilities += val
                total_liabilities_prev += prev_val
                lines.append(fmt_line(balances[acc]["name"], val, prev_val, acc))

    # Show net profit if not closed to equity
    revenue = Decimal("0.00")
    expenses = Decimal("0.00")
    financial = Decimal("0.00")
    revenue_prev = Decimal("0.00")
    expenses_prev = Decimal("0.00")
    financial_prev = Decimal("0.00")
    for acc in balances:
        val = balances[acc]["balance"]
        val_prev = balances[acc]["prev_balance"]
        if acc.startswith("3"):
            revenue += val
            revenue_prev += val_prev
        elif acc.startswith(("4", "5", "6", "7", "8")):
            expenses += val
            expenses_prev += val_prev
        elif acc.startswith("9"):
            financial += val
            financial_prev += val_prev

    net_profit = revenue - expenses + financial
    net_profit_prev = revenue_prev - expenses_prev + financial_prev
    if (abs(net_profit) > Decimal("0.001") and "2371" not in balances) or (
        abs(net_profit_prev) > Decimal("0.001") and "2371" not in balances
    ):
        lines.append(fmt_line("Tilikauden voitto/tappio", net_profit, net_profit_prev, "2371"))
        total_liabilities += net_profit
        total_liabilities_prev += net_profit_prev

    lines.append(fmt_line("Vastattavaa yhteensä", total_liabilities, total_liabilities_prev))
    return "\n".join(lines)


def process_tags(template_text, active_tags):
    lines = template_text.split("\n")
    output = []
    is_active = True

    for line in lines:
        stripped = line.strip()
        if not stripped:
            if is_active:
                output.append(line)
            continue

        if stripped.startswith("##"):
            is_active = True
            output.append(line)
            continue

        if stripped.startswith("#"):
            parts = stripped[1:].split()
            conditions = []
            for part in parts:
                if re.match(r"^-?[a-zA-Z0-9_]+$", part):
                    conditions.append(part)
                else:
                    break

            if not conditions:
                is_active = True
            else:
                line_active = True
                for cond in conditions:
                    if cond.startswith("-"):
                        tag = cond[1:]
                        if tag in active_tags:
                            line_active = False
                            break
                    else:
                        tag = cond
                        if tag not in active_tags:
                            line_active = False
                            break
                is_active = line_active
            continue

        if is_active:
            output.append(line)

    return "\n".join(output)


UNSIGNED_DATE = "__.__.____"


def statement_date(config, year) -> str:
    """Tilinpäätöksen laatimispäivä tilikaudelle.

    Luetaan configin kohdasta tilinpaatos_laadittu {"2025": "2026-06-17"}.
    Aiemmin oletus oli tämä päivä, jolloin jokainen uudelleenmuodostus muutti
    jo allekirjoitetun ja PRH:lle lähetetyn tilinpäätöksen laatimispäivän.
    Ilman merkintää palautetaan täytettävä kenttä.
    """
    dated = (config.get("tilinpaatos_laadittu") or {}).get(str(year))
    if dated:
        try:
            return datetime.date.fromisoformat(str(dated)).strftime("%d.%m.%Y")
        except ValueError:
            return str(dated)
    return config.get("tilinpaatos_pvm") or UNSIGNED_DATE


def generate_statement(
    ledger_rows,
    template_text,
    config,
    year,
    company_name,
    business_id,
    prev_ledger_rows=None,
):
    """
    Parses template_text and replaces metadata placeholders, company details,
    conditional blocks, and Kitsas-compatible account ranges/sums.
    """
    if template_text is None:
        template_text = ""

    if config is None:
        config = {}

    company_form = config.get("company_form", "oy")
    kotipaikka = config.get("kotipaikka", "Helsinki")
    pvm_str = statement_date(config, year)
    kayttaja = config.get("kayttaja_nimi", "Hallitus")
    pers_avg = config.get("personnel_average", 0)

    # Resolve active tags
    active_tags = config.get("tilinpaatos_tags")
    if active_tags is None:
        if company_form == "oy":
            active_tags = [
                "MIKRO",
                "HENKILOSTO",
                "oypaaoma",
                "jakokelpoinen",
                "sahko",
                "laatija",
                "ayeiosinko",
                "oyeiosinko",
            ]
        else:
            active_tags = ["MIKRO", "HENKILOSTO", "tmipaaoma", "sahko", "laatija"]

    # 1. Process tag directives starting with '#'
    template_text = process_tags(template_text, active_tags)

    # 2. Process ?muoto=... conditional blocks
    def replace_form_block(match):
        block_form = match.group(1).strip()
        content = match.group(2)
        if block_form == company_form:
            return content
        return ""

    template_text = re.sub(
        r"\?muoto=([a-zA-Z0-9]+)\n(.*?)\n\?",
        replace_form_block,
        template_text,
        flags=re.DOTALL,
    )

    # 3. Process @? ... @? conditional blocks based on account values
    def replace_conditional(match):
        cond_items = match.group(1).split()
        block_content = match.group(2)
        total_cond = Decimal("0.00")
        for item in cond_items:
            if re.match(r"^([sdetSDET]?)(\d+)(?:\.\.(\d+))?$", item):
                total_cond += calculate_item_value(item, ledger_rows, prev_ledger_rows)
        if abs(total_cond) > Decimal("0.01"):
            return block_content
        return ""

    template_text = re.sub(
        r"@\?\s+([^\n]+)\n(.*?)\n@\?",
        replace_conditional,
        template_text,
        flags=re.DOTALL,
    )

    # 4. Replace @tulos/...@ and @tase/...@ placeholders
    template_text = re.sub(
        r"@tulos/[a-zA-Z0-9_!]+!TULOSLASKELMA\s*\(TILINPÄÄTÖS\)@",
        lambda m: format_pl_table_text(ledger_rows, config, prev_ledger_rows),
        template_text,
    )
    template_text = re.sub(
        r"@tase/[a-zA-Z0-9_!]+!TASE\s*\(TILINPÄÄTÖS\)@",
        lambda m: format_bs_table_text(ledger_rows, config, prev_ledger_rows),
        template_text,
    )

    # 5. Replace @henkilosto@ placeholder
    template_text = template_text.replace("@henkilosto@", str(pers_avg))

    # 6. Replace date/meta placeholders
    if str(year) == "2025":
        alkupvm = "12.02.2025"
    else:
        alkupvm = f"01.01.{year}"
    loppupvm = f"31.12.{year}"
    prev_year = str(int(year) - 1)
    ed_loppupvm = f"31.12.{prev_year}"

    meta_replacements = {
        "company_name": company_name,
        "business_id": business_id,
        "year": year,
        "kausi.loppupvm": loppupvm,
        "edkausi.loppupvm": ed_loppupvm,
        "alkupvm": alkupvm,
        "loppupvm": loppupvm,
        "kotipaikka": kotipaikka,
        "pvm": pvm_str,
        "kayttaja.nimi": kayttaja,
    }

    for key, val in meta_replacements.items():
        pattern = r"\{\{\s*" + re.escape(key) + r"\s*\}\}"
        template_text = re.sub(
            pattern, str(val) if val is not None else "", template_text
        )

    # 7. Replace brackets holding account values/sums (e.g. {{e200..205}}, {{E200..205}}, {{s200}}, etc.)
    # Support space-separated list inside brackets: {{e2251..226 e2371}}
    def replace_bracket_tag(match):
        inner = match.group(1).strip()
        items = inner.split()
        if not items:
            return "0,00"

        total_sum = Decimal("0.00")
        is_all_digits = True
        for item in items:
            if re.match(r"^([sdetSDET]?)(\d+)(?:\.\.(\d+))?$", item):
                total_sum += calculate_item_value(item, ledger_rows, prev_ledger_rows)
            else:
                is_all_digits = False

        if not is_all_digits:
            return match.group(0)

        decimal_sep = config.get("decimal_separator", ",")
        formatted_val = f"{total_sum:.2f}"
        if decimal_sep != ".":
            formatted_val = formatted_val.replace(".", decimal_sep)

        return formatted_val

    # Replace bracket tags
    template_text = re.sub(
        r"\{\{\s*([^\}]+)\s*\}\}", replace_bracket_tag, template_text
    )

    return template_text


def export_statement_pdf(
    statement_text,
    pdf_path,
    year,
    company_name="Esimerkki Yritys Oy",
    business_id="1234567-8",
    address="",
    kotipaikka="",
):
    """
    Renders the plain-text financial statement as a structured, paginated PDF document.
    """
    import re

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import (
        PageBreak,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    # Margins and document initialization
    margin = 54
    doc = SimpleDocTemplate(
        pdf_path,
        pagesize=A4,
        rightMargin=margin,
        leftMargin=margin,
        topMargin=margin + 20, # Extra space for running header
        bottomMargin=margin,
    )

    # Determine if comparison column exists
    has_prev = "|" in statement_text

    # Tilikauden rajapäivät ja säilytysaika tulevat tilikausimäärittelystä.
    # Tässä oli aiemmin yksi kovakoodattu if-haara tilikaudelle 2025, joka
    # alkoi 12.2.2025 eikä vuodenvaihteesta - eli poikkeus oli jo olemassa,
    # se oli vain kirjoitettu yhteen paikkaan eikä ollut minkään muun koodin
    # tiedossa. Säilytysvuosi lasketaan tilikauden päättymisvuodesta, ei sen
    # nimestä.
    from fiscal_year import (
        BOOK_RETENTION_YEARS_DEFAULT,
        format_period,
        retention_deadline,
    )

    kausi_str = format_period(str(year))
    retention_year = str(retention_deadline(str(year), BOOK_RETENTION_YEARS_DEFAULT).year)

    # Styling helper variables
    normal_style = ParagraphStyle(
        "NotesNormal",
        fontName="Helvetica",
        fontSize=9,
        leading=13,
        textColor=colors.HexColor("#2D3748")
    )
    bold_style = ParagraphStyle(
        "NotesBold",
        fontName="Helvetica-Bold",
        fontSize=9,
        leading=13,
        textColor=colors.HexColor("#1A365D")
    )
    header_style = ParagraphStyle(
        "NotesHeader",
        fontName="Helvetica-Bold",
        fontSize=11,
        leading=15,
        textColor=colors.HexColor("#1A365D"),
        spaceBefore=10,
        spaceAfter=6
    )
    sec_title_style = ParagraphStyle(
        "SecTitle",
        fontName="Helvetica-Bold",
        fontSize=16,
        leading=20,
        textColor=colors.HexColor("#1A365D"),
        spaceAfter=15
    )

    # 1. Page 1: Cover Page
    cover_story = []
    cover_story.append(Spacer(1, 150))
    
    title_style = ParagraphStyle(
        "CoverTitle",
        fontName="Helvetica-Bold",
        fontSize=32,
        leading=38,
        alignment=1, # Center
        textColor=colors.HexColor("#1A365D"),
        spaceAfter=30
    )
    company_style = ParagraphStyle(
        "CoverCompany",
        fontName="Helvetica-Bold",
        fontSize=20,
        leading=24,
        alignment=1, # Center
        textColor=colors.HexColor("#2D3748"),
        spaceAfter=15
    )
    meta_style = ParagraphStyle(
        "CoverMeta",
        fontName="Helvetica",
        fontSize=12,
        leading=16,
        alignment=1, # Center
        textColor=colors.HexColor("#4A5568"),
        spaceAfter=10
    )
    
    cover_story.append(Paragraph("TILINPÄÄTÖS", title_style))
    cover_story.append(Paragraph(company_name, company_style))
    cover_story.append(Paragraph(f"Y-tunnus: {business_id}", meta_style))
    cover_story.append(Paragraph(kausi_str, meta_style))
    
    cover_story.append(Spacer(1, 200))
    
    retention_style = ParagraphStyle(
        "CoverRetention",
        fontName="Helvetica-Oblique",
        fontSize=10,
        leading=14,
        alignment=1, # Center
        textColor=colors.HexColor("#718096")
    )
    cover_story.append(Paragraph(
        f"Tämä tilinpäätös on säilytettävä 31.12.{retention_year} asti (10 vuotta tilikauden päättymisestä).",
        retention_style
    ))

    # 2. Page 2: Table of Contents
    toc_story = []
    toc_story.append(Spacer(1, 40))
    
    h1_style = ParagraphStyle(
        "SectionHeader",
        fontName="Helvetica-Bold",
        fontSize=18,
        leading=22,
        textColor=colors.HexColor("#1A365D"),
        spaceAfter=20
    )
    toc_story.append(Paragraph(f"Tilinpäätös tilikaudelta {kausi_str}", h1_style))
    
    h2_style = ParagraphStyle(
        "SubSectionHeader",
        fontName="Helvetica-Bold",
        fontSize=14,
        leading=18,
        textColor=colors.HexColor("#2D3748"),
        spaceAfter=15
    )
    toc_story.append(Paragraph("Sisällysluettelo", h2_style))
    
    toc_data = [
        ["Tase", "..................................................................................................................................", "1"],
        ["Tuloslaskelma", "..................................................................................................................................", "2"],
        ["Tilinpäätöksen liitetiedot", "..................................................................................................................................", "3"],
        ["Tilinpäätöksen allekirjoitus", "..................................................................................................................................", "4"],
        ["Luettelo kirjanpidoista ja aineistoista", "..................................................................................................................................", "5"]
    ]
    
    toc_table_rows = []
    for row in toc_data:
        label = row[0]
        dots = row[1]
        p_num = row[2]
        
        lbl_style = ParagraphStyle("TOCLabel", fontName="Helvetica", fontSize=10, leading=14, textColor=colors.HexColor("#2D3748"))
        dot_style = ParagraphStyle("TOCDots", fontName="Helvetica", fontSize=10, leading=14, textColor=colors.HexColor("#A0AEC0"))
        num_style = ParagraphStyle("TOCNum", fontName="Helvetica", fontSize=10, leading=14, alignment=2, textColor=colors.HexColor("#2D3748"))
        
        toc_table_rows.append([
            Paragraph(label, lbl_style),
            Paragraph(dots, dot_style),
            Paragraph(p_num, num_style)
        ])
        
    toc_table = Table(toc_table_rows, colWidths=[180, 287, 20])
    toc_story.append(toc_table)
    toc_story.append(Spacer(1, 40))
    
    notes_style = ParagraphStyle(
        "TOCNotes",
        fontName="Helvetica",
        fontSize=9,
        leading=13,
        textColor=colors.HexColor("#4A5568"),
        spaceAfter=6
    )
    toc_story.append(Paragraph("<b>Säilytysajat:</b>", notes_style))
    toc_story.append(Paragraph(f"&bull; Tilinpäätös on säilytettävä 31.12.{retention_year} asti (10 vuotta tilikauden päättymisestä).", notes_style))
    toc_story.append(Paragraph(f"&bull; Tilikauden tositeaineisto on säilytettävä 31.12.{int(retention_year)-4} asti (6 vuotta sen vuoden lopusta, jonka aikana tilikausi on päättynyt).", notes_style))
    toc_story.append(Paragraph("&bull; Tilinpäätöksen laatija: Hallitus", notes_style))
    
    toc_story.append(Spacer(1, 40))
    
    contact_header_style = ParagraphStyle(
        "ContactHeader",
        fontName="Helvetica-Bold",
        fontSize=10,
        leading=14,
        textColor=colors.HexColor("#1A365D"),
        spaceAfter=4
    )
    toc_story.append(Paragraph("Yrityksen tiedot ja yhteystiedot", contact_header_style))
    
    contact_data = [
        [Paragraph("<b>Toiminimi:</b>", notes_style), Paragraph(company_name, notes_style), Paragraph("<b>Y-tunnus:</b>", notes_style), Paragraph(business_id, notes_style)],
        [Paragraph("<b>Postiosoite:</b>", notes_style), Paragraph(address, notes_style), Paragraph("<b>Kotipaikka:</b>", notes_style), Paragraph(kotipaikka, notes_style)],
    ]
    contact_table = Table(contact_data, colWidths=[90, 150, 90, 157])
    toc_story.append(contact_table)

    # Parse sections out of the statement text
    raw_sections = statement_text.split("##")
    sections = {}
    for sec in raw_sections:
        if not sec.strip():
            continue
        lines = sec.split("\n")
        sec_name = lines[0].strip()
        sec_content = "\n".join(lines[1:])
        sections[sec_name] = sec_content

    # Extract Kirjanpito split
    kirjanpito_text = sections.get("Kirjanpito", "")
    allekirjoitus_split = re.split(r"<h2>Allekirjoitukset</h2>|<h\d>\s*Allekirjoitukset\s*</h\d>", kirjanpito_text, flags=re.IGNORECASE)
    kirjanpitoaineisto_text = allekirjoitus_split[0]
    allekirjoitukset_text = allekirjoitus_split[1] if len(allekirjoitus_split) > 1 else ""

    # Helper function to flush table rows to story
    def flush_table_to_story(story_list, table_data, col_widths=(327, 80, 80)):
        if not table_data:
            return
        table_rows = []
        table_styles = [
            ('VALIGN', (0,0), (-1,-1), 'BOTTOM'),
            ('BOTTOMPADDING', (0,0), (-1,-1), 1),
            ('TOPPADDING', (0,0), (-1,-1), 1),
        ]
        
        for idx, r in enumerate(table_data):
            c0 = r["col0"]
            c1 = r["col1"]
            c2 = r["col2"]
            
            f_name = "Helvetica-Bold" if r["is_bold"] else "Helvetica"
            
            # Indent account lines
            indent = ""
            if re.match(r"^\d{4}\s+", c0):
                indent = "&nbsp;&nbsp;&nbsp;&nbsp;"
                
            p_style = ParagraphStyle(
                f"RowLabel_{idx}_{id(story_list)}",
                fontName=f_name,
                fontSize=9,
                leading=11,
                leftIndent=15 if indent else 0,
                textColor=colors.HexColor("#1A365D" if r["is_bold"] else "#2D3748")
            )
            
            p_val = ParagraphStyle(
                f"RowVal_{idx}_{id(story_list)}",
                fontName=f_name,
                fontSize=9,
                leading=11,
                alignment=2, # Right
                textColor=colors.HexColor("#1A365D" if r["is_bold"] else "#2D3748")
            )
            
            col0_para = Paragraph(f"{indent}{c0}", p_style)
            col1_para = Paragraph(c1, p_val)
            col2_para = Paragraph(c2, p_val)
            
            table_rows.append([col0_para, col1_para, col2_para])
            
            if r["is_bold"]:
                table_styles.append(('LINEABOVE', (0, idx), (-1, idx), 0.5, colors.HexColor("#CBD5E1")))
                table_styles.append(('LINEBELOW', (0, idx), (-1, idx), 0.5, colors.HexColor("#CBD5E1")))
                table_styles.append(('TOPPADDING', (0, idx), (-1, idx), 3))
                table_styles.append(('BOTTOMPADDING', (0, idx), (-1, idx), 3))
                
        t = Table(table_rows, colWidths=col_widths, style=TableStyle(table_styles))
        story_list.append(t)
        story_list.append(Spacer(1, 4))
        table_data.clear()

    # Helper function to parse rows from statement text
    def parse_financial_table_rows(text):
        rows = []
        pattern = r"^\s*(.*?)\s*:\s*([^|:\n]+)(?:\|\s*([^|\n]+))?$"
        for line in text.split("\n"):
            line_stripped = line.strip()
            if not line_stripped:
                continue
            if line_stripped in ("TASE", "TULOSLASKELMA") or re.match(r"^=+$", line_stripped):
                continue
            match = re.match(pattern, line_stripped)
            if match:
                col0 = match.group(1).strip()
                col1 = match.group(2).strip()
                col2 = match.group(3).strip() if match.group(3) else ""
                is_bold = (
                    "yhteensä" in col0.lower() 
                    or "tulos" in col0.lower() 
                    or col0.isupper()
                )
                rows.append({
                    "type": "row",
                    "col0": col0,
                    "col1": col1,
                    "col2": col2,
                    "is_bold": is_bold
                })
            else:
                if line_stripped.endswith(":") or line_stripped.isupper():
                    rows.append({
                        "type": "header",
                        "text": line_stripped.rstrip(":")
                    })
                else:
                    rows.append({
                        "type": "text",
                        "text": line_stripped
                    })
        return rows

    # Helper function to parse HTML and tables in notes
    def parse_html_tables_to_flowables(text, normal_style, bold_style, header_style):
        parts = re.split(r"(<table.*?>.*?</table>)", text, flags=re.DOTALL | re.IGNORECASE)
        flowables = []
        for part in parts:
            part_stripped = part.strip()
            if not part_stripped:
                continue
            if part_stripped.lower().startswith("<table"):
                rows_data = []
                tr_matches = re.findall(r"<tr.*?>(.*?)</tr>", part_stripped, flags=re.DOTALL | re.IGNORECASE)
                table_styles = [
                    ('VALIGN', (0,0), (-1,-1), 'MIDDLE'),
                    ('BOTTOMPADDING', (0,0), (-1,-1), 3),
                    ('TOPPADDING', (0,0), (-1,-1), 3),
                ]
                for r_idx, tr in enumerate(tr_matches):
                    cells = re.findall(r"<(td|th)[^>]*>(.*?)</\1>", tr, flags=re.DOTALL | re.IGNORECASE)
                    row_cells = []
                    for c_idx, (tag, content) in enumerate(cells):
                        content_clean = re.sub(r"<[^>]+>", "", content).replace("&nbsp;", " ").strip()
                        is_header = tag.lower() == "th" or "<b>" in content.lower() or "<strong>" in content.lower()
                        cell_font = "Helvetica-Bold" if is_header else "Helvetica"
                        cell_align = 2 if c_idx > 0 else 0
                        cell_style = ParagraphStyle(
                            f"Cell_{r_idx}_{c_idx}_{id(flowables)}",
                            fontName=cell_font,
                            fontSize=9,
                            leading=11,
                            alignment=cell_align,
                            textColor=colors.HexColor("#1A365D" if is_header else "#2D3748")
                        )
                        row_cells.append(Paragraph(content_clean, cell_style))
                    if row_cells:
                        rows_data.append(row_cells)
                if rows_data:
                    num_cols = max(len(r) for r in rows_data)
                    for r in rows_data:
                        while len(r) < num_cols:
                            r.append(Paragraph("", normal_style))
                    if num_cols == 3:
                        col_widths = [327, 80, 80]
                    elif num_cols == 2:
                        col_widths = [243, 244]
                    else:
                        col_widths = [487 / num_cols] * num_cols
                    table_styles.append(('LINEBELOW', (0, 0), (-1, 0), 0.5, colors.HexColor("#CBD5E1")))
                    table_styles.append(('LINEBELOW', (0, -1), (-1, -1), 0.5, colors.HexColor("#CBD5E1")))
                    t = Table(rows_data, colWidths=col_widths, style=TableStyle(table_styles))
                    flowables.append(t)
                    flowables.append(Spacer(1, 6))
            else:
                sub_parts = re.split(r"<p>|<br/>|<br>|\n", part_stripped)
                for sp in sub_parts:
                    sp_clean = sp.strip()
                    if not sp_clean:
                        continue
                    sp_clean = re.sub(r"</p>|</li>|</ul>|</ol>|<ul>|<ol>", "", sp_clean)
                    sp_clean = sp_clean.replace("<li>", " &bull; ")
                    h_match = re.match(r"<h(\d)>(.*?)</h\1>", sp_clean, flags=re.IGNORECASE)
                    if h_match:
                        flowables.append(Paragraph(h_match.group(2).strip(), header_style))
                        flowables.append(Spacer(1, 4))
                    else:
                        sp_clean = re.sub(r"<[^>]+>", "", sp_clean)
                        if sp_clean:
                            flowables.append(Paragraph(sp_clean, normal_style))
                            flowables.append(Spacer(1, 4))
        return flowables

    # Assemble the document flow
    story = []
    
    # 1. Cover
    story.extend(cover_story)
    story.append(PageBreak())

    # 2. Table of Contents
    story.extend(toc_story)
    story.append(PageBreak())

    # 3. Tase
    tase_story = []
    tase_story.append(Spacer(1, 10))
    tase_story.append(Paragraph("Tase", sec_title_style))
    col1_hdr = f"31.12.{year}"
    col2_hdr = f"31.12.{int(year)-1}" if has_prev else ""
    
    th_style = ParagraphStyle("THVal", fontName="Helvetica-Bold", fontSize=9, leading=11, alignment=2, textColor=colors.HexColor("#1A365D"))
    th_label_style = ParagraphStyle("THLbl", fontName="Helvetica-Bold", fontSize=9, leading=11, textColor=colors.HexColor("#1A365D"))
    
    hdr_table = Table([[Paragraph("", th_label_style), Paragraph(col1_hdr, th_style), Paragraph(col2_hdr, th_style)]], colWidths=[327, 80, 80])
    tase_story.append(hdr_table)
    tase_story.append(Spacer(1, 4))

    tase_text = sections.get("Raportit", "")
    tase_rows = parse_financial_table_rows(tase_text)
    current_table_data = []
    for item in tase_rows:
        if item["type"] == "row":
            current_table_data.append(item)
        else:
            if current_table_data:
                flush_table_to_story(tase_story, current_table_data, [327, 80, 80])
            if item["type"] == "header":
                h_style = ParagraphStyle("TaseH", fontName="Helvetica-Bold", fontSize=10, leading=14, textColor=colors.HexColor("#1A365D"), spaceBefore=8, spaceAfter=4)
                tase_story.append(Paragraph(item["text"], h_style))
            elif item["type"] == "text":
                t_style = ParagraphStyle("TaseT", fontName="Helvetica", fontSize=9, leading=13, textColor=colors.HexColor("#2D3748"))
                tase_story.append(Paragraph(item["text"], t_style))
                tase_story.append(Spacer(1, 4))
    if current_table_data:
        flush_table_to_story(tase_story, current_table_data, [327, 80, 80])
    story.extend(tase_story)
    story.append(PageBreak())

    # 4. Tuloslaskelma
    tulos_story = []
    tulos_story.append(Spacer(1, 10))
    tulos_story.append(Paragraph("Tuloslaskelma", sec_title_style))
    col1_hdr_pl = f"1.1.{year} - 31.12.{year}" if str(year) != "2025" else "12.02.2025 - 31.12.2025"
    col2_hdr_pl = f"1.1.{int(year)-1} - 31.12.{int(year)-1}" if has_prev else ""
    
    hdr_table_pl = Table([[Paragraph("", th_label_style), Paragraph(col1_hdr_pl, th_style), Paragraph(col2_hdr_pl, th_style)]], colWidths=[247, 120, 120])
    tulos_story.append(hdr_table_pl)
    tulos_story.append(Spacer(1, 4))

    tulos_text = sections.get("Tuloslaskelma", "")
    tulos_rows = parse_financial_table_rows(tulos_text)
    current_table_data = []
    for item in tulos_rows:
        if item["type"] == "row":
            current_table_data.append(item)
        else:
            if current_table_data:
                flush_table_to_story(tulos_story, current_table_data, [247, 120, 120])
            if item["type"] == "header":
                h_style = ParagraphStyle("TulosH", fontName="Helvetica-Bold", fontSize=10, leading=14, textColor=colors.HexColor("#1A365D"), spaceBefore=8, spaceAfter=4)
                tulos_story.append(Paragraph(item["text"], h_style))
            elif item["type"] == "text":
                t_style = ParagraphStyle("TulosT", fontName="Helvetica", fontSize=9, leading=13, textColor=colors.HexColor("#2D3748"))
                tulos_story.append(Paragraph(item["text"], t_style))
                tulos_story.append(Spacer(1, 4))
    if current_table_data:
        flush_table_to_story(tulos_story, current_table_data, [247, 120, 120])
    story.extend(tulos_story)
    story.append(PageBreak())

    # 5. Liitetiedot
    liitetiedot_story = []
    liitetiedot_story.append(Spacer(1, 10))
    liitetiedot_story.append(Paragraph("Tilinpäätöksen liitetiedot", sec_title_style))
    
    lt_text = sections.get("Liitetiedot", "")
    if lt_text.strip():
        liitetiedot_story.extend(parse_html_tables_to_flowables(lt_text, normal_style, bold_style, header_style))
        
    cap_section_key = None
    for k in sections:
        if "pääoma" in k.lower() or "oma pääoma" in k.lower():
            cap_section_key = k
            break
            
    if cap_section_key:
        cap_text = sections.get(cap_section_key, "")
        if cap_text.strip():
            liitetiedot_story.append(Paragraph(cap_section_key, header_style))
            liitetiedot_story.append(Spacer(1, 6))
            liitetiedot_story.extend(parse_html_tables_to_flowables(cap_text, normal_style, bold_style, header_style))
            
    if kirjanpitoaineisto_text.strip():
        liitetiedot_story.append(Paragraph("Kirjanpitoaineisto ja sen säilytys", header_style))
        liitetiedot_story.append(Spacer(1, 6))
        liitetiedot_story.extend(parse_html_tables_to_flowables(kirjanpitoaineisto_text, normal_style, bold_style, header_style))
        
    story.extend(liitetiedot_story)
    story.append(PageBreak())

    # 6. Allekirjoitukset
    allekirjoitus_story = []
    allekirjoitus_story.append(Spacer(1, 10))
    allekirjoitus_story.append(Paragraph("Tilinpäätöksen allekirjoitus", sec_title_style))
    if allekirjoitukset_text.strip():
        allekirjoitus_story.extend(parse_html_tables_to_flowables(allekirjoitukset_text, normal_style, bold_style, header_style))
    story.extend(allekirjoitus_story)
    story.append(PageBreak())

    # 7. Luettelo kirjanpidoista ja aineistoista
    luettelo_story = []
    luettelo_story.append(Spacer(1, 10))
    luettelo_story.append(Paragraph("Luettelo kirjanpidoista ja aineistoista", sec_title_style))
    luettelo_text = sections.get("Luettelo kirjanpidoista", "")
    if luettelo_text.strip():
        luettelo_story.extend(parse_html_tables_to_flowables(luettelo_text, normal_style, bold_style, header_style))
    story.extend(luettelo_story)

    # 8. Tilintarkastusmerkintä (if exists)
    tilintarkastus_text = sections.get("Tilintarkastus", "")
    if tilintarkastus_text.strip():
        story.append(PageBreak())
        tt_story = []
        tt_story.append(Spacer(1, 10))
        tt_story.append(Paragraph("Tilintarkastusmerkintä", sec_title_style))
        tt_story.extend(parse_html_tables_to_flowables(tilintarkastus_text, normal_style, bold_style, header_style))
        story.extend(tt_story)

    # Header and Footer draw callback
    def draw_page_decorations(canvas, doc):
        page_num = doc.page
        if page_num <= 2:
            return
        
        canvas.saveState()
        canvas.setFont("Helvetica", 9)
        canvas.setFillColor(colors.HexColor("#4A5568"))
        
        # Header text
        canvas.drawString(54, 842 - 36, company_name)
        canvas.drawString(54, 842 - 48, f"Y-tunnus: {business_id}")
        
        # Running page number (starts at 1 on page 3)
        display_page_num = str(page_num - 2)
        canvas.drawRightString(595 - 54, 842 - 36, display_page_num)
        
        # Horizontal thin line
        canvas.setStrokeColor(colors.HexColor("#CBD5E1"))
        canvas.setLineWidth(0.5)
        canvas.line(54, 842 - 54, 595 - 54, 842 - 54)
        canvas.restoreState()

    doc.build(story, onFirstPage=draw_page_decorations, onLaterPages=draw_page_decorations)
