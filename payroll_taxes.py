"""Palkkojen verot: ennakonpidätys ja työnantajan sairausvakuutusmaksu (sotu).

Lähde on tulorekisterin lähetysloki (tulorekisteri.load_log), johon kirjataan
jokainen lähetetty palkkatietoilmoitus ja erillisilmoitus.

Määräpäivät palkanmaksukuukautta seuraavassa kuussa:
- erillisilmoitus (sotu) tulorekisteriin viimeistään 5. päivä,
- ennakonpidätys ja sotu OmaVeroon oma-aloitteisina veroina viimeistään 12. päivä.
Viikonlopun määräpäivä siirtyy maanantaille. Arkipyhiä ei huomioida, joten
varoitus tulee pikemmin liian aikaisin kuin liian myöhään.

Kirjanpito: palkka kirjataan maksupäivälle (K 2921, K 2923). Eräpäivänä
OmaVero veloittaa nämä verot verotililtä, ja clearing_vouchers tekee saman
siirron: D 2921, D 2923 / K 2920. OmaVeroon maksu kirjataan D 2920 / K pankki,
joten verotilin 2920 kredit-saldo tarkoittaa veloitettua mutta maksamatonta
veroa.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

WITHHOLDING_ACCOUNT = "2921 Ennakonpidätysvelka"
SOTU_ACCOUNT = "2923 Sairausvakuutusmaksuvelka"
TAX_ACCOUNT = "2920 Verovelka (oma-aloitteiset verot)"
VOUCHER_PREFIX = "TR"
REPORT_DAY, PAY_DAY = 5, 12
# Näin monta päivää ennen määräpäivää rivi muuttuu keltaisesta punaiseksi.
URGENT_DAYS = 3


def _workday(day: dt.date) -> dt.date:
    while day.weekday() >= 5:
        day += dt.timedelta(days=1)
    return day


def _next_month(year: int, month: int, day: int) -> dt.date:
    if month == 12:
        return _workday(dt.date(year + 1, 1, day))
    return _workday(dt.date(year, month + 1, day))


@dataclass
class PayrollMonth:
    year: int
    month: int
    withholding: Decimal = Decimal(0)
    sotu: Decimal = Decimal(0)
    first_payment: dt.date | None = None
    report_sent: bool = False
    paid_on: dt.date | None = None

    @property
    def label(self) -> str:
        return f"{self.month:02d}/{self.year}"

    @property
    def total(self) -> Decimal:
        return self.withholding + self.sotu

    @property
    def report_due(self) -> dt.date:
        return _next_month(self.year, self.month, REPORT_DAY)

    @property
    def pay_due(self) -> dt.date:
        return _next_month(self.year, self.month, PAY_DAY)


def months(log_entries) -> list[PayrollMonth]:
    """Lähetetyt palkat kuukausittain ja tieto kuukauden erillisilmoituksesta."""
    out: dict[tuple[int, int], PayrollMonth] = {}
    reported: set[str] = set()
    for e in log_entries or []:
        if not e.get("sent"):
            continue
        if e.get("type") == "erillisilmoitus":
            reported.add(str(e.get("month")))
            continue
        if e.get("type") != "palkka":
            continue
        paid = dt.date.fromisoformat(e["payment_date"])
        m = out.setdefault((paid.year, paid.month), PayrollMonth(paid.year, paid.month))
        m.withholding += Decimal(str(e.get("withholding") or 0))
        m.sotu += Decimal(str(e.get("sotu") or 0))
        m.first_payment = min(filter(None, (m.first_payment, paid)))
    for (year, month), m in out.items():
        m.report_sent = f"{year}-{month:02d}" in reported
    return [out[k] for k in sorted(out)]


def _free_omavero_credit(items: list[PayrollMonth], vero_status: dict | None) -> tuple[Decimal, dt.date | None, set[tuple[int, int]]]:
    """OmaVeron vapaa hyvitys muiden kuin avointen palkkakuukausien erien jälkeen."""
    if not isinstance(vero_status, dict):
        return Decimal(0), None, set()
    unused = Decimal(str(vero_status.get("unused_payments") or 0))
    upcoming = [u for u in (vero_status.get("upcoming") or []) if isinstance(u, dict)]
    open_yms = {f"{m.year:04d}-{m.month:02d}" for m in items if m.paid_on is None and m.total > 0}
    other_debt = Decimal(0)
    open_payroll_in_api: set[tuple[int, int]] = set()
    for u in upcoming:
        amt = Decimal(str(u.get("amount") or 0))
        if amt <= 0:
            continue
        period = str(u.get("period") or "")[:7]
        if u.get("tax_type") in ("WTH", "SOC") and period in open_yms:
            y, mo = period.split("-")
            open_payroll_in_api.add((int(y), int(mo)))
            continue
        other_debt += amt
    total_debt = Decimal(str(vero_status.get("total_debt") or 0))
    itemized = sum((Decimal(str(u.get("amount") or 0)) for u in upcoming), Decimal(0))
    if total_debt > itemized:
        other_debt += total_debt - itemized
    fetched_day = None
    try:
        fetched_day = dt.date.fromisoformat(str(vero_status.get("fetched") or "")[:10])
    except ValueError:
        pass
    return max(unused - other_debt, Decimal(0)), fetched_day, open_payroll_in_api


def mark_paid(items: list[PayrollMonth], entries, vero_status: dict | None = None) -> None:
    """Merkitsee kuukauden maksetuksi, kun verotilille (2920) on maksettu sen osuus.

    entries: pääkirjan viennit (account_number, date, voucher_id, debit). Vain
    pankkitositteet (T...) kelpaavat, eikä yhtä maksua käytetä kahdesti.
    Jos vero_status annetaan, huomioidaan myös OmaVerossa ollut vapaa hyvitys
    sekä eräpäivän jälkeinen kuitattu tila.
    """
    payments = sorted(
        (e.date, Decimal(e.debit), e.voucher_id)
        for e in entries or []
        if int(getattr(e, "account_number", 0) or 0) == 2920
        and Decimal(getattr(e, "debit", 0) or 0) > 0
        and str(getattr(e, "voucher_id", "")).startswith("T")
        and not str(getattr(e, "voucher_id", "")).startswith(VOUCHER_PREFIX)
    )
    used: set[str] = set()
    for m in items:
        if m.total <= 0 or m.first_payment is None:
            continue
        latest = m.pay_due + dt.timedelta(days=31)
        for day, amount, voucher in payments:
            if voucher in used or not m.first_payment <= day <= latest:
                continue
            if abs(amount - m.total) < Decimal("0.01"):
                m.paid_on = day
                used.add(voucher)
                break

    free_credit, fetched_day, open_in_api = _free_omavero_credit(items, vero_status)
    for m in items:
        if m.paid_on is not None or m.total <= 0 or m.first_payment is None:
            continue
        latest = m.pay_due + dt.timedelta(days=31)
        if free_credit > 0:
            for day, amount, voucher in payments:
                if voucher in used or not m.first_payment <= day <= latest:
                    continue
                if abs(amount + free_credit - m.total) < Decimal("0.01"):
                    m.paid_on = day
                    used.add(voucher)
                    free_credit = Decimal(0)
                    break
            if m.paid_on is not None:
                continue
            if free_credit >= m.total - Decimal("0.01"):
                m.paid_on = fetched_day or m.first_payment
                free_credit -= m.total
                continue
        if (
            fetched_day is not None
            and fetched_day >= m.pay_due
            and (m.year, m.month) not in open_in_api
            and Decimal(str((vero_status or {}).get("total_debt") or 0)) < Decimal("0.01")
        ):
            m.paid_on = m.pay_due


def pending(items: list[PayrollMonth]) -> list[PayrollMonth]:
    """Kuukaudet, joista puuttuu erillisilmoitus tai maksu."""
    return [m for m in items if not m.report_sent or (m.paid_on is None and m.total > 0)]


def next_report(items: list[PayrollMonth]) -> PayrollMonth | None:
    """Vanhin kuukausi, jonka erillisilmoitus on lähettämättä."""
    return next((m for m in items if not m.report_sent), None)


def _fi(day: dt.date) -> str:
    return f"{day.day}.{day.month}.{day.year}"


def _eur(value: Decimal) -> str:
    return f"{value:,.2f} €".replace(",", " ").replace(".", ",")


def status_lines(items: list[PayrollMonth], today: dt.date) -> list[tuple[str, str]]:
    """(väri, teksti) per avoin tehtävä: "red" myöhässä tai pian, "yellow" tulossa.

    Kuukauden ollessa kesken erillisilmoitus näytetään himmeänä ("dim"):
    se lähetetään vasta, kun kuun palkat on maksettu.
    """
    out = []
    for m in pending(items):
        if not m.report_sent:
            month_open = (today.year, today.month) == (m.year, m.month)
            if today > m.report_due:
                colour, when = "red", f"myöhässä, määräpäivä oli {_fi(m.report_due)}"
            elif month_open:
                colour, when = "dim", f"kuun lopussa, viimeistään {_fi(m.report_due)}"
            else:
                urgent = (m.report_due - today).days <= URGENT_DAYS
                colour, when = ("red" if urgent else "yellow"), f"viimeistään {_fi(m.report_due)}"
            out.append((colour, f"{m.label} erillisilmoitus (sotu {_eur(m.sotu)}) {when}  [t]"))
        if m.paid_on is None and m.total > 0:
            if today > m.pay_due:
                colour, when = "red", f"myöhässä, eräpäivä oli {_fi(m.pay_due)}"
            else:
                urgent = (m.pay_due - today).days <= URGENT_DAYS
                colour, when = ("red" if urgent else "yellow"), f"viimeistään {_fi(m.pay_due)}"
            text = (
                f"{m.label} maksa OmaVeroon tasan {_eur(m.total)} "
                f"(ennakonpidätys {_eur(m.withholding)} + sotu {_eur(m.sotu)}) {when}  [v]"
            )
            out.append((colour, text))
    return out


def clearing_vouchers(items: list[PayrollMonth], year: int, today: dt.date) -> list[dict]:
    """Eräpäivän veloitus verotililtä: D 2921, D 2923 / K 2920.

    Vain kuukaudet, joiden eräpäivä osuu vuodelle `year` ja on jo ohi tai
    tänään; tulevia tositteita ei tehdä. Rivit ovat rebuild_accountingin
    final_journal-muodossa.
    """
    rows: list[dict] = []
    n = 0
    for m in items:
        due = m.pay_due
        if due.year != year or due > today or m.total <= 0:
            continue
        n += 1
        voucher = f"{VOUCHER_PREFIX}{n}/{year % 100:02d}"
        text = f"Palkkojen verot {m.label} veloitettu verotililtä {_fi(due)} (tulorekisteri)"
        pvm = due.strftime("%d.%m.%Y")
        if m.withholding:
            rows.append({"Pvm": pvm, "Tosite": voucher, "Tili": WITHHOLDING_ACCOUNT,
                         "Selite": f"Ennakonpidätys: {text}", "Debet": m.withholding, "Kredit": Decimal(0)})
        if m.sotu:
            rows.append({"Pvm": pvm, "Tosite": voucher, "Tili": SOTU_ACCOUNT,
                         "Selite": f"Sairausvakuutusmaksu: {text}", "Debet": m.sotu, "Kredit": Decimal(0)})
        rows.append({"Pvm": pvm, "Tosite": voucher, "Tili": TAX_ACCOUNT,
                     "Selite": text, "Debet": Decimal(0), "Kredit": m.total})
    return rows


def load(year: int) -> list[PayrollMonth]:
    """Vuoden ja edellisen vuoden lokit: joulukuun palkan verot erääntyvät tammikuussa."""
    import tulorekisteri

    return months(tulorekisteri.load_log(year - 1) + tulorekisteri.load_log(year))
