import csv
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from io import StringIO
from typing import TextIO

import pandas as pd

from csv_safety import is_marked, unescape_cell, unescape_if_marked
from models import Paakirjavienti, Pankkitapahtuma, Tasevienti

_TASE_DIGIT = re.compile(r"\d")
_TASE_INVALID = re.compile(r"[^\d\s,\.\-]")
_TASE_DATE = re.compile(r"^\d{1,2}\.\d{1,2}\.\d{4}$")
_TASE_ACCOUNT = re.compile(r"^(\d{4})\s+(.*)$")
_LEDGER_NA_COLUMNS = {"Pvm", "Debet €", "Kredit €", "Saldo €"}


def parse_ledger(stream: TextIO) -> list[Paakirjavienti]:
    # pandas can read from a stream.
    # header is row 0. Delimiter is ';'.
    # Tilinumerosarakkeessa vain tyhjä solu on puuttuva arvo: pandasin oletus
    # lukisi myös "N/A", "NA" ja "null" puuttuvaksi, jolloin ei-tyhjä virheellinen
    # tilinumero ohitettaisiin hiljaa. Muissa sarakkeissa (esim. summat) pandasin
    # oletukset säilyvät vain summa- ja päivämääräsarakkeissa, joten "N/A"-summa
    # luetaan edelleen nollaksi. Tekstisarakkeissa (nimi, tosite, asiakas, selite)
    # "NA", "NULL" ja "None" ovat aitoja arvoja, eivätkä saa kadota.
    from pandas._libs.parsers import STR_NA_VALUES

    text = stream.read()
    columns = list(pd.read_csv(StringIO(text), sep=";", nrows=0).columns)
    default_na = sorted(STR_NA_VALUES | {""})
    df = pd.read_csv(
        StringIO(text),
        sep=";",
        decimal=",",
        thousands="\xa0",
        keep_default_na=False,
        na_values={
            c: (default_na if c in _LEDGER_NA_COLUMNS else [""]) for c in columns
        },
    )

    # map column names to model field names
    # "Tilin numero";"Tilin nimi";Pvm;Tosite;Asiakas/Toimittaja;Selite;"Debet €";"Kredit €";"Saldo €"

    col_map = {name: i for i, name in enumerate(df.columns)}
    pvm_idx = col_map["Pvm"]
    acc_num_idx = col_map["Tilin numero"]
    acc_name_idx = col_map["Tilin nimi"]
    voucher_idx = col_map["Tosite"]
    partner_idx = col_map.get("Asiakas/Toimittaja")
    desc_idx = col_map["Selite"]
    debit_idx = col_map["Debet €"]
    credit_idx = col_map["Kredit €"]
    saldo_idx = col_map["Saldo €"]
    isna = pd.isna

    entries = []
    # Optimization: itertuples avoids pandas Series instantiation per row (~7x speedup).
    for row in df.itertuples(index=False):
        pvm_val = row[pvm_idx]
        if isna(pvm_val):
            continue

        # Fast path: direct slicing for standard 10-char 'dd.mm.yyyy' avoids strptime regex overhead
        pvm_str = str(pvm_val).strip()
        if len(pvm_str) == 10 and pvm_str[2] == "." and pvm_str[5] == ".":
            try:
                entry_date = datetime(
                    int(pvm_str[6:10]), int(pvm_str[3:5]), int(pvm_str[0:2])
                ).date()
            except ValueError:
                entry_date = datetime.strptime(pvm_str, "%d.%m.%Y").date()
        else:
            entry_date = datetime.strptime(pvm_str, "%d.%m.%Y").date()

        voucher_val = row[voucher_idx]
        voucher = unescape_cell(str(voucher_val)) if not isna(voucher_val) else ""

        # Puretaan CSV-kaavasuojaus (heittomerkki) sisäänluvussa
        acc_num_raw = row[acc_num_idx]
        if isna(acc_num_raw):
            continue
        if isinstance(acc_num_raw, float):
            if not acc_num_raw.is_integer():
                raise ValueError(
                    f"Virheellinen tilinumero {acc_num_raw} tositteella {voucher or 'tuntematon'}: "
                    "tilinumeron on oltava kokonaisluku."
                )
            acc_num = int(acc_num_raw)
        elif isinstance(acc_num_raw, int):
            acc_num = acc_num_raw
        else:
            acc_str = unescape_cell(str(acc_num_raw)).strip()
            if acc_str.startswith("'"):
                acc_str = acc_str[1:].strip()
            if not acc_str:
                continue
            if "." in acc_str:
                try:
                    f_val = float(acc_str)
                except ValueError:
                    raise ValueError(
                        f"Virheellinen tilinumero {acc_num_raw!r} tositteella {voucher or 'tuntematon'}."
                    ) from None
                if not f_val.is_integer():
                    raise ValueError(
                        f"Virheellinen tilinumero {acc_num_raw!r} tositteella {voucher or 'tuntematon'}: "
                        "tilinumeron on oltava kokonaisluku."
                    )
                acc_num = int(f_val)
            else:
                try:
                    acc_num = int(acc_str)
                except ValueError:
                    raise ValueError(
                        f"Virheellinen tilinumero {acc_num_raw!r} tositteella {voucher or 'tuntematon'}."
                    ) from None

        acc_name_val = row[acc_name_idx]
        acc_name = unescape_cell(str(acc_name_val)) if not isna(acc_name_val) else ""
        partner_val = row[partner_idx] if partner_idx is not None else None
        partner = (
            unescape_cell(str(partner_val))
            if partner_val is not None and not isna(partner_val)
            else None
        )
        desc_val = row[desc_idx]
        desc = unescape_cell(str(desc_val)) if not isna(desc_val) else ""
        debit_val = row[debit_idx]
        credit_val = row[credit_idx]
        saldo_val = row[saldo_idx]

        entries.append(
            Paakirjavienti(
                account_number=acc_num,
                account_name=acc_name,
                date=entry_date,
                voucher_id=voucher,
                partner=partner,
                description=desc,
                debit=str(debit_val) if not isna(debit_val) else "0",
                credit=str(credit_val) if not isna(credit_val) else "0",
                balance=str(saldo_val) if not isna(saldo_val) else "0",
            )
        )
    return entries


def parse_wise(stream: TextIO, account_id: str | None = None) -> list[Pankkitapahtuma]:
    # Tekstikentät luetaan nimenomaan merkkijonoina. Suomalainen viitenumero
    # on pelkkiä numeroita, joten pandas päättelisi sarakkeen tyypiksi floatin
    # ja "765090385083" muuttuisi arvoksi 765090385083.0, jonka
    # Pankkitapahtuma.reference hylkää. Rahasarakkeet jätetään ennalleen.
    df = pd.read_csv(
        stream,
        dtype={
            "TransferWise ID": str,
            "Payment Reference": str,
            "Payee Name": str,
            "Payer Name": str,
            "Merchant": str,
            "Description": str,
        },
    )

    # Heittomerkit puretaan vain omasta suojatusta viennistä (merkkisarake).
    marked = is_marked(list(df.columns))

    def unescape_cell(value):
        return unescape_if_marked(value, marked)

    col_map = {name: i for i, name in enumerate(df.columns)}
    date_idx = col_map["Date"]
    amount_idx = col_map["Amount"]
    curr_idx = col_map["Currency"]
    desc_idx = col_map["Description"]
    tw_id_idx = col_map.get("TransferWise ID")
    ref_idx = col_map.get("Payment Reference")
    payee_idx = col_map.get("Payee Name")
    merchant_idx = col_map.get("Merchant")
    ex_to_idx = col_map.get("Exchange To")
    ex_to_amt_idx = col_map.get("Exchange To Amount")

    isna = pd.isna
    transactions = {}

    # Optimization: itertuples avoids pandas Series instantiation per row,
    # and direct slicing for dd-mm-yyyy dates avoids strptime regex (~4-5x speedup).
    for row_num, row in enumerate(df.itertuples(index=False)):
        row_date = str(row[date_idx]).strip()
        if len(row_date) == 10 and row_date[2] == "-" and row_date[5] == "-":
            try:
                trans_date = datetime(
                    int(row_date[6:10]), int(row_date[3:5]), int(row_date[0:2])
                ).date()
            except ValueError:
                trans_date = datetime.strptime(row_date, "%d-%m-%Y").date()
        else:
            trans_date = datetime.strptime(row_date, "%d-%m-%Y").date()

        currency = row[curr_idx]
        raw_amt = row[amount_idx]
        amount_val = Decimal(str(raw_amt)) if not isna(raw_amt) else Decimal(0)

        amount_eur = None
        if currency == "EUR":
            amount_eur = amount_val
        elif (
            ex_to_idx is not None
            and row[ex_to_idx] == "EUR"
            and ex_to_amt_idx is not None
            and not isna(row[ex_to_amt_idx])
        ):
            amount_eur = Decimal(str(row[ex_to_amt_idx]))

        tw_id = row[tw_id_idx] if tw_id_idx is not None else None
        if tw_id is None or isna(tw_id):
            tw_id = f"NO_ID_{row_num}"
        else:
            tw_id = unescape_cell(str(tw_id))

        if tw_id not in transactions:
            payee_val = (
                unescape_cell(str(row[payee_idx]))
                if payee_idx is not None and not isna(row[payee_idx])
                else None
            )
            merchant_val = (
                unescape_cell(str(row[merchant_idx]))
                if merchant_idx is not None and not isna(row[merchant_idx])
                else None
            )
            ref_val = (
                unescape_cell(str(row[ref_idx]))
                if ref_idx is not None and not isna(row[ref_idx])
                else None
            )
            desc_val = (
                unescape_cell(str(row[desc_idx]))
                if desc_idx is not None and not isna(row[desc_idx])
                else ""
            )
            transactions[tw_id] = {
                "id": tw_id,
                "date": trans_date,
                "amount": amount_val,
                "currency": currency,
                "description": desc_val,
                "payee_name": payee_val,
                "merchant": merchant_val,
                "reference": ref_val,
                "amount_eur": amount_eur,
                "account_id": account_id,
            }
        else:
            existing = transactions[tw_id]
            existing["amount"] += amount_val
            if amount_eur is not None:
                if existing["amount_eur"] is None:
                    existing["amount_eur"] = amount_eur
                else:
                    existing["amount_eur"] += amount_eur
            existing["date"] = min(existing["date"], trans_date)

    result = []
    for tw_id, data in transactions.items():
        result.append(
            Pankkitapahtuma(
                id=data["id"],
                date=data["date"],
                amount=str(data["amount"]),
                currency=data["currency"],
                description=data["description"],
                payee_name=data["payee_name"],
                merchant=data["merchant"],
                reference=data["reference"],
                amount_eur=data["amount_eur"],
                account_id=data["account_id"],
            )
        )
    return result


def parse_balance_sheet(stream: TextIO) -> list[Tasevienti]:
    # tase.csv format: First col is account (number + name), second is balance.
    # We read all columns and pick the first two non-empty ones if possible.
    # Optimization: using csv.reader with pre-compiled regexes avoids the heavy
    # pandas DataFrame construction and df.iterrows() pd.Series overhead (~15x speedup).
    reader = csv.reader(stream, delimiter=";", quotechar='"')

    entries = []
    for row in reader:
        # Find first two non-empty cells in the row
        cells = [c.strip() for c in row if c and c.strip()]
        if len(cells) < 2:
            continue

        # Puretaan CSV-kaavasuojaus (heittomerkki) solujen sisäänluvussa
        raw_account = cells[0]
        balance_str = unescape_cell(cells[1])

        # Basic check: balance must have at least one digit and not be a date
        if not _TASE_DIGIT.search(balance_str) or _TASE_INVALID.search(balance_str):
            continue

        # If balance_str looks like a date (dd.mm.yyyy), skip
        if _TASE_DATE.match(balance_str):
            continue

        # Try to extract account number and name (e.g. "1910 Pankkitili 1")
        match = _TASE_ACCOUNT.match(raw_account)
        if match:
            acc_num = int(match.group(1))
            acc_name = unescape_cell(match.group(2))
        elif raw_account.startswith("'") and _TASE_ACCOUNT.match(raw_account[1:]):
            match_esc = _TASE_ACCOUNT.match(raw_account[1:])
            acc_num = int(match_esc.group(1))
            acc_name = unescape_cell(match_esc.group(2))
        else:
            account_str = unescape_cell(raw_account)
            match_unesc = _TASE_ACCOUNT.match(account_str)
            if match_unesc:
                acc_num = int(match_unesc.group(1))
                acc_name = unescape_cell(match_unesc.group(2))
            else:
                acc_num = None
                acc_name = account_str

        entries.append(
            Tasevienti(
                account_number=acc_num, account_name=acc_name, balance=balance_str
            )
        )
    return entries


def parse_supporting_cast_orders(file_path: str):
    import csv
    from datetime import datetime
    from decimal import Decimal

    monthly_data = {}
    with open(file_path, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if row.get("Status", "").strip().lower() == "success":
                dt_str = (
                    row.get("Purchased At", "").strip()
                    or row.get("Created At", "").strip()
                )
                if not dt_str:
                    continue
                dt = datetime.strptime(dt_str[:10], "%Y-%m-%d")
                m_key = dt.strftime("%Y-%m")

                if m_key not in monthly_data:
                    monthly_data[m_key] = {
                        "date": dt_str[:10],
                        "gross": Decimal("0.00"),
                        "app_fee": Decimal("0.00"),
                        "proc_fee": Decimal("0.00"),
                        "count": 0,
                    }

                monthly_data[m_key]["date"] = max(monthly_data[m_key]["date"], dt_str[:10])

                monthly_data[m_key]["gross"] += Decimal(
                    row.get("Charge Amount", "0").strip() or "0"
                )
                monthly_data[m_key]["app_fee"] += Decimal(
                    row.get("Application Fee", "0").strip() or "0"
                )
                monthly_data[m_key]["proc_fee"] += Decimal(
                    row.get("Processor Fee", "0").strip() or "0"
                )
                monthly_data[m_key]["count"] += 1

    return monthly_data


def _wise_decimal(value):
    """Rahamäärä Decimaliksi ilman float-välivaihetta."""
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value)).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None


def _wise_date(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        # "2025-06-15T10:30:00.000Z" -> 2025-06-15
        return datetime.fromisoformat(value).date()
    except ValueError:
        try:
            return datetime.strptime(value[:10], "%Y-%m-%d").date()
        except ValueError:
            return None


def parse_wise_api_response(payload, account_id: str | None = None) -> list[Pankkitapahtuma]:
    """Muuntaa Wisen statement.json-vastauksen Pankkitapahtuma-olioiksi.

    Vastine parse_wise():lle, joka lukee saman datan CSV:stä. Kaikki kentät
    haetaan varovasti: puuttuva valinnainen lohko ei saa kaataa koko tuontia,
    ja rivi jota ei voi tulkita ohitetaan mieluummin kuin arvataan.
    """
    if not isinstance(payload, dict):
        return []

    out: list[Pankkitapahtuma] = []
    for idx, tx in enumerate(payload.get("transactions") or []):
        if not isinstance(tx, dict):
            continue

        tx_date = _wise_date(tx.get("date"))
        amount_block = tx.get("amount") or {}
        amount = _wise_decimal(amount_block.get("value"))
        currency = amount_block.get("currency")
        if tx_date is None or amount is None or not currency:
            continue

        details = tx.get("details") or {}
        if not isinstance(details, dict):
            details = {}
        merchant_block = details.get("merchant") or {}
        if not isinstance(merchant_block, dict):
            merchant_block = {}
        merchant = merchant_block.get("name")

        # description on pakollinen mallissa; rakennetaan aina jotain.
        description = (
            details.get("description")
            or details.get("paymentReference")
            or merchant
            or details.get("type")
            or tx.get("type")
            or "Wise-tapahtuma"
        )

        ref_number = tx.get("referenceNumber")
        tx_id = ref_number or f"WISE-{tx_date.isoformat()}-{amount}-{idx}"

        out.append(
            Pankkitapahtuma(
                id=str(tx_id),
                date=tx_date,
                amount=amount,
                currency=currency,
                description=str(description),
                payee_name=details.get("senderName") or merchant,
                merchant=merchant,
                reference=details.get("paymentReference"),
                # Muuntoa ei tehdä täällä; kutsuja hoitaa ECB-kurssit kuten
                # CSV-polussakin. EUR ei tarvitse muuntoa.
                amount_eur=amount if currency == "EUR" else None,
                account_id=account_id,
            )
        )

    return out
