"""Verovapaat nostot ja osakastaseen analyysi TUI:lle ja raporteille."""

import sqlite3
from decimal import Decimal, InvalidOperation
from typing import Any


def _to_decimal(val: Any) -> Decimal:
    if val is None:
        return Decimal("0.00")
    if isinstance(val, Decimal):
        return val
    try:
        return Decimal(str(val)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal("0.00")


def _format_eur(val: Decimal) -> str:
    s = f"{val:,.2f}".replace(",", " ").replace(".", ",")
    return f"{s} €"


def get_shareholder_balances(db_path_or_conn, year: str) -> dict[str, Any]:
    """Hakee osakastilien saldot ja avoimet päivärahat SQLite-kannasta."""
    should_close = False
    if isinstance(db_path_or_conn, (str, bytes)):
        conn = sqlite3.connect(db_path_or_conn)
        should_close = True
    else:
        conn = db_path_or_conn

    try:
        cur = conn.cursor()

        # 1755: Saamiset osakkailta (Debet - Kredit)
        cur.execute(
            "SELECT SUM(COALESCE(debet, 0)) - SUM(COALESCE(kredit, 0)) "
            "FROM journal_entries WHERE year = ? AND tili LIKE '1755%'",
            (str(year),),
        )
        row = cur.fetchone()
        saamiset = _to_decimal(row[0]) if row and row[0] is not None else Decimal("0.00")

        # 2941: Velat osakkaille (Kredit - Debet)
        cur.execute(
            "SELECT SUM(COALESCE(kredit, 0)) - SUM(COALESCE(debet, 0)) "
            "FROM journal_entries WHERE year = ? AND tili LIKE '2941%'",
            (str(year),),
        )
        row = cur.fetchone()
        velat = _to_decimal(row[0]) if row and row[0] is not None else Decimal("0.00")

        # 2061: SVOP-rahasto (Kredit - Debet)
        cur.execute(
            "SELECT SUM(COALESCE(kredit, 0)) - SUM(COALESCE(debet, 0)) "
            "FROM journal_entries WHERE year = ? AND tili LIKE '2061%'",
            (str(year),),
        )
        row = cur.fetchone()
        svop = _to_decimal(row[0]) if row and row[0] is not None else Decimal("0.00")

        # 2251: Edellisten tilikausien voitto/tappio (Kredit - Debet). Tappio
        # pienentää jakokelpoista vapaata omaa pääomaa (OYL 13:5).
        cur.execute(
            "SELECT SUM(COALESCE(kredit, 0)) - SUM(COALESCE(debet, 0)) "
            "FROM journal_entries WHERE year = ? AND tili LIKE '2251%'",
            (str(year),),
        )
        row = cur.fetchone()
        retained = _to_decimal(row[0]) if row and row[0] is not None else Decimal("0.00")

        # Luontoisedut ja verovapaat korvaukset (Debet)
        def _get_expense_sum(prefix: str) -> Decimal:
            cur.execute(
                "SELECT SUM(COALESCE(debet, 0)) - SUM(COALESCE(kredit, 0)) "
                "FROM journal_entries WHERE year = ? AND tili LIKE ?",
                (str(year), f"{prefix}%"),
            )
            r = cur.fetchone()
            return _to_decimal(r[0]) if r and r[0] is not None else Decimal("0.00")

        liikunta_used = _get_expense_sum("7073")
        km_used = _get_expense_sum("7870")
        kotimaa_pd_used = _get_expense_sum("7880")
        ulkomaa_pd_used = _get_expense_sum("7890")
        koulutus_used = _get_expense_sum("8340")
        tyoterveys_used = _get_expense_sum("7050")

        # Etsi maksamattomat päivärahat
        unpaid_per_diems = []
        cur.execute(
            "SELECT year, pvm, tosite, selite, debet "
            "FROM journal_entries "
            "WHERE tili LIKE '7890%' AND selite LIKE '%MAKSAMATTA%' "
            "ORDER BY pvm",
        )
        rows = cur.fetchall()
        for yr, pvm, tosite, selite, debet in rows:
            amt = _to_decimal(debet)
            # Tarkistetaan erikoistapaus: 2025 matkoista 460/25 ja 498/25 maksettiin 20.7.2026 (T164/26)
            if yr == "2025" and str(year) == "2026" and tosite in ("460/25", "498/25"):
                continue
            unpaid_per_diems.append(
                {
                    "year": yr,
                    "pvm": pvm,
                    "tosite": tosite,
                    "selite": selite,
                    "amount": amt,
                }
            )

        return {
            "saamiset_osakkailta": saamiset,
            "velat_osakkaille": velat,
            "svop": svop,
            "retained_earnings": retained,
            "unpaid_per_diems": unpaid_per_diems,
            "liikunta_kulttuuri_used": liikunta_used,
            "kilometrikorvaukset_used": km_used,
            "paivarahat_kotimaa_used": kotimaa_pd_used,
            "paivarahat_ulkomaa_used": ulkomaa_pd_used,
            "koulutus_used": koulutus_used,
            "tyoterveys_used": tyoterveys_used,
        }
    finally:
        if should_close:
            conn.close()


# Omaehtoisen liikunta- ja kulttuuriedun verovapaa enimmäismäärä (TVL 69 § 5 mom):
# 540 € vuodesta 2026 (HE 113/2026; Verohallinnon ohje "Henkilökuntaedut
# verotuksessa", huomautus), aiemmin 400 €. Koskee myös yhtiössä tosiasiallisesti
# työskentelevää osakasta, vaikka tämä ei nostaisi palkkaa (ohjeen kohta 2.3.3).
LIIKUNTA_CAP = {2025: Decimal("400.00")}
LIIKUNTA_CAP_DEFAULT = Decimal("540.00")


def liikunta_cap(year) -> Decimal:
    try:
        return LIIKUNTA_CAP.get(int(year), LIIKUNTA_CAP_DEFAULT if int(year) >= 2026 else Decimal("400.00"))
    except (TypeError, ValueError):
        return LIIKUNTA_CAP_DEFAULT


def calculate_tax_free_withdrawals(balances: dict[str, Any], year=None) -> dict[str, Any]:
    """Mitä osakas voi nostaa muuten kuin palkkana, kun velat kuitataan ensin.

    - 2941 Velat osakkaille: positiivinen = yhtiö velkaa osakkaalle,
      negatiivinen = osakas on nostanut yli (osakaslainaa tältä vuodelta).
    - 1755 Saamiset osakkailta: osakkaan velka yhtiölle (aiempien vuosien
      osakaslaina).
    - SVOP-palautus: enintään jakokelpoinen vapaa oma pääoma viimeksi
      vahvistetun tilinpäätöksen mukaan (OYL 13:5), eli SVOP miinus kertyneet
      tappiot. Palautus kuitataan ensin osakkaan velkaa vastaan, rahaa ei liiku.
      Verotetaan luovutuksena (TVL 45 a §), kun sijoittaja saa oman alle
      10 vuotta vanhan sijoituksensa takaisin; voitto 0 €, jos palautus
      vastaa hankintamenoa (Verohallinnon ohje VH/7443/00.01.00/2024).
    - Päivärahat on kirjattu 2941:een (D 78xx / K 2941), joten ne sisältyvät
      jo yhtiön velkaan osakkaalle eikä niitä lasketa toiseen kertaan.
    """
    saamiset = _to_decimal(balances.get("saamiset_osakkailta"))
    velat = _to_decimal(balances.get("velat_osakkaille"))
    svop = max(Decimal("0.00"), _to_decimal(balances.get("svop")))
    retained = _to_decimal(balances.get("retained_earnings"))

    owed_to_owner = max(Decimal("0.00"), velat)
    overdraft = max(Decimal("0.00"), -velat)  # tämän vuoden osakaslaina
    shareholder_debt = saamiset + overdraft
    net = owed_to_owner - shareholder_debt  # + yhtiö velkaa, - osakas velkaa

    svop_cap = max(Decimal("0.00"), min(svop, svop + retained))
    after_svop = net + svop_cap
    withdrawable = max(Decimal("0.00"), after_svop)
    debt_after_svop = max(Decimal("0.00"), -after_svop)
    svop_offset = min(svop_cap, max(Decimal("0.00"), -net))

    cap = liikunta_cap(year)
    liikunta_used = _to_decimal(balances.get("liikunta_kulttuuri_used"))
    benefits = {
        "liikunta_kulttuuri_used": liikunta_used,
        "liikunta_kulttuuri_cap": cap,
        "liikunta_kulttuuri_remaining": max(Decimal("0.00"), cap - liikunta_used),
        "kilometrikorvaukset_used": _to_decimal(balances.get("kilometrikorvaukset_used")),
        "koulutus_used": _to_decimal(balances.get("koulutus_used")),
        "tyoterveys_used": _to_decimal(balances.get("tyoterveys_used")),
    }

    recommendations = []
    if overdraft > 0:
        recommendations.append(
            f"Maksa yhtiölle {_format_eur(overdraft)} ennen 31.12. tai kuittaa kulukorvauksilla: "
            "vuoden lopussa maksamaton osakaslaina on pääomatuloa (TVL 53 a §)."
        )
    if svop_offset > 0:
        recommendations.append(
            f"SVOP-palautus {_format_eur(svop_offset)} kuitataan osakkaan velkaa vastaan "
            "(yhtiökokouksen päätös, kirjaus D 2061 / K 1755)."
        )
    if debt_after_svop > 0:
        recommendations.append(
            f"Kuittauksen jälkeen osakas on yhä velkaa {_format_eur(debt_after_svop)}: "
            "lyhennä tai kuittaa kulukorvauksilla/osingoilla myöhemmin."
        )
    if benefits["liikunta_kulttuuri_remaining"] > 0:
        recommendations.append(
            f"Liikunta- ja kulttuurietua käyttämättä {_format_eur(benefits['liikunta_kulttuuri_remaining'])} "
            "(ei rahana: ePassi/Smartum tms.)."
        )

    return {
        "owed_to_owner": owed_to_owner,
        "overdraft": overdraft,
        "shareholder_debt": shareholder_debt,
        "net_position": net,
        "svop": svop,
        "retained_earnings": retained,
        "svop_cap": svop_cap,
        "svop_offset": svop_offset,
        "debt_after_svop": debt_after_svop,
        "withdrawable": withdrawable,
        "has_debt_warning": shareholder_debt > 0,
        "benefits": benefits,
        "recommendations": recommendations,
        # Vanhat avaimet (raportit ja testit)
        "tax_free_loans_repayable": owed_to_owner,
        "tax_free_svop_available": svop_cap,
        "tax_free_per_diems": Decimal("0.00"),
        "total_tax_free_capacity": withdrawable,
    }


def format_shareholder_summary(summary: dict[str, Any], year: str, rich_markup: bool = True) -> str:
    """Osakkaan ja yhtiön välinen tase sekä ei-palkkana nostettava määrä."""

    def tag(name, text):
        return f"[{name}]{text}[/{name}]" if rich_markup else text

    e = _format_eur
    lines = [f"\n{tag('bold', f'OSAKKAAN NOSTOT MUUTEN KUIN PALKKANA ({year}):')}"]
    if summary["owed_to_owner"] > 0:
        lines.append(f"  Yhtiö velkaa osakkaalle (2941):     {e(summary['owed_to_owner']):>12}")
    if summary["overdraft"] > 0:
        lines.append(
            f"  Nostettu yli (2941, tämä vuosi):    {e(-summary['overdraft']):>12}  "
            + tag("red", "osakaslainaa: maksa takaisin ennen 31.12. (TVL 53 a §)")
        )
    if summary["shareholder_debt"] - summary["overdraft"] > 0:
        lines.append(
            f"  Osakaslaina aiemmilta vuosilta (1755): {e(-(summary['shareholder_debt'] - summary['overdraft'])):>9}"
        )
    lines.append(
        f"  SVOP-palautusvara (OYL 13:5):       {e(summary['svop_cap']):>12}  "
        + tag("dim", f"SVOP {e(summary['svop'])} - tappiot {e(max(Decimal('0'), -summary['retained_earnings']))}, "
              "vaatii yhtiökokouksen päätöksen")
    )
    lines.append(f"  {'-' * 50}")
    if summary["withdrawable"] > 0:
        lines.append(
            "  " + tag("bold", f"Nostettavissa kuittausten jälkeen:  {e(summary['withdrawable']):>12}")
            + "  " + tag("green", "(verovapaa)")
        )
    else:
        lines.append(
            "  " + tag("bold", f"Nostettavissa kuittausten jälkeen:  {e(Decimal('0')):>12}")
            + "  " + tag("yellow", f"osakas velkaa yhtiölle {e(summary['debt_after_svop'])} SVOP-kuittauksenkin jälkeen")
        )
    for r in summary["recommendations"]:
        lines.append(f"  -> {r}")
    b = summary["benefits"]
    lines.append(
        f"\n  Liikunta ja kulttuuri (7073): {e(b['liikunta_kulttuuri_used'])} käytetty, "
        f"jäljellä {e(b['liikunta_kulttuuri_remaining'])} / {e(b['liikunta_kulttuuri_cap'])}"
    )
    if b["kilometrikorvaukset_used"] > 0:
        lines.append(f"  Kilometrikorvaukset (7870): {e(b['kilometrikorvaukset_used'])}")
    return "\n".join(lines) + "\n"


TAX_PLANNING_TIPS: list[dict[str, str]] = [
    {
        "title": "Pääomalaina (OYL 12 luku)",
        "text": "Laina yhtiölle voidaan kirjata pääomalainana, jolle yhtiö maksaa markkinaehtoista korkoa. Korko on osakkaalle pääomatuloa (30 %), ei palkkaveroja tai eläkemaksuja.",
    },
    {
        "title": "Omien osakkeiden hankkiminen (OYL 15 luku)",
        "text": "Yhtiö voi hankkia omia osakkeitaan. Verotetaan luovutusvoittona, jolloin yli 10v omistuksella hankintameno-olettama on 40 % (efektiivinen vero vain 18 %).",
    },
    {
        "title": "Työhuoneen vuokraus omasta asunnosta",
        "text": "Yhtiö voi vuokrata osakkaalta erillisen työtilan käypään markkinavuokraan. Yhtiö vähentää vuokran 100 % tuloksesta ja osakas ilmoittaa pääomatulona (josta voi vähentää kulut).",
    },
    {
        "title": "Laitteiden ja tekijänoikeuksien lisensointi",
        "text": "Osakas voi vuokrata omia työvälineitään yhtiölle tai laskuttaa rojaltia tekijänoikeuksista pääomatulona ilman palkkasivukuluja.",
    },
    {
        "title": "Holding-yhtiörakenne ja osakevaihto (EVL 52 f §)",
        "text": "Liiketoiminta voidaan siirtää holdingyhtiön alle veroneutraalilla osakevaihdolla. Emoyhtiö vastaanottaa osingot verovapaasti ja kasvattaa nettovarallisuutta huojennettua osinkoa varten.",
    },
    {
        "title": "Verovapaat vuotuiset henkilöstöedut (TVL 69 §)",
        "text": "Yhtiössä työskentelevä osakas voi saada henkilökuntaedut verovapaasti, vaikka ei nostaisi palkkaa: liikunta/kulttuuri (540 €/v vuodesta 2026) ja sopimuspohjainen työterveyshuolto.",
    },
]


def get_tax_planning_tips() -> list[dict[str, str]]:
    """Palauttaa OYL- ja verosuunnitteluvinkit."""
    return TAX_PLANNING_TIPS


def get_daily_tax_tip() -> dict[str, str]:
    """Palauttaa päivään perustuvan verosuunnitteluvinkin."""
    import datetime

    idx = datetime.date.today().toordinal() % len(TAX_PLANNING_TIPS)
    return TAX_PLANNING_TIPS[idx]
