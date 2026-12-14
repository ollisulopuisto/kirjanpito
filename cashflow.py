"""Kassaennuste: yhteissaldo + myyntilaskujen suoritukset - ostolaskujen maksut.

Ennuste on varovainen, koska sen tehtävä on varoittaa ajoissa:

- Myyntilaskun raha lasketaan tulevaksi eräpäivänä tai, jos se ei ole
  pankkipäivä, seuraavana pankkipäivänä. Myöhässä olevia saatavia ei
  lasketa mukaan lainkaan: niihin ei voi luottaa.
- Ostolasku lähtee ajastettuna päivänä tai eräpäivänä, ja jos se ei ole
  pankkipäivä, edellisenä pankkipäivänä. Myöhässä oleva lähtee tänään.
- Saldo on kaikkien euromääräisten pankkitilien yhteissaldo, säästötilit
  (ALV-tili) mukaan lukien: sivuun pantu raha on käytettävissä, jos on pakko.

Pankkipäivä: arkipäivä, joka ei ole suomalainen pankkivapaapäivä
(uudenvuodenpäivä, loppiainen, pitkäperjantai, 2. pääsiäispäivä, vappu,
helatorstai, juhannusaatto, itsenäisyyspäivä, jouluaatto, joulupäivä,
tapaninpäivä).
"""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal


def _easter(year: int) -> date:
    """Pääsiäispäivä (gregoriaaninen, anonyymi algoritmi)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    ell = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * ell) // 451
    month, day = divmod(h + ell - 7 * m + 114, 31)
    return date(year, month, day + 1)


def bank_holidays(year: int) -> set[date]:
    easter = _easter(year)
    # Juhannusaatto: perjantai 19.-25.6.
    midsummer_eve = next(date(year, 6, d) for d in range(19, 26) if date(year, 6, d).weekday() == 4)
    return {
        date(year, 1, 1),
        date(year, 1, 6),
        easter - timedelta(days=2),
        easter + timedelta(days=1),
        date(year, 5, 1),
        easter + timedelta(days=39),
        midsummer_eve,
        date(year, 12, 6),
        date(year, 12, 24),
        date(year, 12, 25),
        date(year, 12, 26),
    }


def is_banking_day(d: date) -> bool:
    return d.weekday() < 5 and d not in bank_holidays(d.year)


def next_banking_day(d: date) -> date:
    while not is_banking_day(d):
        d += timedelta(days=1)
    return d


def previous_banking_day(d: date) -> date:
    while not is_banking_day(d):
        d -= timedelta(days=1)
    return d


@dataclass
class Event:
    day: date
    label: str
    amount: Decimal
    balance: Decimal = Decimal(0)


@dataclass
class Forecast:
    start_balance: Decimal
    start_day: date
    events: list
    lowest: Decimal
    lowest_day: date
    skipped_receivables: list  # myöhässä olevat myyntilaskut, ei mukana

    def first_below(self, threshold: Decimal):
        """Ensimmäinen tapahtuma, jonka jälkeen saldo alittaa rajan, tai None."""
        return next((e for e in self.events if e.balance < threshold), None)


def build_forecast(
    start_balance: Decimal,
    sales: list[dict],
    purchases: list[dict],
    today: date,
    horizon_days: int = 90,
    extra_events: list | None = None,
) -> Forecast:
    """Päiväkohtainen ennuste horisontin loppuun.

    sales/purchases ovat dashboardin maksamattomien laskujen rivejä
    (amount, due_date, status, scheduled, buyer/supplier).
    """
    end = today + timedelta(days=horizon_days)
    events: list[Event] = []
    skipped = []

    for s in sales:
        if s.get("amount_missing") or (s.get("currency") or "EUR") != "EUR":
            continue
        due = s.get("due_date")
        if not due or s.get("status") == "MYÖHÄSSÄ" or due < today:
            skipped.append(s)
            continue
        day = next_banking_day(due)
        if day <= end:
            events.append(Event(day, f"Myyntilasku {s.get('buyer', '')}".strip(), Decimal(s["amount"])))

    for p in purchases:
        if p.get("amount_missing") or (p.get("currency") or "EUR") != "EUR":
            continue
        when = p.get("scheduled") or p.get("due_date") or today
        day = max(previous_banking_day(when), today) if when >= today else today
        if day <= end:
            events.append(Event(day, f"Ostolasku {p.get('supplier', '')}".strip(), -Decimal(p["amount"])))

    for e in extra_events or []:
        if e.day <= end:
            events.append(Event(max(e.day, today), e.label, e.amount))

    # Samana päivänä lähtevät maksut ennen saapuvia: varovainen järjestys.
    events.sort(key=lambda e: (e.day, e.amount > 0))
    balance = Decimal(start_balance)
    lowest, lowest_day = balance, today
    for e in events:
        balance += e.amount
        e.balance = balance
        if balance < lowest:
            lowest, lowest_day = balance, e.day
    return Forecast(Decimal(start_balance), today, events, lowest, lowest_day, skipped)


# --- Arvonlisävero ------------------------------------------------------------
#
# Verokauden pituus riippuu liikevaihdosta: kalenterivuosi enintään
# 30 000 €, neljännesvuosi enintään 100 000 €, muuten kuukausi. Kausi on
# rekisteröity valinta (rebuild_config.json: "alv_kausi"), ei laskettu: jos
# liikevaihto ylittää valitun kauden rajan, verokauden muutoksesta on
# ilmoitettava Verohallinnolle viipymättä. Siksi raja tarkistetaan
# rekisteröityä kautta vasten eikä kautta päätellä uudelleen joka kerta.

VAT_PERIODS = ("kuukausi", "neljannes", "vuosi")
VAT_PERIOD_LIMITS = {"vuosi": Decimal(30000), "neljannes": Decimal(100000)}
VAT_WARNING_SHARE = Decimal("0.8")


def vat_period_for_turnover(turnover: Decimal) -> str:
    """Pisin verokausi, jonka liikevaihto sallii."""
    if turnover <= VAT_PERIOD_LIMITS["vuosi"]:
        return "vuosi"
    if turnover <= VAT_PERIOD_LIMITS["neljannes"]:
        return "neljannes"
    return "kuukausi"


def _month_end(year: int, month: int) -> date:
    return (date(year + month // 12, month % 12 + 1, 1)) - timedelta(days=1)


def vat_period_bounds(period: str, day: date) -> tuple[date, date]:
    if period == "kuukausi":
        return date(day.year, day.month, 1), _month_end(day.year, day.month)
    if period == "neljannes":
        first = 3 * ((day.month - 1) // 3) + 1
        return date(day.year, first, 1), _month_end(day.year, first + 2)
    return date(day.year, 1, 1), date(day.year, 12, 31)


def vat_due_date(period: str, period_end: date) -> date:
    """Ilmoitus- ja maksupäivä; ei-pankkipäivältä seuraavalle pankkipäivälle."""
    if period == "vuosi":
        due = date(period_end.year + 1, 2, 28)
    else:
        month = period_end.month + 2
        due = date(period_end.year + (month - 1) // 12, (month - 1) % 12 + 1, 12)
    return next_banking_day(due)


@dataclass
class VatStatus:
    period: str
    configured: bool
    turnover: Decimal
    limit: Decimal | None
    over_limit: bool
    near_limit: bool
    events: list  # Event: tulevat ALV-maksut
    overdue: Decimal  # aiempien kausien maksamaton osuus


def vat_status(
    entries: list,
    payable: Decimal,
    today: date,
    horizon_end: date,
    configured_period: str | None = None,
) -> VatStatus:
    """ALV-kausi, liikevaihtoraja ja tulevat ALV-erät pääkirjasta.

    Kauden vero = 2939 (myynnin ALV) + 1763 (ostojen ALV) -tilien liike
    kauden aikana, avaavaa saldoa (AS-tosite) lukuun ottamatta.
    Kokonaisvelasta (payable, ks. dashboard.tax_position) se osa, jota
    erääntymättömät kaudet eivät selitä, on aiempien kausien maksamatonta.
    """
    turnover = Decimal(0)
    vat_by_period: dict[tuple[date, date], Decimal] = {}
    period = configured_period if configured_period in VAT_PERIODS else None
    for e in entries or []:
        num = int(getattr(e, "account_number", 0) or 0)
        net = Decimal(getattr(e, "credit", 0) or 0) - Decimal(getattr(e, "debit", 0) or 0)
        if 3000 <= num < 4000:
            turnover += net
    if period is None:
        period = vat_period_for_turnover(turnover)
    for e in entries or []:
        num = int(getattr(e, "account_number", 0) or 0)
        if num not in (2939, 1763) or str(getattr(e, "voucher_id", "")).upper().startswith("AS"):
            continue
        bounds = vat_period_bounds(period, e.date)
        net = Decimal(getattr(e, "credit", 0) or 0) - Decimal(getattr(e, "debit", 0) or 0)
        vat_by_period[bounds] = vat_by_period.get(bounds, Decimal(0)) + net

    events, not_yet_due = [], Decimal(0)
    for (start, end), amount in sorted(vat_by_period.items()):
        due = vat_due_date(period, end)
        if due < today:
            continue
        not_yet_due += amount
        if amount > 0 and due <= horizon_end:
            label = f"ALV {start:%m/%Y}" if period == "kuukausi" else (
                f"ALV {(start.month - 1) // 3 + 1}/{start.year}" if period == "neljannes" else f"ALV {start.year}"
            )
            events.append(Event(due, label, -amount))
    overdue = payable - not_yet_due if payable > not_yet_due else Decimal(0)
    # Kauden ALV ennustetaan täysimääräisenä eikä sitä leikata
    # kokonaisvelalla: ero johtuu yleensä pääkirjasta puuttuvista
    # verotilin veloituksista (viivästyskorko, jäännösvero), ei ylijäämästä
    # (2026: 260,64 € - OmaVeron saldo oli 0,00 €).

    limit = VAT_PERIOD_LIMITS.get(period)
    return VatStatus(
        period=period,
        configured=configured_period in VAT_PERIODS,
        turnover=turnover,
        limit=limit,
        over_limit=bool(limit and turnover > limit),
        near_limit=bool(limit and turnover > limit * VAT_WARNING_SHARE),
        events=events,
        overdue=overdue,
    )
