import asyncio
import os

from exchange import ExchangeRateService
from models import Paakirjavienti, Pankkitapahtuma, Tasevienti
from parsers import parse_balance_sheet, parse_ledger, parse_wise
from paths import (
    data_dir as default_data_dir,
)
from paths import (
    find_statements,
    normalize_path,
    root_for_data_dir,
    template_path,
)


def _load_local_data(
    v6_dir: str,
) -> tuple[list[Paakirjavienti], list[Pankkitapahtuma], list[Tasevienti]]:
    paakirja_file = normalize_path(os.path.join(v6_dir, "pääkirja_cleaned.csv"))
    if not os.path.exists(paakirja_file):
        paakirja_file = normalize_path(os.path.join(v6_dir, "pääkirja.csv"))
    tase_file = normalize_path(os.path.join(v6_dir, "tase.csv"))

    # Tiliotteet haetaan samalla haulla kuin rebuild_accounting: ne ovat
    # tiliotteet/ajantasaiset/-hakemistossa, eivät tilikauden juuressa.
    # Pelkkä juuren listaus antoi tyhjän pankkiaineiston, jolloin
    # täsmäytysnäkymä ei raportoinut yhtään poikkeamaa - ei siksi, että
    # kaikki täsmäsi, vaan siksi ettei mitään ollut tarkastettavana.
    statements = find_statements(v6_dir)
    wise_files = sorted(statements.values())
    wise_files += [
        normalize_path(os.path.join(v6_dir, f))
        for f in os.listdir(v6_dir)
        if "tilitapahtumat" in f.lower() and f.endswith(".csv")
    ]

    import csv

    import db

    root_dir = root_for_data_dir(v6_dir)
    year = os.path.basename(os.path.abspath(v6_dir))
    db_path = os.path.join(root_dir, "accounting.db")
    db.init_db(db_path)

    # Load chart of accounts
    chart = {}
    tilikartta_path = template_path(root_dir, "tilikartta.csv")
    if os.path.exists(tilikartta_path):
        with open(tilikartta_path, "r", encoding="utf-8") as f:
            first_line = f.readline()
            delimiter = ";" if ";" in first_line else ","
            f.seek(0)
            reader_csv = csv.reader(f, delimiter=delimiter)
            for parts in reader_csv:
                if len(parts) >= 2:
                    num = parts[0].strip()
                    name = parts[1].strip().strip('"')
                    if num.isdigit():
                        chart[num] = name

    # Try loading ledger from DB
    db_ledger = db.get_active_ledger_entries(db_path, year, chart)

    paakirja = []
    if db_ledger:
        for entry in db_ledger:
            paakirja.append(
                Paakirjavienti(
                    account_number=entry["account_number"],
                    account_name=entry["account_name"],
                    date=entry["date"],
                    voucher_id=entry["voucher_id"],
                    partner=entry["partner"],
                    description=entry["description"],
                    debit=entry["debet"],
                    credit=entry["credit"],
                    balance=entry["balance"],
                )
            )
    else:
        # Fallback to CSV
        if os.path.exists(paakirja_file):
            with open(paakirja_file, "r", encoding="utf-8") as f:
                paakirja = parse_ledger(f)

    tase = []
    if os.path.exists(tase_file):
        with open(tase_file, "r", encoding="utf-8") as f:
            tase = parse_balance_sheet(f)

    import re
    all_wise = []
    for wf in wise_files:
        match = re.search(r'statement_(\d+)_', os.path.basename(wf))
        account_id = match.group(1) if match else None
        with open(wf, "r", encoding="utf-8") as f:
            all_wise.extend(parse_wise(f, account_id=account_id))

    return paakirja, all_wise, tase


async def load_all_data(
    v6_dir: str,
) -> tuple[list[Paakirjavienti], list[Pankkitapahtuma], list[Tasevienti]]:
    paakirja, all_wise, tase = await asyncio.to_thread(_load_local_data, v6_dir)

    # Convert USD to EUR
    exchange_service = ExchangeRateService()
    await exchange_service.fetch_all_rates()
    for pt in all_wise:
        if pt.currency == "USD":
            rate = exchange_service.get_rate(pt.date, "USD")
            if rate:
                pt.amount_eur = pt.amount / rate
            else:
                # Fallback or error
                pt.amount_eur = None
        else:
            pt.amount_eur = pt.amount

    return paakirja, all_wise, tase


async def main():
    import sys

    # Tilikausikansio voi tulla komentoriviltä; oletus on projektijuuren "v6".
    v6_dir = sys.argv[1] if len(sys.argv) > 1 else default_data_dir("v6")
    paakirja, pankkitapahtumat, tase = await load_all_data(v6_dir)
    print(f"Ladattu {len(paakirja)} pääkirjan vientiä.")
    print(f"Ladattu {len(pankkitapahtumat)} pankkitapahtumaa.")
    print(f"Ladattu {len(tase)} taseen tiliä.")


if __name__ == "__main__":
    asyncio.run(main())
