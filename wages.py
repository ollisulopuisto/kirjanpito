"""Palkanmaksu käyttöliittymästä: laskelma, tulorekisteri-ilmoitus, tosite ja maksu.

Järjestys on ilmoitus, tosite, Wise-luonnos. Jos ilmoitus ei mene läpi, mitään
ei kirjata; jos lähetyksen tulos jää epäselväksi, siitä jää merkintä lokiin ja
seuraava yritys varoittaa, jottei samaa palkkaa ilmoiteta kahdesti.
"""

import uuid
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

import tulorekisteri as tr
from reimbursements import OWNER_LOAN, OWNER_PAYABLE
from tax_report import corporate_tax_rate

ZERO = Decimal("0.00")
WAGES = "5600 Johdon palkat"
PHONE_BENEFIT = "5730 Johdon puhelinedut"
BENEFIT_CONTRA = "5990 Luontoisetujen vastatili"
SOTU_EXPENSE = "6300 Sairausvakuutusmaksut"
SOTU_LIABILITY = "2923 Sairausvakuutusmaksuvelka"
WITHHOLDING_LIABILITY = "2921 Ennakonpidätysvelka"


BASES = {
    "gross": "Bruttopalkka",
    "net": "Käteen verojen jälkeen",
    "cost": "Kokonaiskulu yhtiölle",
}


@dataclass
class WageForm:
    payment_date: date
    start: date
    end: date
    amount: Decimal
    phone_benefit: Decimal = ZERO
    percent: Decimal | None = None  # None = verokortti Verolta
    loan_offset: Decimal = ZERO
    wise_draft: bool = True
    basis: str = "gross"  # mitä amount tarkoittaa, ks. BASES


def prepare(form: WageForm, loan: Decimal) -> tr.Payslip:
    """Tarkistettu palkkalaskelma. Hakee verokortin, jos prosenttia ei annettu."""
    items = [tr.PayItem(tr.AIKAPALKKA, form.amount)]
    if form.phone_benefit:
        items.append(tr.PayItem(tr.PUHELINETU, form.phone_benefit))
    slip = tr.prepare_wage(form.payment_date, form.start, form.end, items, form.percent)[0]
    if form.basis != "gross":
        slip = _solve(slip, form.basis, form.amount)
    if form.loan_offset < 0:
        raise tr.TulorekisteriError("Osakaslainan kuittaus ei voi olla negatiivinen.")
    if form.loan_offset > loan:
        raise tr.TulorekisteriError(f"Osakaslainaa on kirjanpidossa vain {tr._eur(loan).strip()}.")
    if form.loan_offset > slip.net_pay:
        raise tr.TulorekisteriError(f"Kuittaus ylittää nettopalkan {tr._eur(slip.net_pay).strip()}.")
    return slip


def _with_gross(slip: tr.Payslip, gross: Decimal) -> tr.Payslip:
    items = [replace(i, amount=gross) if i.code == tr.AIKAPALKKA else i for i in slip.items]
    return replace(slip, items=items)


def company_cost(slip: tr.Payslip) -> Decimal:
    """Rahana maksettava kulu: bruttopalkka ja työnantajan sairausvakuutusmaksu."""
    return slip.cash + slip.sotu


def _solve(slip: tr.Payslip, basis: str, target: Decimal) -> tr.Payslip:
    """Suurin bruttopalkka, jolla netto tai kokonaiskulu ei ylitä tavoitetta.

    Haku sentteinä eikä kaavalla: verokortin tuloraja, luontoisetu ja pyöristys
    tulevat näin mukaan samalla laskennalla kuin itse ilmoituksessa.
    """
    measure = {"net": lambda s: s.net_pay, "cost": company_cost}[basis]
    low, high = 0, int(target * 100) * 3 + 100_000
    while low < high:
        middle = (low + high + 1) // 2
        if measure(_with_gross(slip, Decimal(middle) / 100)) <= target:
            low = middle
        else:
            high = middle - 1
    if low == 0:
        raise tr.TulorekisteriError("Summa ei riitä palkkaan.")
    solved = _with_gross(slip, tr._money(Decimal(low) / 100))
    solved.validate()
    return solved


def profit_effect(slip: tr.Payslip, position: dict, year) -> str:
    """Tilikauden tulos ja yhteisöveroarvio ennen palkkaa ja sen jälkeen."""
    cost, rate = company_cost(slip), corporate_tax_rate(year)

    def tax(taxable):
        return max(taxable, ZERO) * rate

    before, after = position["profit"], position["profit"] - cost
    tax_before, tax_after = tax(position["taxable"]), tax(position["taxable"] - cost)
    lines = [
        f"Vaikutus tilikauden {year} tulokseen (kirjanpidon mukaan nyt)",
        f"{'':<30}{'ennen':>15}{'jälkeen':>15}",
        f"{'Tulos ennen veroja':<30}{tr._eur(before):>15}{tr._eur(after):>15}",
        f"{f'Yhteisöveroarvio {rate * 100:.0f} %':<30}{tr._eur(tax_before):>15}{tr._eur(tax_after):>15}",
        f"{'Tulos veron jälkeen':<30}{tr._eur(before - tax_before):>15}{tr._eur(after - tax_after):>15}",
    ]
    if after < 0:
        lines.append("HUOM: palkka painaa tuloksen tappiolle.")
    return "\n".join(lines)


def warnings_for(slip: tr.Payslip) -> list[str]:
    """Mahdollinen tuplailmoitus ja jo annettu erillisilmoitus."""
    out = []
    month = f"{slip.payment_date:%Y-%m}"
    for e in tr.load_log(slip.payment_date.year):
        if e.get("type") == "erillisilmoitus" and e.get("month") == month and e.get("sent"):
            out.append("Kuukauden erillisilmoitus on jo annettu: se pitää korjata tulorekisterissä.")
        if e.get("type") != "palkka" or not (e.get("sent") or e.get("error")):
            continue
        overlaps = e["start"] <= slip.end.isoformat() and slip.start.isoformat() <= e["end"]
        if e["payment_date"] != slip.payment_date.isoformat() and not overlaps:
            continue
        what = f"palkka {e['cash']} €, maksupäivä {e['payment_date']}, jakso {e['start']} – {e['end']}"
        if e.get("sent"):
            out.append(f"Samalta ajalta on jo ilmoitettu {what}.")
        else:
            out.append(f"Aiempi lähetys jäi epäselväksi: {what}. Tarkista tulorekisteristä ensin.")
    return out


def summary(form: WageForm, slip: tr.Payslip, warnings=()) -> str:
    lines = [f"VAROITUS: {w}" for w in warnings]
    if lines:
        lines.append("")
    lines.append(f"Maksupäivä {slip.payment_date:%d.%m.%Y}, jakso {slip.start:%d.%m.}–{slip.end:%d.%m.%Y}")
    rows = slip.lines()
    rows = [("Nettopalkka", v) if n == "Maksetaan tilille" else (n, v) for n, v in rows]
    if form.loan_offset:
        rows.append(("Osakaslainan kuittaus nettopalkasta", -form.loan_offset))
    rows.append(("Tilille maksettava", slip.net_pay - form.loan_offset))
    rows.append(("Kulu yhtiölle", company_cost(slip)))
    lines += [f"{name}\n{tr._eur(value):>60}" if len(name) > 44 else f"{name:<45}{tr._eur(value):>15}" for name, value in rows]
    lines.append("")
    lines.append("Palkkatietoilmoitus lähtee tulorekisteriin (tuotanto) ja tosite kirjataan.")
    if form.wise_draft and slip.net_pay > form.loan_offset:
        lines.append("Maksusta tehdään luonnos Wiseen. Hyväksy se maksupäivänä.")
    return "\n".join(lines)


def voucher_rows(form: WageForm, slip: tr.Payslip, tosite: str, report_id: str, name: str) -> list[dict]:
    base = (f"Palkka {slip.start:%d.%m.}–{slip.end:%d.%m.%Y}, maksupäivä {slip.payment_date:%d.%m.%Y} "
            f"({name}, tulorekisteri {report_id})")
    withheld = f"Ennakonpidätys {tr._pct(slip.withholding_percent)} %: {base}"
    sotu = f"Työnantajan sairausvakuutusmaksu {tr._pct(tr.SOTU_PERCENT[slip.payment_date.year])} %: {base}"
    offset = f"Osakaslainan kuittaus nettopalkasta {slip.payment_date:%d.%m.%Y}"
    entries = [
        (WAGES, base, slip.cash, ZERO),
        (WITHHOLDING_LIABILITY, withheld, ZERO, slip.withholding),
        (OWNER_PAYABLE, f"Nettopalkka: {base}", ZERO, slip.net_pay),
        (SOTU_EXPENSE, sotu, slip.sotu, ZERO),
        (SOTU_LIABILITY, sotu, ZERO, slip.sotu),
        (PHONE_BENEFIT, f"Puhelinetu: {base}", slip.benefits, ZERO),
        (BENEFIT_CONTRA, f"Puhelinetu: {base}", ZERO, slip.benefits),
        (OWNER_PAYABLE, offset, form.loan_offset, ZERO),
        (OWNER_LOAN, offset, ZERO, form.loan_offset),
    ]
    return [
        {"Pvm": f"{slip.payment_date:%d.%m.%Y}", "Tosite": tosite, "Tili": account, "Selite": text,
         "Debet €": debit, "Kredit €": credit}
        for account, text, debit, credit in entries if debit or credit
    ]


def book(journal, year, form, slip, report_id, name, taken=()) -> str:
    import invoice_booking as ib

    tosite = ib.next_voucher_number(journal, year, "OL", taken=taken)
    ib.append_voucher(journal, ib.BookingProposal(tosite, voucher_rows(form, slip, tosite, report_id, name), []))
    return tosite


def transaction_id(report_id: str) -> str:
    """Wisen idempotenssiavain: yhdestä ilmoituksesta syntyy enintään yksi maksu."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"urn:kirjanpito:palkka:{report_id}"))
