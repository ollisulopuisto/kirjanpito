"""Enable Bankingin tapahtumat tiliotteen muotoon - ja vertailu oikeaan.

Tämä on rajauksen vaihe 0: selvittää, vastaako PSD2-rajapinnasta saatu
aineisto käsin ladattua tiliotetta. Vastaus on mitattavissa eikä arvattavissa,
koska vertailukohta on olemassa - tilikausilta 2025 ja 2026 on ladatut
tiliotteet samoilta jaksoilta.

Muunnos tähtää siihen rakenteeseen, jota rebuild_accounting jo lukee
Wisen CSV-tiliotteesta:

    Date, Amount, Currency, Description, Payment Reference,
    TransferWise ID, Total fees

SUUNTA

Tärkein ero Wisen aktiviteettisyötteeseen on credit_debit_indicator.
Ilman sitä summa on pelkkä luku: aktiviteeteissa "1 EUR" voi olla sisään
tai ulos, eikä sitä voi päätellä. PSD2-aineistossa suunta on kentässä,
joten Amount saadaan etumerkkeineen.

PALKKIOT

Tunnettu riski. Wisen CSV:ssä on sarake Total fees, jossa palkkio on osana
tapahtumaa. PSD2-aineistossa palkkio voi olla oma tapahtumansa. Jos näin
on, settlement_lines() saa erilaisen syötteen kuin ennen - ja juuri se
koodi kirjaa palkkiot. Siksi vertailu raportoi palkkiot erikseen eikä
sulauta niitä muuhun.
"""

import csv
import datetime
from decimal import Decimal, InvalidOperation

from csv_safety import is_marked, unescape_if_marked

# Wisen CSV-tiliotteen sarakkeet, jotka rebuild_accounting lukee.
CSV_DATE = "%d-%m-%Y"


def _amount(transaction):
    """Tapahtuman summa etumerkkeineen, tai None.

    credit_debit_indicator kertoo suunnan: CRDT on sisään, DBIT ulos.
    Ilman sitä summa olisi pelkkä itseisarvo - sama vika, joka teki Wisen
    aktiviteettisyötteestä kelvottoman kirjanpitoon.
    """
    raw = (transaction or {}).get("transaction_amount") or {}
    try:
        value = Decimal(str(raw.get("amount")))
    except (InvalidOperation, TypeError):
        return None

    indicator = (transaction.get("credit_debit_indicator") or "").upper()
    if indicator == "DBIT":
        return -abs(value)
    if indicator == "CRDT":
        return abs(value)
    return None  # tuntematon suunta on virhe, ei arvattava


def _date(transaction):
    """Kirjauspäivä, tai arvopäivä jos kirjauspäivää ei ole."""
    for field in ("booking_date", "value_date", "transaction_date"):
        raw = (transaction or {}).get(field)
        if raw:
            try:
                return datetime.date.fromisoformat(str(raw)[:10])
            except ValueError:
                continue
    return None


def _party_name(party):
    if isinstance(party, dict):
        return (party.get("name") or "").strip()
    return ""


def _description(transaction):
    """Selite: vastapuoli ja viesti, samaan tapaan kuin CSV:n Description."""
    parts = []
    for key in ("creditor", "debtor"):
        name = _party_name((transaction or {}).get(key))
        if name:
            parts.append(name)
            break

    remittance = (transaction or {}).get("remittance_information")
    if isinstance(remittance, list):
        parts.extend(str(x).strip() for x in remittance if str(x).strip())
    elif remittance:
        parts.append(str(remittance).strip())

    return " ".join(p for p in parts if p).strip()


def _reference(transaction):
    """Maksun viite, jos se on erotettavissa.

    remittance_information on usein lista, jonka alkioista viite on se, joka
    näyttää viitenumerolta. Jos ei erotu, palautetaan tyhjä eikä arvata.
    """
    remittance = (transaction or {}).get("remittance_information")
    values = remittance if isinstance(remittance, list) else [remittance]
    for value in values:
        text = str(value or "").strip()
        if text and text.replace(" ", "").isdigit():
            return text.replace(" ", "")
    return ""


def to_statement_row(transaction):
    """Yksi tapahtuma tiliotteen rivin muotoon.

    Palauttaa saman muotoisen sanakirjan kuin Wisen CSV, jotta vertailu ja
    myöhempi käyttö eivät vaadi erillistä polkua.
    """
    amount = _amount(transaction)
    day = _date(transaction)
    raw_amount = (transaction or {}).get("transaction_amount") or {}
    return {
        "Date": day.strftime(CSV_DATE) if day else "",
        "date": day,
        "Amount": f"{amount:.2f}" if amount is not None else "",
        "amount": amount,
        "Currency": (raw_amount.get("currency") or "").upper(),
        "Description": _description(transaction),
        "Payment Reference": _reference(transaction),
        "TransferWise ID": (
            (transaction or {}).get("entry_reference")
            or (transaction or {}).get("transaction_id")
            or ""
        ),
        # Palkkiolle ei ole vastinetta PSD2-aineistossa. Tyhjä on rehellisempi
        # kuin nolla: nolla väittäisi, ettei palkkiota ollut.
        "Total fees": "",
        "raw": transaction,
    }


def read_csv_statement(path):
    """Wisen CSV-tiliote riveinä, päivä ja summa jäsennettyinä."""
    rows = []
    with open(path, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        marked = is_marked(reader.fieldnames)
        for row in reader:
            clean_row = {k: unescape_if_marked(v, marked) for k, v in row.items()}
            raw_date = (clean_row.get("Date") or "").strip()
            try:
                day = datetime.datetime.strptime(raw_date, CSV_DATE).date()
            except ValueError:
                day = None
            try:
                amount = Decimal((clean_row.get("Amount") or "0").strip() or "0")
            except InvalidOperation:
                amount = None
            rows.append({**clean_row, "date": day, "amount": amount})
    return rows


def _key(row):
    """Vertailuavain: päivä ja summa.

    Tunnisteita ei käytetä, koska PSD2:n entry_reference ja Wisen
    TransferWise ID eivät ole sama numero. Päivä ja summa yhdessä riittävät
    tunnistamaan saman tapahtuman riittävän luotettavasti sen selvittämiseen,
    kattaako aineisto tiliotteen.
    """
    return (row.get("date"), row.get("amount"))


def compare(api_rows, csv_rows):
    """Vertaa muunnettuja tapahtumia oikeaan tiliotteeseen.

    Palauttaa erot molempiin suuntiin. Puuttuvat (CSV:ssä mutta ei
    rajapinnassa) ovat vakavia: ne olisivat kirjaamatta jääviä tapahtumia.
    Ylimääräiset (rajapinnassa mutta ei CSV:ssä) ovat yleensä jakson
    rajaus- tai tilaeroja, mutta ne on silti nähtävä.
    """
    from collections import Counter

    api_keys = Counter(_key(r) for r in api_rows if r.get("date") and r.get("amount") is not None)
    csv_keys = Counter(_key(r) for r in csv_rows if r.get("date") and r.get("amount") is not None)

    missing = csv_keys - api_keys
    extra = api_keys - csv_keys
    matched = sum((csv_keys & api_keys).values())

    return {
        "csv_total": sum(csv_keys.values()),
        "api_total": sum(api_keys.values()),
        "matched": matched,
        "missing": sorted(missing.elements()),
        "extra": sorted(extra.elements()),
        "unusable": [r for r in api_rows if r.get("amount") is None or r.get("date") is None],
    }


def describe(result):
    """Vertailun tulos ihmisen luettavaksi."""
    lines = [
        f"tiliotteella      {result['csv_total']} tapahtumaa",
        f"rajapinnasta      {result['api_total']} tapahtumaa",
        f"täsmää            {result['matched']}",
        f"puuttuu           {len(result['missing'])}  (tiliotteella, ei rajapinnassa)",
        f"ylimääräisiä      {len(result['extra'])}",
        f"lukukelvottomia   {len(result['unusable'])}  (summa tai päivä puuttuu)",
    ]
    for day, amount in result["missing"][:10]:
        lines.append(f"    puuttuu: {day}  {amount}")
    for day, amount in result["extra"][:10]:
        lines.append(f"    ylim.  : {day}  {amount}")
    return "\n".join(lines)
