import csv
import os
from decimal import Decimal

from csv_safety import escape_row

# Kirjanpidon kuluja, joita ei vähennetä verotuksessa: veronkorotukset ja
# myöhästymismaksut, muut vähennyskelvottomat liikekulut, luovutustappiot ja
# verojen viivästysseuraamukset.
NON_DEDUCTIBLE_ACCOUNTS = ("8770", "8780", "8790", "8800", "8867", "8870", "9540")


def corporate_tax_rate(year) -> Decimal:
    """Yhteisövero verovuodelta: 18 % vuodesta 2027 (laki 1099/2026), sitä ennen 20 %."""
    return Decimal("0.18") if int(year) >= 2027 else Decimal("0.20")


SIIRTO_HUOMAUTUS = (
    "HUOM: tilikaudella on tilinpäätössiirtoja (tilit 9700-9899). "
    "Varmista niiden verotuskäsittely tilintarkastajalta."
)


def _shareholder_rows(shareholders, osakaslainat, velat_osakkaille):
    """6B:n osakastiedot: vähintään 10 % omistavat osakkaat.

    Tilit 1755 (saamiset osakkailta) ja 2941 (velat osakkaille) ovat yhteisiä
    kaikille osakkaille. Jos osakkaita on yksi, saldot kuuluvat hänelle; muuten
    ne on jaettava käsin, ja summat jätetään tyhjiksi.
    """
    # Debet-saldo tilillä 2941 tarkoittaa, että osakas on nostanut enemmän kuin
    # yhtiö oli hänelle velkaa. Se on osakaslainaa (TVL 53 a §), ei velkaa.
    if velat_osakkaille < 0:
        osakaslainat, velat_osakkaille = osakaslainat - velat_osakkaille, Decimal("0.00")
    rows = []
    listed = [s for s in (shareholders or []) if Decimal(str(s.get("ownership", 0))) >= 10]
    single = len(shareholders or []) == 1
    for s in listed:
        rows.append(
            {
                "name": s.get("name", ""),
                "shares": s.get("shares"),
                "ownership": Decimal(str(s.get("ownership", 0))),
                "osakaslainat": osakaslainat if single else None,
                "velat_osakkaalle": velat_osakkaille if single else None,
            }
        )
    return rows


def calculate_tax_report(pl_data, bs_data, journal_rows=None, shareholders=None):
    """
    Calculates the required fields for the Finnish corporate tax return (Form 6B)
    from Profit & Loss and Balance Sheet data.

    shareholders: config-tiedoston "shareholders"-lista
    ({"name", "shares", "ownership"}), josta muodostetaan 6B:n osakastiedot.
    """
    report = {}

    # --- 1. Tuloverolaskelma (Tuotot) ---
    report["liikevaihto"] = pl_data["groups"].get("LIIKEVAIHTO", Decimal("0.00"))

    # Rahoitustuotot breakdown
    korkotuotot = Decimal("0.00")
    muut_rahoitustuotot = Decimal("0.00")
    # Tilikartassa 9000-9299 ovat rahoitustuottoja ja 9300-9690 rahoituskuluja
    # (arvonalentumiset, korkokulut, kurssitappiot). Aiemmin kaikki 9-alkuiset
    # luettiin tuotoiksi ja rahoituskulut oli kovakoodattu nollaksi, jolloin
    # 6B:n erittely näytti kulut tuottoina.
    rahoituskulut = Decimal("0.00")
    for acc_num, (val, name) in pl_data["accounts"].items():
        if not acc_num.startswith("9"):
            continue
        try:
            num = int(acc_num)
        except ValueError:
            continue
        if 9300 <= num < 9700:
            rahoituskulut += val
        elif num < 9300:
            # Korkotuotot e.g. 9220 Korkotuotot pankkisaamisista
            if acc_num in ["9220", "9200", "9210"]:
                korkotuotot += val
            else:
                muut_rahoitustuotot += val

    report["korkotuotot"] = korkotuotot
    report["muut_rahoitustuotot"] = muut_rahoitustuotot
    report["tuotot_yhteensa"] = report["liikevaihto"] + korkotuotot + muut_rahoitustuotot

    # --- 2. Tuloverolaskelma (Kulut) ---
    report["materiaalit_palvelut"] = pl_data["groups"].get("MATERIAALIT JA PALVELUT", Decimal("0.00"))

    palkat_palkkiot = Decimal("0.00")
    elakekulut = Decimal("0.00")
    muut_henkilosivukulut = Decimal("0.00")
    for acc_num, (val, name) in pl_data["accounts"].items():
        if acc_num.startswith("5"):
            palkat_palkkiot += val
        elif acc_num.startswith("6"):
            if acc_num.startswith("61"):
                elakekulut += val
            elif acc_num.startswith("68"):
                # Poistot lasketaan omana eränään alempana. Ilman tätä haaraa
                # ne päätyivät sekä muihin henkilösivukuluihin että poistoihin,
                # eli kuluihin kahdesti, ja verotettava tulo jäi liian pieneksi.
                continue
            else:
                muut_henkilosivukulut += val

    report["palkat_palkkiot"] = palkat_palkkiot
    report["elakekulut"] = elakekulut
    report["muut_henkilosivukulut"] = muut_henkilosivukulut

    # Poistot (Depreciation)
    poistot = Decimal("0.00")
    for acc_num, (val, name) in pl_data["accounts"].items():
        if acc_num.startswith("68"):
            poistot += val
    report["poistot"] = poistot

    report["toiminnan_muut_kulut"] = pl_data["groups"].get("LIIKETOIMINNAN MUUT KULUT", Decimal("0.00"))

    # Rahoituskulut (if any)
    report["rahoituskulut"] = rahoituskulut

    non_deductible = {
        acc: pl_data["accounts"][acc][0] for acc in NON_DEDUCTIBLE_ACCOUNTS if acc in pl_data["accounts"]
    }
    report["vahennyskelvottomat_kulut"] = sum(non_deductible.values(), Decimal("0.00"))
    report["toiminnan_muut_kulut"] -= sum(
        (v for acc, v in non_deductible.items() if acc.startswith("8")), Decimal("0.00")
    )
    report["rahoituskulut"] -= non_deductible.get("9540", Decimal("0.00"))

    # Tilinpäätössiirrot (9700-9899): poistoeron ja varausten muutokset sekä
    # konserniavustukset. Saadut (9880) esitetään tuottona ja annetut (9890)
    # kulona omilla riveillään, muut siirrot (poistoero, varaukset) nettokulona.
    # Ne ovat osa kirjanpidon tulosta ennen veroja; niiden verotuskäsittely on
    # varmistettava tilintarkastajalta (ks. tarkista_siirrot).
    accounts = pl_data["accounts"]
    zero = Decimal("0.00")
    saadut_ka = -accounts.get("9880", (zero, ""))[0]
    annetut_ka = accounts.get("9890", (zero, ""))[0]
    siirrot_yht = pl_data["groups"].get("TILINPÄÄTÖSSIIRROT", zero)
    report["saadut_konserniavustukset"] = saadut_ka
    report["annetut_konserniavustukset"] = annetut_ka
    report["tilinpaatossiirrot"] = siirrot_yht + saadut_ka - annetut_ka
    # Lippu perustuu yksittäisiin tileihin, ei nettoon: saadut ja annetut
    # avustukset voivat kumota toisensa nettona nollaksi.
    report["tarkista_siirrot"] = any(
        acc.isdigit() and 9700 <= int(acc) < 9900 and val != zero
        for acc, (val, _name) in accounts.items()
    )
    report["tuotot_yhteensa"] += saadut_ka

    report["kulut_yhteensa"] = (
        report["materiaalit_palvelut"]
        + report["palkat_palkkiot"]
        + report["elakekulut"]
        + report["muut_henkilosivukulut"]
        + report["poistot"]
        + report["toiminnan_muut_kulut"]
        + report["rahoituskulut"]
        + report["tilinpaatossiirrot"]
        + report["annetut_konserniavustukset"]
    )

    verotulos = report["tuotot_yhteensa"] - report["kulut_yhteensa"]
    tulos = verotulos - report["vahennyskelvottomat_kulut"]
    report["tulos"] = tulos
    if verotulos < Decimal("0.00"):
        report["verotettava_tulos"] = Decimal("0.00")
        report["verotuksessa_vahvistettava_tappio"] = -verotulos
    else:
        report["verotettava_tulos"] = verotulos
        report["verotuksessa_vahvistettava_tappio"] = Decimal("0.00")

    # --- 3. Varallisuuslaskelma (Varat) ---
    report["myyntisaamiset"] = bs_data["assets"].get("1701", (Decimal("0.00"), ""))[0]

    siirtosaamiset = Decimal("0.00")
    for acc_num, (val, name) in bs_data["assets"].items():
        if acc_num.startswith("18"):
            siirtosaamiset += val
    report["siirtosaamiset"] = siirtosaamiset

    pankkisaamiset = Decimal("0.00")
    for acc_num, (val, name) in bs_data["assets"].items():
        if acc_num.startswith("19"):
            pankkisaamiset += val
    report["pankkisaamiset"] = pankkisaamiset

    # Muut saamiset (ALV-saamiset 1763)
    report["muut_saamiset"] = bs_data["assets"].get("1763", (Decimal("0.00"), ""))[0]

    # Osakaslainat (Saamiset osakkailta 1755)
    report["osakaslainat"] = bs_data["assets"].get("1755", (Decimal("0.00"), ""))[0]
    report["varat_yhteensa"] = bs_data["total_assets"]

    # --- 4. Varallisuuslaskelma (Oma pääoma) ---
    if tulos < Decimal("0.00"):
        report["tilikauden_tappio"] = -tulos
        report["tilikauden_voitto"] = Decimal("0.00")
    else:
        report["tilikauden_tappio"] = Decimal("0.00")
        report["tilikauden_voitto"] = tulos

    muu_oma_paaoma = Decimal("0.00")
    for acc_num, (val, name) in bs_data["liabilities"].items():
        if acc_num.startswith(("20", "21", "22")) or acc_num == "2370":
            muu_oma_paaoma += val
    report["muu_oma_paaoma"] = muu_oma_paaoma

    report["edellisten_tilikausien_voitto"] = Decimal("0.00")
    report["edellisten_tilikausien_tappio"] = Decimal("0.00")
    report["oma_paaoma_yhteensa"] = muu_oma_paaoma + report["tilikauden_voitto"] - report["tilikauden_tappio"]

    # --- 5. Varallisuuslaskelma (Velat) ---
    report["ostovelat"] = bs_data["liabilities"].get("2871", (Decimal("0.00"), ""))[0]
    report["siirtovelat"] = bs_data["liabilities"].get("2979", (Decimal("0.00"), ""))[0]

    # 6B:ssä velat osakkaille on oma rivinsä; aiemmin 2941 meni muihin velkoihin.
    report["velat_osakkaille_6b"] = max(
        bs_data["liabilities"].get("2941", (Decimal("0.00"), ""))[0], Decimal("0.00")
    )
    muut_velat = Decimal("0.00")
    for acc_num, (val, name) in bs_data["liabilities"].items():
        if acc_num.startswith("29") and acc_num not in ("2979", "2941"):
            muut_velat += val
        elif acc_num == "2941" and val < 0:
            # Ylinosto on saaminen, ei velka; se näkyy osakastiedoissa osakaslainana.
            muut_velat += val
    report["muut_velat"] = muut_velat
    report["velat_yhteensa"] = (
        report["ostovelat"] + report["siirtovelat"] + report["velat_osakkaille_6b"] + report["muut_velat"]
    )

    # --- 5b. Osakastiedot ---
    # Osakaslaina pitää ilmoittaa myös osakastiedoissa osakkaittain. Vuoden 2025
    # ilmoituksessa se jäi nollaksi, vaikka varallisuuslaskelmassa oli oikea
    # summa, ja laina puuttui osakkaan esitäytetystä verotuksesta.
    report["velat_osakkaille"] = bs_data["liabilities"].get("2941", (Decimal("0.00"), ""))[0]
    report["osakastiedot"] = _shareholder_rows(
        shareholders, report["osakaslainat"], report["velat_osakkaille"]
    )

    # --- 6. Scanner for Extra Questions ---
    report["osingonjako_havaittu"] = False
    report["osingonjako_selite"] = "Ei havaittu osingonjakoa tai varojenjakoa (OmaVero: Ei)"
    
    report["omat_osakkeet_havaittu"] = False
    report["omat_osakkeet_selite"] = "Ei havaittu omien osakkeiden hankintaa tai luovutusta (OmaVero: Ei)"

    report["osakepaaoman_muutos_havaittu"] = False
    report["osakepaaoman_muutos_selite"] = "Osakepääomassa ei havaittu muutoksia (OmaVero: Ei ole muutettu)"

    report["omistusmuutos_selite"] = "Ei havaittavissa (tarkista omistusmuutokset erikseen)"
    report["rahoituslaitos_selite"] = "Ei ole luottolaitos tai vakuutuslaitos (OmaVero: Ei)"
    report["muu_toiminta_selite"] = "Ei (yhtiö harjoittaa elinkeinotoimintaa)"

    if journal_rows:
        for row in journal_rows:
            desc = str(row.get("Selite", "")).lower()
            tili = str(row.get("Tili", ""))
            
            # Osingonjako / SVOP checking
            if ("osinko" in desc or "osingonjako" in desc or "varojenjako" in desc or ("svop" in desc)) and (not any(x in desc for x in ["workspace", "cloud", "server", "hosting"])):
                tili_num = tili.split()[0] if tili else ""
                if tili_num.startswith(("206", "296", "2370")):
                    # For 2025, SVOP distributions are not legally possible due to no confirmed financial statements.
                    is_2025 = any(".2025" in str(r.get("Pvm", "")) for r in journal_rows)
                    if is_2025 and tili_num.startswith("206"):
                        continue
                    report["osingonjako_havaittu"] = True
                    report["osingonjako_selite"] = f"Kyllä (Havaittu tapahtuma: '{row.get('Selite')}')"
            
            # Omat osakkeet checking
            if "omat osakkeet" in desc or "oman osakkeen" in desc:
                report["omat_osakkeet_havaittu"] = True
                report["omat_osakkeet_selite"] = f"Kyllä (Havaittu tapahtuma: '{row.get('Selite')}')"

            # Osakepääoman muutokset (usually tili 2000 or 2010)
            if tili.startswith(("2000", "2010")) or "osakepääoma" in desc or "osakepääoman" in desc:
                deb = Decimal(str(row.get("Debet", 0.0)))
                kred = Decimal(str(row.get("Kredit", 0.0)))
                if deb != 0 or kred != 0:
                    report["osakepaaoman_muutos_havaittu"] = True
                    report["osakepaaoman_muutos_selite"] = f"Kyllä (Havaittu muutos tiliä {tili} koskien)"

    return report


def _fmt_amount(value):
    return "jaa osakkaittain (tilit 1755/2941)" if value is None else f"{value:.2f}"


def shareholder_lines(report):
    """Osakastietojen rivit (kenttä, arvo) CSV:hen ja PDF:ään."""
    rows = report.get("osakastiedot") or []
    if not rows:
        return [
            (
                "Osakastiedot puuttuvat",
                "lisää rebuild_config.json:iin shareholders: [{name, shares, ownership}]",
            )
        ]
    lines = []
    for r in rows:
        shares = "" if r["shares"] is None else f"{r['shares']} kpl"
        lines.append((f"Osakas: {r['name']}", f"{shares}, {r['ownership']} %, henkilötunnus OmaVerossa"))
        lines.append(("  Osakaslainat 31.12. (1755 + ylinosto 2941)", _fmt_amount(r["osakaslainat"])))
        lines.append(("  Yhtiön velat osakkaalle 31.12.", _fmt_amount(r["velat_osakkaalle"])))
    if any((r["osakaslainat"] or 0) > 0 for r in rows):
        lines.append(
            (
                "Muista vuosi-ilmoitus 7851",
                "vuoden aikana nostetut ja takaisin maksetut osakaslainat (TVL 53 a §), määräaika helmikuussa",
            )
        )
    return lines


def generate_tax_report_csv(report, filepath):
    """
    Saves the computed tax return data as a semicolon-separated CSV file.
    """
    os.makedirs(os.path.dirname(filepath), exist_ok=True)
    with open(filepath, mode="w", encoding="utf-8", newline="") as f:
        # csv_safety.escape_row estää solujen tulkitsemisen kaavoiksi taulukkolaskennassa
        class SafeWriter:
            def __init__(self, w):
                self._w = w

            def writerow(self, row):
                self._w.writerow(escape_row(row))

        writer = SafeWriter(csv.writer(f, delimiter=";"))
        writer.writerow(["OmaVero Kenttä", "Kirjanpito / Summa"])
        writer.writerow(["--- TULOVEROLASKELMA ---", ""])
        writer.writerow(["Liikevaihto", f"{report['liikevaihto']:.2f}"])
        writer.writerow(["Korkotuotot", f"{report['korkotuotot']:.2f}"])
        writer.writerow(["Muut rahoitustuotot", f"{report['muut_rahoitustuotot']:.2f}"])
        writer.writerow(["Saadut konserniavustukset", f"{report.get('saadut_konserniavustukset', Decimal('0.00')):.2f}"])
        writer.writerow(["Tuotot yhteensä", f"{report['tuotot_yhteensa']:.2f}"])
        writer.writerow(["Ostot ja varastojen muutokset", f"{report['materiaalit_palvelut']:.2f}"])
        writer.writerow(["Palkat ja palkkiot", f"{report['palkat_palkkiot']:.2f}"])
        writer.writerow(["Eläkekulut", f"{report['elakekulut']:.2f}"])
        writer.writerow(["Muut henkilösivukulut", f"{report['muut_henkilosivukulut']:.2f}"])
        writer.writerow(["Poistot", f"{report['poistot']:.2f}"])
        writer.writerow(["Muut vähennyskelpoiset kulut", f"{report['toiminnan_muut_kulut']:.2f}"])
        writer.writerow(["Rahoituskulut", f"{report.get('rahoituskulut', Decimal('0.00')):.2f}"])
        writer.writerow(["Annetut konserniavustukset", f"{report.get('annetut_konserniavustukset', Decimal('0.00')):.2f}"])
        writer.writerow(["Muut tilinpäätössiirrot (netto)", f"{report.get('tilinpaatossiirrot', Decimal('0.00')):.2f}"])
        writer.writerow(["Vähennyskelpoiset kulut yhteensä", f"{report['kulut_yhteensa']:.2f}"])
        writer.writerow(["Vähennyskelvottomat kulut", f"{report.get('vahennyskelvottomat_kulut', Decimal('0.00')):.2f}"])
        writer.writerow(["Verotettava tulos", f"{report['verotettava_tulos']:.2f}"])
        writer.writerow(["Verotuksessa vahvistettava tappio", f"{report['verotuksessa_vahvistettava_tappio']:.2f}"])
        if report.get("tarkista_siirrot"):
            writer.writerow([SIIRTO_HUOMAUTUS, ""])
        writer.writerow(["", ""])
        writer.writerow(["--- VARALLISUUSLASKELMA ---", ""])
        writer.writerow(["Myyntisaamiset", f"{report['myyntisaamiset']:.2f}"])
        writer.writerow(["Siirtosaamiset", f"{report['siirtosaamiset']:.2f}"])
        writer.writerow(["Pankkisaamiset", f"{report['pankkisaamiset']:.2f}"])
        writer.writerow(["Muut saamiset", f"{report['muut_saamiset']:.2f}"])
        writer.writerow(["Osakaslainat", f"{report['osakaslainat']:.2f}"])
        writer.writerow(["Varat yhteensä", f"{report['varat_yhteensa']:.2f}"])
        writer.writerow(["Muu oma pääoma (esim. SVOP)", f"{report['muu_oma_paaoma']:.2f}"])
        writer.writerow(["Tilikauden tappio (oma pääoma)", f"{report['tilikauden_tappio']:.2f}"])
        writer.writerow(["Oma pääoma yhteensä", f"{report['oma_paaoma_yhteensa']:.2f}"])
        writer.writerow(["Ostovelat", f"{report['ostovelat']:.2f}"])
        writer.writerow(["Siirtovelat", f"{report['siirtovelat']:.2f}"])
        writer.writerow(["Velat osakkaille", f"{report.get('velat_osakkaille_6b', Decimal('0.00')):.2f}"])
        writer.writerow(["Muut velat", f"{report['muut_velat']:.2f}"])
        writer.writerow(["Velat yhteensä", f"{report['velat_yhteensa']:.2f}"])
        writer.writerow(["", ""])
        writer.writerow(["--- OSAKASTIEDOT (omistus vähintään 10 %) ---", ""])
        for label, value in shareholder_lines(report):
            writer.writerow([label, value])
        writer.writerow(["", ""])
        writer.writerow(["--- LISÄKYSYMYKSET JA SELVITYKSET ---", ""])
        writer.writerow(["Omistajanvaihdokset (> 50 %)", report.get("omistusmuutos_selite", "")])
        writer.writerow(["Päätös varojenjaosta / osingosta", report.get("osingonjako_selite", "")])
        writer.writerow(["Hankittu/luovutettu omia osakkeita", report.get("omat_osakkeet_selite", "")])
        writer.writerow(["Osakepääoman muutokset", report.get("osakepaaoman_muutos_selite", "")])
        writer.writerow(["Luottolaitos tai vakuutuslaitos", report.get("rahoituslaitos_selite", "")])
        writer.writerow(["Vain muuta kuin elinkeinotoimintaa", report.get("muu_toiminta_selite", "")])

def generate_tax_report_pdf(
    report, filepath, year, company_name="Esimerkki Yritys Oy", business_id="1234567-8"
):
    """
    Generates a styled PDF report for Veroilmoitus 6B using ReportLab.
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

    # Premium styles matching design rules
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

    story.append(Paragraph("Elinkeinotoiminnan veroilmoitus (6B)", title_style))

    meta_lines = []
    if company_name:
        meta_lines.append(f"<b>Yritys:</b> {company_name}")
    if business_id:
        meta_lines.append(f"<b>Y-tunnus:</b> {business_id}")
    if year:
        meta_lines.append(f"<b>Verovuosi:</b> {year}")

    story.append(Paragraph("<br/>".join(meta_lines), meta_style))
    story.append(Spacer(1, 10))

    # Construct rows
    rows = [
        # Part 1: Tuloverolaskelma (Tuotot)
        ("heading", "1. Tuloverolaskelma – Tuotot", None, "heading"),
        ("liikevaihto", "Liikevaihto", report["liikevaihto"], "info"),
        ("korkotuotot", "Korkotuotot", report["korkotuotot"], "info"),
        ("muut_rahoitustuotot", "Muut rahoitustuotot", report["muut_rahoitustuotot"], "info"),
        ("saadut_konserniavustukset", "Saadut konserniavustukset", report.get("saadut_konserniavustukset", Decimal("0.00")), "info"),
        ("tuotot_yhteensa", "Veronalaiset tuotot yhteensä", report["tuotot_yhteensa"], "subtotal"),
        
        # Part 2: Tuloverolaskelma (Kulut)
        ("heading", "1. Tuloverolaskelma – Kulut", None, "heading"),
        ("materiaalit_palvelut", "Ostot ja varastojen muutokset", report["materiaalit_palvelut"], "info"),
        ("palkat_palkkiot", "Palkat ja palkkiot", report["palkat_palkkiot"], "info"),
        ("elakekulut", "Eläkekulut", report["elakekulut"], "info"),
        ("muut_henkilosivukulut", "Muut henkilösivukulut", report["muut_henkilosivukulut"], "info"),
        ("poistot", "Poistot", report["poistot"], "info"),
        ("toiminnan_muut_kulut", "Muut vähennyskelpoiset kulut", report["toiminnan_muut_kulut"], "info"),
        ("rahoituskulut", "Rahoituskulut", report["rahoituskulut"], "info"),
        ("annetut_konserniavustukset", "Annetut konserniavustukset", report.get("annetut_konserniavustukset", Decimal("0.00")), "info"),
        ("tilinpaatossiirrot", "Muut tilinpäätössiirrot (poistoero, varaukset, netto)", report.get("tilinpaatossiirrot", Decimal("0.00")), "info"),
        ("kulut_yhteensa", "Vähennyskelpoiset kulut yhteensä", report["kulut_yhteensa"], "subtotal"),
        ("vahennyskelvottomat_kulut", "Vähennyskelvottomat kulut", report.get("vahennyskelvottomat_kulut", Decimal("0.00")), "info"),
        
        # Part 3: Tuloksen yhteenveto
        ("heading", "Verotettava tulos / Tappio", None, "heading"),
        ("verotettava_tulos", "Verotettava tulos", report["verotettava_tulos"], "total"),
        ("verotuksessa_vahvistettava_tappio", "Verotuksessa vahvistettava tappio", report["verotuksessa_vahvistettava_tappio"], "total"),
        *(
            [("heading", SIIRTO_HUOMAUTUS, None, "heading")]
            if report.get("tarkista_siirrot")
            else []
        ),

        # Part 4: Varallisuuslaskelma (Varat)
        ("heading", "2. Varallisuuslaskelma – Varat", None, "heading"),
        ("myyntisaamiset", "Myyntisaamiset", report["myyntisaamiset"], "info"),
        ("siirtosaamiset", "Siirtosaamiset", report["siirtosaamiset"], "info"),
        ("pankkisaamiset", "Pankkisaamiset (Rahat ja pankkisaamiset)", report["pankkisaamiset"], "info"),
        ("muut_saamiset", "Muut saamiset (esim. ALV-saamiset)", report["muut_saamiset"], "info"),
        ("osakaslainat", "Osakaslainat", report["osakaslainat"], "info"),
        ("varat_yhteensa", "Varat yhteensä", report["varat_yhteensa"], "subtotal"),

        # Part 5: Varallisuuslaskelma (Oma pääoma)
        ("heading", "2. Varallisuuslaskelma – Oma pääoma", None, "heading"),
        ("muu_oma_paaoma", "Osakepääoma ja muut rahastot (esim. SVOP)", report["muu_oma_paaoma"], "info"),
        ("tilikauden_tappio", "Tilikauden tappio", report["tilikauden_tappio"], "info"),
        ("tilikauden_voitto", "Tilikauden voitto", report["tilikauden_voitto"], "info"),
        ("oma_paaoma_yhteensa", "Oma pääoma yhteensä", report["oma_paaoma_yhteensa"], "subtotal"),

        # Part 6: Varallisuuslaskelma (Velat)
        ("heading", "2. Varallisuuslaskelma – Velat", None, "heading"),
        ("ostovelat", "Ostovelat", report["ostovelat"], "info"),
        ("siirtovelat", "Siirtovelat", report["siirtovelat"], "info"),
        ("velat_osakkaille_6b", "Velat osakkaille", report.get("velat_osakkaille_6b", Decimal("0.00")), "info"),
        ("muut_velat", "Muut velat (esim. ALV-velat)", report["muut_velat"], "info"),
        ("velat_yhteensa", "Velat yhteensä", report["velat_yhteensa"], "subtotal"),

        # Part 7: Osakastiedot
        ("heading", "3. Osakastiedot (omistus vähintään 10 %)", None, "heading"),
        *[("osakas", label, value, "text_desc") for label, value in shareholder_lines(report)],

        # Part 8: Lisäkysymykset ja selvitykset
        ("heading", "4. Lisäkysymykset ja selvitykset", None, "heading"),
        ("omistusmuutos", "Omistajanvaihdokset (> 50 %)", report.get("omistusmuutos_selite", ""), "text_desc"),
        ("osingonjako", "Päätös varojenjaosta / osingosta", report.get("osingonjako_selite", ""), "text_desc"),
        ("omat_osakkeet", "Hankittu/luovutettu omia osakkeita", report.get("omat_osakkeet_selite", ""), "text_desc"),
        ("osakepaaoma", "Osakepääoman muutokset", report.get("osakepaaoman_muutos_selite", ""), "text_desc"),
        ("rahoituslaitos", "Luottolaitos tai vakuutuslaitos", report.get("rahoituslaitos_selite", ""), "text_desc"),
        ("muu_toiminta", "Vain muuta kuin elinkeinotoimintaa", report.get("muu_toiminta_selite", ""), "text_desc"),
    ]

    table_data = []
    # Header row
    table_data.append(
        [
            Paragraph("<b>Kenttä / Kohde</b>", text_bold),
            Paragraph("<b>Arvo / Tieto</b>", amount_bold),
        ]
    )

    t_styles = [
        ("LINEBELOW", (0, 0), (-1, 0), 1.5, colors.HexColor("#1A365D")),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]

    for idx, (code, label, val, row_type) in enumerate(rows, start=1):
        if row_type == "heading":
            p_label = Paragraph(f"<b>{label}</b>", section_heading_style)
            p_val = Paragraph("", amount_style)
            table_data.append([p_label, p_val])
            t_styles.append(("SPAN", (0, idx), (-1, idx)))
            t_styles.append(
                ("BACKGROUND", (0, idx), (-1, idx), colors.HexColor("#EDF2F7"))
            )
            t_styles.append(("TOPPADDING", (0, idx), (-1, idx), 6))
            t_styles.append(("BOTTOMPADDING", (0, idx), (-1, idx), 6))
            continue

        if row_type == "text_desc":
            p_label = Paragraph(label, text_bold)
            p_val = Paragraph(str(val), text_style)
            if idx % 2 == 0:
                t_styles.append(
                    ("BACKGROUND", (0, idx), (-1, idx), colors.HexColor("#F7FAFC"))
                )
            table_data.append([p_label, p_val])
            continue

        val_str = f"{val:.2f}".replace(".", ",")

        if row_type == "total":
            p_label = Paragraph(f"<b>{label}</b>", text_bold)
            p_val = Paragraph(f"<b>{val_str}</b>", amount_bold)
            t_styles.append(
                ("BACKGROUND", (0, idx), (-1, idx), colors.HexColor("#CBD5E0"))
            )
            t_styles.append(
                ("LINEABOVE", (0, idx), (-1, idx), 1.0, colors.HexColor("#1A365D"))
            )
            t_styles.append(
                ("LINEBELOW", (0, idx), (-1, idx), 1.5, colors.HexColor("#1A365D"))
            )
            t_styles.append(("TOPPADDING", (0, idx), (-1, idx), 6))
            t_styles.append(("BOTTOMPADDING", (0, idx), (-1, idx), 6))
        elif row_type == "subtotal":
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
            p_label = Paragraph(label, text_style)
            p_val = Paragraph(val_str, amount_style)
            if idx % 2 == 0:
                t_styles.append(
                    ("BACKGROUND", (0, idx), (-1, idx), colors.HexColor("#F7FAFC"))
                )

        table_data.append([p_label, p_val])

    # Table columns widths: 230 pt for label, 257 pt for amount/desc (Total: 487)
    table = Table(table_data, colWidths=[230, 257])
    table.setStyle(TableStyle(t_styles))
    story.append(table)

    doc.build(story)
