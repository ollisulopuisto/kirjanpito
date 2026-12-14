"""Verotilin tapahtumat kirjanpidon näkökulmasta.

Yksi tietomalli kahdelle lähteelle: Vero API:n GetTransactions-vastaus ja
OmaVeron tapahtumahaun CSV-vienti (Tapahtumat <Y-tunnus>.csv, UTF-16,
sarkaineroteltu). CSV toimii jo nyt; API korvaa sen, kun varmenne on.

Etumerkki kummassakin: veloitus (vero, korko, maksu) negatiivinen,
maksu ja hyvitys positiivinen.

Joulukuussa 2026 pääkirjasta puuttui 260,18 € verotilin veloituksia
(ALV:n viivästyskorko, tuloveron myöhästymismaksu, puhelinedun
sairausvakuutusmaksu), jotka tämä luokittelu olisi näyttänyt suoraan.
"""

import csv
import io
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

# Luokat ja tilit, joille veloitus kirjataan (verotili 2920 vastatilinä).
# None: veloitus on jo kirjanpidossa muuta kautta (ALV-kauden vero tulee
# 2939/1763-kirjauksista, maksut tiliotteelta).
ACCOUNTS = {
    "interest": "9540 Verojen viivästysseuraamukset",
    "penalty": "8770 Veronkorotukset, vähennyskelvottomat",
    "credit_interest": "9250 Muut korkotuotot",
}
# Palkanmaksun sotu ja ennakonpidätys kirjataan maksupäivänä velaksi (2921,
# 2923) ja eräpäivänä verotilille (payroll_taxes.clearing_vouchers, K 2920).
TAX_ACCOUNTS = {
    "SOC": "6300 Sairausvakuutusmaksut",
    "WTH": "2921 Ennakonpidätysvelka",
    "CIT": "9950 Veronpalautukset / jäännösverot",
}

TAX_TYPE_NAMES = {
    "Arvonlisävero": "VAT",
    "Yhteisön tulovero": "CIT",
    "Jäännösvero - yhteisön tulovero": "CIT",
    "Työnantajan sairausvakuutusmaksu": "SOC",
    "Työnantajan ennakonpidätys": "WTH",
    "Tulorekisteritiedot": "KTR",
    "Muut oma-aloitteiset verot": "XCR",
}


@dataclass(frozen=True)
class TaxEvent:
    posted: date | None
    effective: date | None
    due: date | None
    period: date | None
    tax_type: str  # API:n lyhenne (VAT, CIT, SOC, ...) tai "" maksulle
    kind: str  # tax | interest | penalty | payment | credit_interest | other
    text: str  # API:n tapahtumakoodi tai OmaVeron teksti
    amount: Decimal

    @property
    def account(self) -> str | None:
        """Kirjanpitotili, jolle veloitus kuuluu, tai None jos ei kirjata tästä."""
        if self.kind in ACCOUNTS:
            return ACCOUNTS[self.kind]
        if self.kind == "tax" and self.text != "Ennakkovero":
            return TAX_ACCOUNTS.get(self.tax_type)
        return None


def classify_code(code: str) -> str:
    """API:n TransactionType-koodi luokaksi.

    Koodit Vero API -portaalin GetTransactions-kuvauksesta. Ryhmittely
    perustuu koodin rakenteeseen: maksut (Maksu, MPCC*, PYCC*), korot
    (*DI*), hyvityskorot (*CIG, CVCIM, RFCIG), seuraamusmaksut (*DP*).
    """
    c = (code or "").upper()
    if c == "MAKSU" or c.startswith(("MPCC", "PYCC")):
        return "payment"
    if c in ("PICIG", "CVCIM", "CVCIG", "CVCIR", "RFCIG", "RNCIR"):
        return "credit_interest"
    if c.startswith(("PIDI", "RNDI", "WKDI", "CVDI")):
        return "interest"
    if c.startswith(("PIDP", "RNDP", "WKDP", "CVDP")) and c != "RNDPI":
        return "penalty"
    if c.startswith(("RNDT", "CVDT", "RNDTA")):
        return "tax"
    if c.startswith("RV"):  # peruutus: luokka edeltävän mukaan, etumerkki kertoo suunnan
        return {"I": "interest", "P": "penalty", "T": "tax"}.get(c[3:4], "other")
    return "other"


def classify_text(text: str) -> str:
    """OmaVeron CSV:n Tapahtuma-teksti luokaksi."""
    t = (text or "").strip().lower()
    if t == "maksu":
        return "payment"
    if t.startswith("hyvityskorko"):
        return "credit_interest"
    if "viivästyskorko" in t:
        return "interest"
    if t.startswith(("myöhästymismaksu", "veronkorotus", "laiminlyöntimaksu")):
        return "penalty"
    if t.startswith(("vero", "jäännösvero", "ennakkovero", "lisäennakko")):
        return "tax"
    return "other"


def _date(value) -> date | None:
    s = str(value or "").strip()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except ValueError:
            continue
    return None


def _dec(value) -> Decimal:
    s = str(value or "").replace("\xa0", "").replace(" ", "").replace(",", ".")
    try:
        return Decimal(s) if s else Decimal(0)
    except InvalidOperation:
        return Decimal(0)


def from_api(transactions: list[dict]) -> list[TaxEvent]:
    out = []
    for t in transactions or []:
        code = str(t.get("TransactionType") or "")
        out.append(
            TaxEvent(
                posted=_date(t.get("PostedDate")),
                effective=_date(t.get("EffectiveDate")),
                due=_date(t.get("DueDate")),
                period=_date(t.get("FilingPeriod")),
                tax_type=str(t.get("TaxType") or ""),
                kind=classify_code(code),
                text=code,
                amount=_dec(t.get("Amount")),
            )
        )
    return out


def read_omavero_csv(raw: bytes) -> list[TaxEvent]:
    """OmaVeron tapahtumahaun CSV (UTF-16 tai UTF-8, sarkaimet)."""
    for enc in ("utf-16", "utf-8-sig"):
        try:
            text = raw.decode(enc)
            if "Tapahtuma" in text:
                break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("Tuntematon merkistö: odotettiin OmaVeron CSV-vientiä.")
    reader = csv.DictReader(io.StringIO(text.replace("\r\n", "\n")), delimiter="\t")
    out = []
    for r in reader:
        tapahtuma = (r.get("Tapahtuma") or "").strip()
        if not tapahtuma:
            continue
        verolaji = (r.get("Verolaji") or "").strip()
        out.append(
            TaxEvent(
                posted=_date(r.get("Kirjauspäivä")),
                effective=_date(r.get("Arvopäivä")),
                due=_date(r.get("Eräpäivä")),
                period=_date(r.get("Kausi")),
                tax_type=TAX_TYPE_NAMES.get(verolaji, verolaji),
                kind=classify_text(tapahtuma),
                text=tapahtuma,
                amount=_dec(r.get("Määrä, €")),
            )
        )
    return out


def charges_by_account(events: list[TaxEvent], year: int | None = None) -> dict[str, Decimal]:
    """Kirjattavat veloitukset tileittäin (positiivisena kuluna).

    year rajaa kirjauspäivän mukaan. Peruutukset (positiiviset rivit samassa
    luokassa) nettoutuvat: esim. jäännösvero 2 000 € veloitettiin ja
    peruttiin, eikä se näy tässä.
    """
    totals: dict[str, Decimal] = {}
    for e in events:
        if year and (e.posted is None or e.posted.year != year):
            continue
        account = e.account
        if account:
            totals[account] = totals.get(account, Decimal(0)) - e.amount
    return {a: v for a, v in totals.items() if v != 0}


def reconcile(
    events: list[TaxEvent], ledger_rows: list[dict], year: int, opening_covers_earlier: bool = True
) -> dict:
    """Verotilin veloitukset vs. pääkirja: mitä puuttuu kirjanpidosta.

    Pääkirjassa verotilin veloitukset näkyvät tilin 2920 kredit-kirjauksina.
    Edellisen kauden veloitukset, jotka OmaVero kirjasi vasta tänä vuonna
    (esim. tulorekisterin myöhästymismaksut 9/2025 kirjattu 9.1.2026), on
    usein jo jaksotettu edelliselle vuodelle ja ovat avaavassa saldossa.
    Siksi ne vähennetään avaavan saldon (AS-tosite) verran.

    opening_covers_earlier=False API-datalle: API ei palauta tulorekisterin
    (KTR) veloituksia, jotka ovat juuri ne avaavassa saldossa olevat erät
    (2 x 135 € 9.1.2026). Muut edellisen kauden veloitukset (ALV- ja
    tuloveron seuraamukset) kirjataan tälle vuodelle, joten niitä ei
    vähennetä.
    """
    year_start = date(year, 1, 1)
    charges = charges_by_account(events, year)
    total = sum(charges.values(), Decimal(0))
    earlier = -sum(
        (e.amount for e in events
         if e.account and e.posted and e.posted.year == year and e.period and e.period < year_start
         and e.kind != "interest"),
        Decimal(0),
    )
    opening = Decimal(0)
    booked = Decimal(0)
    for r in ledger_rows:
        if not str(r.get("Tili", "")).startswith("2920"):
            continue
        credit = _dec(r.get("Kredit") or r.get("Kredit €"))
        debit = _dec(r.get("Debet") or r.get("Debet €"))
        if str(r.get("Tosite", "")).upper().startswith("AS"):
            opening += credit - debit
            continue
        # Maksut veloittavat 2920:ta; veloitukset hyvittävät sitä.
        booked += credit
    covered = min(earlier, max(opening, Decimal(0))) if opening_covers_earlier else Decimal(0)
    missing = total - covered - booked
    return {
        "charges": charges,
        "total": total,
        "covered_by_opening": covered,
        "booked": booked,
        "missing": missing,
    }
