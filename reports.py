import csv
from decimal import Decimal, InvalidOperation

from csv_safety import escape_cell, escape_row


def format_amount_fi(val):
    if val is None:
        return ""
    # Format to 2 decimal places with a comma as decimal separator
    return f"{val:.2f}".replace(".", ",")


def format_pct_change_str(cur_val, prev_val, is_pdf=False):
    if prev_val is None:
        return ""
    cur_d = cur_val if cur_val is not None else Decimal("0.00")
    prev_d = prev_val if prev_val is not None else Decimal("0.00")

    if abs(prev_d) < Decimal("0.009"):
        if abs(cur_d) > Decimal("0.009"):
            pct_txt = " (+100,0 %)" if cur_d > Decimal(0) else " (-100,0 %)"
        else:
            return ""
    else:
        pct = ((cur_d - prev_d) / abs(prev_d)) * Decimal("100.0")
        if abs(pct) < Decimal("0.05"):
            pct_txt = " (0,0 %)"
        else:
            sign = "+" if pct > Decimal(0) else ""
            pct_txt = f" ({sign}{pct:.1f} %)".replace(".", ",")

    if is_pdf:
        return f'<font color="#718096" size="8"> {pct_txt.strip()}</font>'
    return pct_txt


def format_amount_with_pct(val, cur_val=None, is_pdf=False):
    base_str = format_amount_fi(val)
    if not base_str or cur_val is None:
        return base_str
    pct_str = format_pct_change_str(cur_val, val, is_pdf=is_pdf)
    return f"{base_str}{pct_str}"


def _wrap_bold_euro(s):
    if not s:
        return ""
    if "<font" in s:
        parts = s.split("<font", 1)
        return f"<b>{parts[0].strip()}</b> <font{parts[1]}"
    return f"<b>{s}</b>"




def _is_tilinpaatossiirto(acc_num):
    """Tosi tileille 9700-9899 (tilinpäätössiirrot)."""
    return acc_num.isdigit() and 9700 <= int(acc_num) < 9900


def _is_rahoitus(acc_num):
    """Tosi tileille 9000-9699 (rahoitustuotot ja -kulut)."""
    return acc_num.isdigit() and 9000 <= int(acc_num) < 9700


def _is_tulovero(acc_num):
    """Tosi tileille 9900- (tuloverot)."""
    return acc_num.isdigit() and int(acc_num) >= 9900


def _rahoitus_sign(acc_num):
    """Rahoituskulut (9300-9699) näytetään negatiivisina, jotta erän tilit
    summautuvat sen nettoon (tuotot - kulut)."""
    return -1 if acc_num.isdigit() and 9300 <= int(acc_num) < 9700 else 1


def _presentation_groups(groups):
    """Lisää esitysryhmän RAHOITUSTUOTOT JA -KULUT (netto).

    calculate_pl_from_journal_rows laskee tuotot ja kulut erikseen; raportin
    otsikko haki aiemmin olematonta avainta ja näytti aina 0,00.
    """
    zero = Decimal("0.00")
    out = dict(groups or {})
    out["RAHOITUSTUOTOT JA -KULUT"] = out.get("RAHOITUSTUOTOT", zero) - out.get(
        "RAHOITUSKULUT", zero
    )
    return out


def _pl_subtotals(pl):
    """Välisummat: (tulos ennen tilinpäätössiirtoja ja veroja, tilikauden tulos)."""
    zero = Decimal("0.00")
    pl = pl or {}
    groups = pl.get("groups", {}) or {}
    tulos = pl.get("tulos", zero)
    before = tulos + groups.get("TILINPÄÄTÖSSIIRROT", zero) + groups.get("TULOVEROT", zero)
    return before, tulos


def calculate_pl_from_journal_rows(journal_rows, account_names=None):
    """
    Calculates P&L groups, account balances, EBIT (liikevoitto) and net profit (tulos) from any journal rows.
    """
    if account_names is None:
        account_names = {}
    pl_groups = {
        "LIIKEVAIHTO": Decimal("0.00"),
        "MATERIAALIT JA PALVELUT": Decimal("0.00"),
        "HENKILÖSTÖKULUT": Decimal("0.00"),
        "LIIKETOIMINNAN MUUT KULUT": Decimal("0.00"),
        "RAHOITUSTUOTOT": Decimal("0.00"),
        # Rahoituskulut ja tuloverot puuttuivat kokonaan: elif-ketju päättyi
        # ehtoon 9000 <= num < 9900, joten tilit 9900-9999 (tuloverot) eivät
        # päätyneet ryhmiin eivätkä tililistaan - mutta säilyivät taseessa,
        # jolloin tase lakkasi täsmäämästä. Tilit 9300-9690 taas ovat
        # korkokuluja ja arvonalentumisia, jotka luettiin tuotoiksi.
        "RAHOITUSKULUT": Decimal("0.00"),
        # Tilit 9700-9899: poistoeron ja varausten muutokset sekä konserniavustukset.
        # Ne puuttuivat ryhmistä, joten tulos ei vastannut taseen tulosta.
        # Positiivinen arvo = kulu (debet - kredit), kuten muissa kuluryhmissä.
        "TILINPÄÄTÖSSIIRROT": Decimal("0.00"),
        "TULOVEROT": Decimal("0.00"),
    }
    pl_accounts = {}
    by_account = {}

    for row in journal_rows:
        tili_val = str(row.get("Tili", row.get("Tilin numero", "")))
        acc_num = tili_val.split()[0] if tili_val else ""
        if not acc_num.isdigit() or int(acc_num) < 3000:
            continue
        if acc_num not in by_account:
            by_account[acc_num] = []
        by_account[acc_num].append(row)

    for acc_num in sorted(by_account.keys()):
        num = int(acc_num)
        rows = by_account[acc_num]

        def _get_val(r, keys):
            for k in keys:
                if k in r and r[k] is not None:
                    v_str = str(r[k]).replace(",", ".").replace(" ", "").strip()
                    if v_str:
                        try:
                            return Decimal(v_str)
                        except InvalidOperation:
                            continue
            return Decimal("0.00")

        acc_deb = sum(_get_val(x, ("Debet", "Debet €")) for x in rows)
        acc_kred = sum(_get_val(x, ("Kredit", "Kredit €")) for x in rows)

        name = account_names.get(acc_num, "")
        if not name:
            for r in rows:
                t_val = r.get("Tili", r.get("Tilin nimi", ""))
                if t_val and " " in t_val:
                    name = t_val.split(" ", 1)[1]
                    break
        if not name:
            name = "Tuntematon tili"

        if 3000 <= num < 4000:
            val = acc_kred - acc_deb
            pl_groups["LIIKEVAIHTO"] += val
            pl_accounts[acc_num] = (val, name)
        elif 4000 <= num < 5000:
            val = acc_deb - acc_kred
            pl_groups["MATERIAALIT JA PALVELUT"] += val
            pl_accounts[acc_num] = (val, name)
        elif 5000 <= num < 7000:
            val = acc_deb - acc_kred
            pl_groups["HENKILÖSTÖKULUT"] += val
            pl_accounts[acc_num] = (val, name)
        elif 7000 <= num < 9000:
            val = acc_deb - acc_kred
            pl_groups["LIIKETOIMINNAN MUUT KULUT"] += val
            pl_accounts[acc_num] = (val, name)
        elif 9000 <= num < 9300:
            val = acc_kred - acc_deb
            pl_groups["RAHOITUSTUOTOT"] += val
            pl_accounts[acc_num] = (val, name)
        elif 9300 <= num < 9700:
            # Arvonalentumiset ja korkokulut - kuluja, ei tuottoja.
            val = acc_deb - acc_kred
            pl_groups["RAHOITUSKULUT"] += val
            pl_accounts[acc_num] = (val, name)
        elif 9700 <= num < 9900:
            val = acc_deb - acc_kred
            pl_groups["TILINPÄÄTÖSSIIRROT"] += val
            pl_accounts[acc_num] = (val, name)
        elif 9900 <= num:
            val = acc_deb - acc_kred
            pl_groups["TULOVEROT"] += val
            pl_accounts[acc_num] = (val, name)

    liikevoitto = (
        pl_groups["LIIKEVAIHTO"]
        - pl_groups["MATERIAALIT JA PALVELUT"]
        - pl_groups["HENKILÖSTÖKULUT"]
        - pl_groups["LIIKETOIMINNAN MUUT KULUT"]
    )
    tulos = (
        liikevoitto
        + pl_groups["RAHOITUSTUOTOT"]
        - pl_groups["RAHOITUSKULUT"]
        - pl_groups["TILINPÄÄTÖSSIIRROT"]
        - pl_groups["TULOVEROT"]
    )

    return {
        "groups": pl_groups,
        "accounts": pl_accounts,
        "liikevoitto": liikevoitto,
        "tulos": tulos,
    }


def export_reports(ledger_rows, pl_data, bs_data, pl_filepath, bs_filepath):
    """
    Export Profit & Loss (Tuloslaskelma) and Balance Sheet (Tase) reports to CSV.
    """
    # 1. Export Profit & Loss (Tuloslaskelma)
    with open(pl_filepath, mode="w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, delimiter=";")

        has_comparison = (
            "header_cur" in pl_data
            and "prev_ytd" in pl_data
            and "prev_full" in pl_data
        )

        if has_comparison:
            h_cur = pl_data.get("header_cur", "")
            h_pytd = pl_data.get("header_prev_ytd", "")
            h_pfull = pl_data.get("header_prev_full", "")
            writer.writerow(["Tuloslaskelma", h_cur, h_pytd, h_pfull])
        else:
            writer.writerow(["Tuloslaskelma"])

        groups = _presentation_groups(pl_data.get("groups", {}))
        accounts = pl_data.get("accounts", {})
        prev_ytd_groups = (
            _presentation_groups(pl_data.get("prev_ytd", {}).get("groups", {}))
            if has_comparison
            else {}
        )
        prev_ytd_accounts = (
            pl_data.get("prev_ytd", {}).get("accounts", {}) if has_comparison else {}
        )
        prev_full_groups = (
            _presentation_groups(pl_data.get("prev_full", {}).get("groups", {}))
            if has_comparison
            else {}
        )
        prev_full_accounts = (
            pl_data.get("prev_full", {}).get("accounts", {}) if has_comparison else {}
        )

        def make_row(label, cur_val, pytd_val=None, pfull_val=None):
            if has_comparison:
                v_cur = cur_val if cur_val is not None else Decimal("0.00")
                v_pytd = pytd_val if pytd_val is not None else Decimal("0.00")
                v_pfull = pfull_val if pfull_val is not None else Decimal("0.00")
                return [
                    label,
                    format_amount_fi(v_cur),
                    format_amount_with_pct(v_pytd, v_cur),
                    format_amount_with_pct(v_pfull, v_cur),
                ]
            else:
                return [label, format_amount_fi(cur_val)]


        def write_group_section(group_key, acc_filter, acc_sign=lambda a: 1):
            g_cur = groups.get(group_key, Decimal("0.00"))
            g_pytd = prev_ytd_groups.get(group_key, Decimal("0.00")) if has_comparison else None
            g_pfull = prev_full_groups.get(group_key, Decimal("0.00")) if has_comparison else None
            writer.writerow(escape_row(make_row(group_key, g_cur, g_pytd, g_pfull)))

            all_acc_nums = set(accounts.keys())
            if has_comparison:
                all_acc_nums.update(prev_ytd_accounts.keys())
                all_acc_nums.update(prev_full_accounts.keys())

            for acc_num in sorted(all_acc_nums):
                if acc_filter(acc_num):
                    v_cur, n_cur = accounts.get(acc_num, (Decimal("0.00"), ""))
                    v_pytd, n_pytd = prev_ytd_accounts.get(acc_num, (Decimal("0.00"), "")) if has_comparison else (None, "")
                    v_pfull, n_pfull = prev_full_accounts.get(acc_num, (Decimal("0.00"), "")) if has_comparison else (None, "")

                    acc_name = n_cur or n_pytd or n_pfull or "Tuntematon tili"
                    safe_name = escape_cell(acc_name)
                    sign = acc_sign(acc_num)
                    v_cur = v_cur * sign
                    v_pytd = v_pytd * sign if v_pytd is not None else None
                    v_pfull = v_pfull * sign if v_pfull is not None else None
                    if abs(v_cur) > Decimal("0.009") or (
                        has_comparison
                        and (abs(v_pytd or Decimal("0.00")) > Decimal("0.009") or abs(v_pfull or Decimal("0.00")) > Decimal("0.009"))
                    ):
                        writer.writerow(escape_row(make_row(f"  {acc_num} {safe_name}", v_cur, v_pytd, v_pfull)))
            writer.writerow([])

        # Group 1: LIIKEVAIHTO
        write_group_section("LIIKEVAIHTO", lambda a: a.startswith("3"))

        # Group 2: MATERIAALIT JA PALVELUT
        write_group_section("MATERIAALIT JA PALVELUT", lambda a: a.startswith("4"))

        # Group 3: HENKILÖSTÖKULUT
        write_group_section("HENKILÖSTÖKULUT", lambda a: a.startswith(("5", "6")))

        # Group 4: LIIKETOIMINNAN MUUT KULUT
        write_group_section("LIIKETOIMINNAN MUUT KULUT", lambda a: a.startswith(("7", "8")))

        # Subtotal: LIIKEVOITTO
        lv_cur = pl_data.get("liikevoitto", Decimal("0.00"))
        lv_pytd = pl_data.get("prev_ytd", {}).get("liikevoitto", Decimal("0.00")) if has_comparison else None
        lv_pfull = pl_data.get("prev_full", {}).get("liikevoitto", Decimal("0.00")) if has_comparison else None
        writer.writerow(escape_row(make_row("LIIKEVOITTO (-TAPPIO)", lv_cur, lv_pytd, lv_pfull)))
        writer.writerow([])

        # Group 5: RAHOITUSTUOTOT JA -KULUT (9000-9699), netto
        write_group_section("RAHOITUSTUOTOT JA -KULUT", _is_rahoitus, _rahoitus_sign)

        # Kaava kuten PMA:n tuloslaskelmassa: välisumma ennen tilinpäätössiirtoja
        # ja veroja, sitten siirrot (9700-9899) ja tuloverot (9900-) kuluina.
        before_cur, tulos_cur = _pl_subtotals(pl_data)
        before_pytd, tulos_pytd = (
            _pl_subtotals(pl_data.get("prev_ytd")) if has_comparison else (None, None)
        )
        before_pfull, tulos_pfull = (
            _pl_subtotals(pl_data.get("prev_full")) if has_comparison else (None, None)
        )
        writer.writerow(escape_row(make_row(
            "VOITTO (-TAPPIO) ENNEN TILINPÄÄTÖSSIIRTOJA JA VEROJA",
            before_cur, before_pytd, before_pfull,
        )))
        writer.writerow([])

        # Group 6: TILINPÄÄTÖSSIIRROT (9700-9899)
        write_group_section("TILINPÄÄTÖSSIIRROT", _is_tilinpaatossiirto)

        # Group 7: TULOVEROT (9900-)
        write_group_section("TULOVEROT", _is_tulovero)

        # Total: TILIKAUDEN VOITTO (-TAPPIO)
        writer.writerow(escape_row(make_row(
            "TILIKAUDEN VOITTO (-TAPPIO)", tulos_cur, tulos_pytd, tulos_pfull
        )))

    # 2. Export Balance Sheet (Tase)
    with open(bs_filepath, mode="w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, delimiter=";")

        year_str = ""
        if ledger_rows and isinstance(ledger_rows[0], dict):
            # A legacy row can have a missing or non-text date.
            first_date = ledger_rows[0].get("Pvm")
            if isinstance(first_date, str):
                year_str = first_date.split(".")[-1]
        header_date = f"31.12.{year_str}" if year_str else "31.12"
        writer.writerow(["", header_date])

        writer.writerow(["VASTAAVAA"])

        assets = bs_data.get("assets", {})
        total_assets = bs_data.get("total_assets", Decimal("0.00"))
        for acc_num in sorted(assets.keys()):
            val, name = assets[acc_num]
            safe_name = escape_cell(name)
            if abs(val) > Decimal("0.009"):
                writer.writerow(escape_row([f"  {acc_num} {safe_name}", format_amount_fi(val)]))
        writer.writerow(escape_row(["Vastaavaa yhteensä", format_amount_fi(total_assets)]))
        writer.writerow([])

        writer.writerow(["VASTATTAVAA"])
        liabilities = bs_data.get("liabilities", {})
        net_profit = bs_data.get("net_profit", Decimal("0.00"))
        total_liab = bs_data.get("total_liabilities", Decimal("0.00"))

        for acc_num in sorted(liabilities.keys()):
            val, name = liabilities[acc_num]
            safe_name = escape_cell(name)
            if abs(val) > Decimal("0.009"):
                writer.writerow(escape_row([f"  {acc_num} {safe_name}", format_amount_fi(val)]))

        # Add net profit
        writer.writerow(
            escape_row(["  2371 Tilikauden voitto/tappio", format_amount_fi(net_profit)])
        )

        total_equity_liab = total_liab + net_profit
        writer.writerow(escape_row(["Vastattavaa yhteensä", format_amount_fi(total_equity_liab)]))


def export_pdf_reports(
    pl_data,
    bs_data,
    pl_pdf_path,
    bs_pdf_path,
    year,
    company_name="Esimerkki Yritys Oy",
    business_id="1234567-8",
):
    """
    Exports Profit & Loss (Tuloslaskelma) and Balance Sheet (Tase) reports to styled PDF files.
    """
    # 1. Generate Profit & Loss PDF
    has_comparison = (
        "header_cur" in pl_data
        and "prev_ytd" in pl_data
        and "prev_full" in pl_data
    )

    pl_rows = []
    groups = _presentation_groups(pl_data.get("groups", {}))
    accounts = pl_data.get("accounts", {})
    prev_ytd_groups = (
        _presentation_groups(pl_data.get("prev_ytd", {}).get("groups", {}))
        if has_comparison
        else {}
    )
    prev_ytd_accounts = pl_data.get("prev_ytd", {}).get("accounts", {}) if has_comparison else {}
    prev_full_groups = (
        _presentation_groups(pl_data.get("prev_full", {}).get("groups", {}))
        if has_comparison
        else {}
    )
    prev_full_accounts = pl_data.get("prev_full", {}).get("accounts", {}) if has_comparison else {}

    def make_val_item(cur_v, pytd_v=None, pfull_v=None):
        if has_comparison:
            return (cur_v, pytd_v if pytd_v is not None else Decimal("0.00"), pfull_v if pfull_v is not None else Decimal("0.00"))
        return cur_v

    def add_pdf_group_section(group_key, acc_filter, row_type="header", acc_sign=lambda a: 1):
        g_cur = groups.get(group_key, Decimal("0.00"))
        g_pytd = prev_ytd_groups.get(group_key, Decimal("0.00")) if has_comparison else None
        g_pfull = prev_full_groups.get(group_key, Decimal("0.00")) if has_comparison else None
        pl_rows.append((group_key, make_val_item(g_cur, g_pytd, g_pfull), row_type))

        all_accs = set(accounts.keys())
        if has_comparison:
            all_accs.update(prev_ytd_accounts.keys())
            all_accs.update(prev_full_accounts.keys())

        for acc_num in sorted(all_accs):
            if acc_filter(acc_num):
                v_cur, n_cur = accounts.get(acc_num, (Decimal("0.00"), ""))
                v_pytd, n_pytd = prev_ytd_accounts.get(acc_num, (Decimal("0.00"), "")) if has_comparison else (None, "")
                v_pfull, n_pfull = prev_full_accounts.get(acc_num, (Decimal("0.00"), "")) if has_comparison else (None, "")

                acc_name = n_cur or n_pytd or n_pfull or "Tuntematon tili"
                sign = acc_sign(acc_num)
                v_cur = v_cur * sign
                v_pytd = v_pytd * sign if v_pytd is not None else None
                v_pfull = v_pfull * sign if v_pfull is not None else None
                if abs(v_cur) > Decimal("0.009") or (
                    has_comparison
                    and (abs(v_pytd or Decimal("0.00")) > Decimal("0.009") or abs(v_pfull or Decimal("0.00")) > Decimal("0.009"))
                ):
                    pl_rows.append((f"{acc_num} {acc_name}", make_val_item(v_cur, v_pytd, v_pfull), "account"))

    # LIIKEVAIHTO
    add_pdf_group_section("LIIKEVAIHTO", lambda a: a.startswith("3"))

    # MATERIAALIT JA PALVELUT
    add_pdf_group_section("MATERIAALIT JA PALVELUT", lambda a: a.startswith("4"))

    # HENKILÖSTÖKULUT
    add_pdf_group_section("HENKILÖSTÖKULUT", lambda a: a.startswith(("5", "6")))

    # LIIKETOIMINNAN MUUT KULUT
    add_pdf_group_section("LIIKETOIMINNAN MUUT KULUT", lambda a: a.startswith(("7", "8")))

    # LIIKEVOITTO
    lv_cur = pl_data.get("liikevoitto", Decimal("0.00"))
    lv_pytd = pl_data.get("prev_ytd", {}).get("liikevoitto", Decimal("0.00")) if has_comparison else None
    lv_pfull = pl_data.get("prev_full", {}).get("liikevoitto", Decimal("0.00")) if has_comparison else None
    pl_rows.append(("LIIKEVOITTO (-TAPPIO)", make_val_item(lv_cur, lv_pytd, lv_pfull), "total"))

    # RAHOITUSTUOTOT JA -KULUT (9000-9699), netto
    add_pdf_group_section(
        "RAHOITUSTUOTOT JA -KULUT", _is_rahoitus, acc_sign=_rahoitus_sign
    )

    before_cur, tulos_cur = _pl_subtotals(pl_data)
    before_pytd, tulos_pytd = (
        _pl_subtotals(pl_data.get("prev_ytd")) if has_comparison else (None, None)
    )
    before_pfull, tulos_pfull = (
        _pl_subtotals(pl_data.get("prev_full")) if has_comparison else (None, None)
    )
    pl_rows.append((
        "VOITTO (-TAPPIO) ENNEN TILINPÄÄTÖSSIIRTOJA JA VEROJA",
        make_val_item(before_cur, before_pytd, before_pfull),
        "total",
    ))

    # TILINPÄÄTÖSSIIRROT (9700-9899)
    add_pdf_group_section("TILINPÄÄTÖSSIIRROT", _is_tilinpaatossiirto)

    # TULOVEROT (9900-)
    add_pdf_group_section("TULOVEROT", _is_tulovero)

    # TILIKAUDEN VOITTO (-TAPPIO)
    pl_rows.append((
        "TILIKAUDEN VOITTO (-TAPPIO)",
        make_val_item(tulos_cur, tulos_pytd, tulos_pfull),
        "final_total",
    ))

    headers = None
    if has_comparison:
        headers = [
            "Erä / Tili",
            pl_data.get("header_cur", "Nykyinen YTD"),
            pl_data.get("header_prev_ytd", "Ed. vuosi YTD"),
            pl_data.get("header_prev_full", "Koko ed. vuosi"),
        ]

    _generate_pdf_file(
        "Tuloslaskelma", pl_rows, pl_pdf_path, year, company_name, business_id, headers=headers
    )


    # 2. Generate Balance Sheet PDF
    bs_rows = []
    bs_rows.append(("VASTAAVAA", None, "section"))

    assets = bs_data.get("assets", {})
    total_assets = bs_data.get("total_assets", Decimal("0.00"))
    for acc_num in sorted(assets.keys()):
        val, name = assets[acc_num]
        if abs(val) > Decimal("0.009"):
            bs_rows.append((f"{acc_num} {name}", val, "account"))
    bs_rows.append(("Vastaavaa yhteensä", total_assets, "total"))

    bs_rows.append(("VASTATTAVAA", None, "section"))
    liabilities = bs_data.get("liabilities", {})
    net_profit = bs_data.get("net_profit", Decimal("0.00"))
    total_liab = bs_data.get("total_liabilities", Decimal("0.00"))

    for acc_num in sorted(liabilities.keys()):
        val, name = liabilities[acc_num]
        if abs(val) > Decimal("0.009"):
            bs_rows.append((f"{acc_num} {name}", val, "account"))

    bs_rows.append(("2371 Tilikauden voitto/tappio", net_profit, "account"))
    total_equity_liab = total_liab + net_profit
    bs_rows.append(("Vastattavaa yhteensä", total_equity_liab, "final_total"))

    _generate_pdf_file("Tase", bs_rows, bs_pdf_path, year, company_name, business_id)


def _generate_pdf_file(title, rows, pdf_path, year, company_name, business_id, headers=None):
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

    # Setup doc template (margins: ~2 cm = 54 pt)
    margin = 54
    doc = SimpleDocTemplate(
        pdf_path,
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

    amount_style = ParagraphStyle(
        "RowAmount", parent=text_style, fontName="Helvetica", alignment=TA_RIGHT
    )

    amount_bold = ParagraphStyle("RowAmountBold", parent=text_bold, alignment=TA_RIGHT)
    header_amount_style = ParagraphStyle("HeaderAmount", parent=text_bold, fontSize=8.5, leading=10, alignment=TA_RIGHT)

    story = []

    # Title
    story.append(Paragraph(title, title_style))

    # Metadata block
    meta_lines = []
    if company_name:
        meta_lines.append(f"<b>Yritys:</b> {company_name}")
    if business_id:
        meta_lines.append(f"<b>Y-tunnus:</b> {business_id}")
    if year:
        meta_lines.append(f"<b>Tilikausi:</b> {year}")
        if title == "Tase":
            meta_lines.append(f"<b>Päivämäärä:</b> 31.12.{year}")
        else:
            meta_lines.append(f"<b>Jakso:</b> 01.01.{year} – 31.12.{year}")

    story.append(Paragraph("<br/>".join(meta_lines), meta_style))
    story.append(Spacer(1, 10))

    # Build Table
    table_data = []
    if headers:
        header_cells = [Paragraph(f"<b>{headers[0]}</b>", text_bold)]
        for h in headers[1:]:
            header_cells.append(Paragraph(f"<b>{h}</b>", header_amount_style))
        table_data.append(header_cells)
    else:
        table_data.append(
            [
                Paragraph("<b>Kategoria / Tili</b>", text_bold),
                Paragraph("<b>Saldo (€)</b>", amount_bold),
            ]
        )

    t_styles = [
        ("LINEBELOW", (0, 0), (-1, 0), 1.5, colors.HexColor("#1A365D")),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]

    for idx, (label, val, row_type) in enumerate(rows, start=1):
        is_bold_row = row_type in ("header", "total", "final_total")
        p_style = amount_bold if is_bold_row else amount_style

        if isinstance(val, (tuple, list)):
            v_cur = val[0]
            v_pytd = val[1] if len(val) > 1 else None
            v_pfull = val[2] if len(val) > 2 else None

            str_cur = format_amount_fi(v_cur) if v_cur is not None else ""
            str_pytd = format_amount_with_pct(v_pytd, v_cur, is_pdf=True) if v_pytd is not None else ""
            str_pfull = format_amount_with_pct(v_pfull, v_cur, is_pdf=True) if v_pfull is not None else ""

            if is_bold_row:
                str_cur = f"<b>{str_cur}</b>" if str_cur else ""
                str_pytd = _wrap_bold_euro(str_pytd)
                str_pfull = _wrap_bold_euro(str_pfull)

            vals_formatted = [str_cur, str_pytd, str_pfull]
        else:
            str_val = format_amount_fi(val) if val is not None else ""
            if is_bold_row and str_val:
                str_val = f"<b>{str_val}</b>"
            vals_formatted = [str_val]

        if row_type == "section":
            p_label = Paragraph(f"<b>{label}</b>", text_bold)
            val_paras = [Paragraph("", amount_style) for _ in vals_formatted]
            t_styles.append(
                ("BACKGROUND", (0, idx), (-1, idx), colors.HexColor("#EDF2F7"))
            )
            t_styles.append(
                ("LINEBELOW", (0, idx), (-1, idx), 1.0, colors.HexColor("#CBD5E0"))
            )
            t_styles.append(
                ("LINEABOVE", (0, idx), (-1, idx), 1.0, colors.HexColor("#CBD5E0"))
            )
        elif row_type == "header":
            p_label = Paragraph(f"<b>{label}</b>", text_bold)
            val_paras = [Paragraph(vf, p_style) for vf in vals_formatted]
            t_styles.append(
                ("BACKGROUND", (0, idx), (-1, idx), colors.HexColor("#F7FAFC"))
            )
            t_styles.append(
                ("LINEBELOW", (0, idx), (-1, idx), 0.5, colors.HexColor("#E2E8F0"))
            )
        elif row_type == "total":
            p_label = Paragraph(f"<b>{label}</b>", text_bold)
            val_paras = [Paragraph(vf, p_style) for vf in vals_formatted]
            t_styles.append(
                ("BACKGROUND", (0, idx), (-1, idx), colors.HexColor("#EDF2F7"))
            )
            t_styles.append(
                ("LINEABOVE", (0, idx), (-1, idx), 1.0, colors.HexColor("#A0AEC0"))
            )
            t_styles.append(
                ("LINEBELOW", (0, idx), (-1, idx), 1.0, colors.HexColor("#A0AEC0"))
            )
        elif row_type == "final_total":
            p_label = Paragraph(f"<b>{label}</b>", text_bold)
            val_paras = [Paragraph(vf, p_style) for vf in vals_formatted]
            t_styles.append(
                ("BACKGROUND", (0, idx), (-1, idx), colors.HexColor("#E2E8F0"))
            )
            t_styles.append(
                ("LINEABOVE", (0, idx), (-1, idx), 1.5, colors.HexColor("#1A365D"))
            )
            t_styles.append(
                ("LINEBELOW", (0, idx), (-1, idx), 2.0, colors.HexColor("#1A365D"))
            )

        else:
            p_label = Paragraph(f"&nbsp;&nbsp;&nbsp;&nbsp;{label}", text_style)
            val_paras = [Paragraph(vf, amount_style) for vf in vals_formatted]
            if idx % 2 == 0:
                t_styles.append(
                    ("BACKGROUND", (0, idx), (-1, idx), colors.HexColor("#F7FAFC"))
                )

        table_data.append([p_label] + val_paras)

    num_cols = len(table_data[0])
    if num_cols == 4:
        col_widths = [187, 100, 100, 100]
    else:
        col_widths = [360, 127]

    table = Table(table_data, colWidths=col_widths)
    table.setStyle(TableStyle(t_styles))
    story.append(table)

    doc.build(story)



def export_journal_pdf(
    journal_entries,
    pdf_path,
    year,
    company_name="Esimerkki Yritys Oy",
    business_id="1234567-8",
):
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

    margin = 54
    doc = SimpleDocTemplate(
        pdf_path,
        pagesize=A4,
        rightMargin=margin,
        leftMargin=margin,
        topMargin=margin,
        bottomMargin=margin,
    )

    styles = getSampleStyleSheet()

    # Styles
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
        fontSize=9,
        leading=11,
        textColor=colors.HexColor("#2D3748"),
    )

    text_bold = ParagraphStyle(
        "RowTextBold",
        parent=text_style,
        fontName="Helvetica-Bold",
        textColor=colors.HexColor("#1A365D"),
    )

    amount_style = ParagraphStyle(
        "RowAmount", parent=text_style, fontName="Helvetica", alignment=TA_RIGHT
    )

    amount_bold = ParagraphStyle("RowAmountBold", parent=text_bold, alignment=TA_RIGHT)

    story = []

    # Title & Metadata
    story.append(Paragraph("Päiväkirja (Journal)", title_style))
    meta_text = f"<b>Yritys:</b> {company_name}<br/><b>Y-tunnus:</b> {business_id}<br/><b>Tilikausi:</b> {year}"
    story.append(Paragraph(meta_text, meta_style))
    story.append(Spacer(1, 10))

    # Table columns: Pvm (65), Tosite (60), Tili (100), Selite (122), Debet (70), Kredit (70)
    table_data = [
        [
            Paragraph("<b>Pvm</b>", text_bold),
            Paragraph("<b>Tosite</b>", text_bold),
            Paragraph("<b>Tili</b>", text_bold),
            Paragraph("<b>Selite</b>", text_bold),
            Paragraph("<b>Debet (€)</b>", amount_bold),
            Paragraph("<b>Kredit (€)</b>", amount_bold),
        ]
    ]

    t_styles = [
        ("LINEBELOW", (0, 0), (-1, 0), 1.5, colors.HexColor("#1A365D")),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]

    if not journal_entries:
        table_data.append(
            [Paragraph("Ei tapahtumia tilikaudella.", text_style), "", "", "", "", ""]
        )
        t_styles.append(("SPAN", (0, 1), (-1, 1)))
    else:
        for idx, item in enumerate(journal_entries, start=1):
            deb = item.get("Debet", Decimal("0.00")) or item.get(
                "debet", Decimal("0.00")
            )
            kred = item.get("Kredit", Decimal("0.00")) or item.get(
                "kredit", Decimal("0.00")
            )
            deb_str = f"{deb:.2f}".replace(".", ",") if deb else ""
            kred_str = f"{kred:.2f}".replace(".", ",") if kred else ""

            table_data.append(
                [
                    Paragraph(item["Pvm"], text_style),
                    Paragraph(item["Tosite"], text_style),
                    Paragraph(item["Tili"], text_style),
                    Paragraph(item["Selite"], text_style),
                    Paragraph(deb_str, amount_style),
                    Paragraph(kred_str, amount_style),
                ]
            )
            if idx % 2 == 0:
                t_styles.append(
                    ("BACKGROUND", (0, idx), (-1, idx), colors.HexColor("#F7FAFC"))
                )

    table = Table(table_data, colWidths=[65, 60, 100, 122, 70, 70])
    table.setStyle(TableStyle(t_styles))
    story.append(table)
    doc.build(story)


def export_ledger_pdf(
    ledger_rows,
    pdf_path,
    year,
    company_name="Esimerkki Yritys Oy",
    business_id="1234567-8",
):
    import collections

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

    margin = 54
    doc = SimpleDocTemplate(
        pdf_path,
        pagesize=A4,
        rightMargin=margin,
        leftMargin=margin,
        topMargin=margin,
        bottomMargin=margin,
    )

    styles = getSampleStyleSheet()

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
        fontSize=8,
        leading=10,
        textColor=colors.HexColor("#2D3748"),
    )

    text_bold = ParagraphStyle(
        "RowTextBold",
        parent=text_style,
        fontName="Helvetica-Bold",
        textColor=colors.HexColor("#1A365D"),
    )

    amount_style = ParagraphStyle(
        "RowAmount", parent=text_style, fontName="Helvetica", alignment=TA_RIGHT
    )

    amount_bold = ParagraphStyle("RowAmountBold", parent=text_bold, alignment=TA_RIGHT)

    story = []

    # Title & Metadata
    story.append(Paragraph("Pääkirja (Ledger)", title_style))
    meta_text = f"<b>Yritys:</b> {company_name}<br/><b>Y-tunnus:</b> {business_id}<br/><b>Tilikausi:</b> {year}"
    story.append(Paragraph(meta_text, meta_style))
    story.append(Spacer(1, 10))

    # Group rows by account (Tilin numero & Tilin nimi)
    by_account = collections.defaultdict(list)
    for row in ledger_rows:
        key = (row["Tilin numero"], row["Tilin nimi"])
        by_account[key].append(row)

    # Table columns: Pvm (65), Tosite (60), Selite (162), Debet (65), Kredit (65), Saldo (70) -> Total: 487 pt
    table_data = []
    t_styles = [
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]

    if not ledger_rows:
        table_data.append(
            [Paragraph("Ei tapahtumia tilikaudella.", text_bold), "", "", "", "", ""]
        )
        t_styles.append(("SPAN", (0, 0), (-1, 0)))
    else:
        row_idx = 0
        for (acc_num, acc_name), entries in sorted(
            by_account.items(), key=lambda x: x[0][0]
        ):
            # Add account section header row
            table_data.append(
                [
                    Paragraph(f"<b>{acc_num} {acc_name}</b>", text_bold),
                    "",
                    "",
                    "",
                    "",
                    "",
                ]
            )
            t_styles.append(("SPAN", (0, row_idx), (-1, row_idx)))
            t_styles.append(
                ("BACKGROUND", (0, row_idx), (-1, row_idx), colors.HexColor("#EDF2F7"))
            )
            t_styles.append(
                (
                    "LINEBELOW",
                    (0, row_idx),
                    (-1, row_idx),
                    1.0,
                    colors.HexColor("#1A365D"),
                )
            )
            t_styles.append(
                (
                    "LINEABOVE",
                    (0, row_idx),
                    (-1, row_idx),
                    1.0,
                    colors.HexColor("#1A365D"),
                )
            )
            row_idx += 1

            # Table headers for this account
            table_data.append(
                [
                    Paragraph("<b>Pvm</b>", text_bold),
                    Paragraph("<b>Tosite</b>", text_bold),
                    Paragraph("<b>Selite</b>", text_bold),
                    Paragraph("<b>Debet (€)</b>", amount_bold),
                    Paragraph("<b>Kredit (€)</b>", amount_bold),
                    Paragraph("<b>Saldo (€)</b>", amount_bold),
                ]
            )
            t_styles.append(
                (
                    "LINEBELOW",
                    (0, row_idx),
                    (-1, row_idx),
                    0.8,
                    colors.HexColor("#CBD5E0"),
                )
            )
            row_idx += 1

            # Entries
            for e in entries:
                deb = e.get("Debet", Decimal("0.00")) or e.get("debet", Decimal("0.00"))
                kred = e.get("Kredit", Decimal("0.00")) or e.get(
                    "kredit", Decimal("0.00")
                )
                sal = e.get("Saldo", Decimal("0.00")) or e.get(
                    "balance", Decimal("0.00")
                )
                deb_str = f"{deb:.2f}".replace(".", ",") if deb else ""
                kred_str = f"{kred:.2f}".replace(".", ",") if kred else ""
                sal_str = f"{sal:.2f}".replace(".", ",")

                table_data.append(
                    [
                        Paragraph(str(e["Pvm"]), text_style),
                        Paragraph(e["Tosite"], text_style),
                        Paragraph(e["Selite"], text_style),
                        Paragraph(deb_str, amount_style),
                        Paragraph(kred_str, amount_style),
                        Paragraph(sal_str, amount_style),
                    ]
                )
                if row_idx % 2 == 0:
                    t_styles.append(
                        (
                            "BACKGROUND",
                            (0, row_idx),
                            (-1, row_idx),
                            colors.HexColor("#F7FAFC"),
                        )
                    )
                row_idx += 1

            # Add some spacer row at the end of account
            table_data.append(["", "", "", "", "", ""])
            t_styles.append(("SPAN", (0, row_idx), (-1, row_idx)))
            t_styles.append(("HEIGHT", (0, row_idx), (-1, row_idx), 10))
            row_idx += 1

    table = Table(table_data, colWidths=[65, 60, 162, 65, 65, 70])
    table.setStyle(TableStyle(t_styles))
    story.append(table)
    doc.build(story)


def export_missing_receipts_report(missing_items, csv_path, pdf_path, year_str, company_name="Jaksomedia Oy"):
    """
    Exports a clean CSV and PDF report listing missing purchase receipts.
    missing_items is a list of tuples/dicts: (tosite, pvm, summa, tili, selite)
    """
    # 1. Write CSV
    with open(csv_path, mode="w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow(["Tosite", "Pvm", "Summa €", "Tili", "Kauppias / Selite"])
        for item in missing_items:
            if isinstance(item, (list, tuple)):
                vid, pvm, amt, acc, desc = item[0], item[1], item[2], item[3] if len(item) > 3 else "", item[4] if len(item) > 4 else item[3]
            else:
                vid, pvm, amt, acc, desc = item.get("tosite", ""), item.get("pvm", ""), item.get("summa", ""), item.get("tili", ""), item.get("selite", "")
            amt_str = f"{amt:.2f}".replace(".", ",") if isinstance(amt, Decimal) else str(amt)
            # Selite on tositteelta luettua tekstiä; suojataan kaavatulkinnalta.
            writer.writerow(escape_row([vid, pvm, amt_str, acc, desc]))

    # 2. Write PDF
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.platypus import (
            Paragraph,
            SimpleDocTemplate,
            Spacer,
            Table,
            TableStyle,
        )

        doc = SimpleDocTemplate(
            pdf_path,
            pagesize=A4,
            leftMargin=36,
            rightMargin=36,
            topMargin=36,
            bottomMargin=36,
        )

        styles = getSampleStyleSheet()
        title_style = ParagraphStyle(
            "TitleStyle",
            parent=styles["Heading1"],
            fontSize=16,
            leading=20,
            textColor=colors.HexColor("#1A202C"),
            fontName="Helvetica-Bold",
        )
        meta_style = ParagraphStyle(
            "MetaStyle",
            parent=styles["Normal"],
            fontSize=9,
            leading=12,
            textColor=colors.HexColor("#4A5568"),
        )
        cell_style = ParagraphStyle(
            "CellStyle",
            parent=styles["Normal"],
            fontSize=8,
            leading=10,
            textColor=colors.HexColor("#2D3748"),
        )
        hdr_style = ParagraphStyle(
            "HdrStyle",
            parent=styles["Normal"],
            fontSize=9,
            leading=11,
            textColor=colors.white,
            fontName="Helvetica-Bold",
        )
        amount_style = ParagraphStyle(
            "AmountStyle",
            parent=cell_style,
            alignment=2,
        )

        story = []
        story.append(Paragraph(f"Puuttuvat ostokuitit {year_str}", title_style))
        story.append(Paragraph(f"{company_name} | Yhteensä {len(missing_items)} puuttuvaa kuittia/tositetta", meta_style))
        story.append(Spacer(1, 15))

        table_data = [[
            Paragraph("Tosite", hdr_style),
            Paragraph("Pvm", hdr_style),
            Paragraph("Summa €", hdr_style),
            Paragraph("Tili", hdr_style),
            Paragraph("Kauppias / Selite", hdr_style),
        ]]

        t_styles = [
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#2B6CB0")),
            ("ALIGN", (0, 0), (-1, 0), "LEFT"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E2E8F0")),
        ]

        row_idx = 1
        for item in missing_items:
            if isinstance(item, (list, tuple)):
                vid, pvm, amt, acc, desc = item[0], item[1], item[2], item[3] if len(item) > 3 else "", item[4] if len(item) > 4 else item[3]
            else:
                vid, pvm, amt, acc, desc = item.get("tosite", ""), item.get("pvm", ""), item.get("summa", ""), item.get("tili", ""), item.get("selite", "")
            amt_str = f"{amt:.2f}".replace(".", ",") if isinstance(amt, Decimal) else str(amt)

            table_data.append([
                Paragraph(str(vid), cell_style),
                Paragraph(str(pvm), cell_style),
                Paragraph(amt_str, amount_style),
                Paragraph(str(acc), cell_style),
                Paragraph(str(desc), cell_style),
            ])

            if row_idx % 2 == 0:
                t_styles.append(("BACKGROUND", (0, row_idx), (-1, row_idx), colors.HexColor("#F7FAFC")))
            row_idx += 1

        table = Table(table_data, colWidths=[55, 60, 65, 120, 222])
        table.setStyle(TableStyle(t_styles))
        story.append(table)
        doc.build(story)
    except OSError as e:
        print(f"Note: Could not export missing receipts PDF: {e}")

