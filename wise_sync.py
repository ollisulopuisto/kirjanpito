"""Wise-tiliotteiden nouto rajapinnasta.

Korvaa tiliotteiden lataamisen käsin selaimesta. Tapahtumat kirjoitetaan
täsmälleen samaan CSV-muotoon, jota rebuild_accounting jo lukee
(<vuosi>/tiliotteet/ajantasaiset/statement_<saldo>_<VAL>_<alku>_<loppu>.csv),
joten mikään myöhempi vaihe ei muutu.

Käyttö:
    python wise_sync.py --year 2026                 # nouda puuttuvat
    python wise_sync.py --year 2026 --verify        # vertaa, älä kirjoita
    python wise_sync.py --year 2026 --overwrite     # korvaa olemassa olevat

Oletuksena olemassa olevaa tiliotetta EI korvata: käsin ladatut tiliotteet
ovat kirjanpidon lähdeaineistoa, eikä niitä pidä ylikirjoittaa rajapinnan
datalla ennen kuin --verify on osoittanut niiden vastaavan toisiaan.
"""

import argparse
import csv
import io
import os
import sys
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from csv_safety import (
    MARKER_COLUMN,
    MARKER_VALUE,
    escape_cell,
    is_marked,
    unescape_if_marked,
)
from paths import atomic_write, project_root

# Wisen oman CSV-viennin sarakkeet siinä järjestyksessä kuin parsers.parse_wise
# ne odottaa. Järjestystä ei saa muuttaa.
STATEMENT_COLUMNS = [
    "TransferWise ID",
    "Date",
    "Date Time",
    "Amount",
    "Currency",
    "Description",
    "Payment Reference",
    "Running Balance",
    "Exchange From",
    "Exchange To",
    "Exchange Rate",
    "Payer Name",
    "Payee Name",
    "Payee Account Number",
    "Merchant",
    "Card Last Four Digits",
    "Card Holder Full Name",
    "Attachment",
    "Note",
    "Total fees",
    "Exchange To Amount",
    "Transaction Type",
    "Transaction Details Type",
    # Viimeisenä: merkki siitä, että solut on suojattu (csv_safety). Muiden
    # sarakkeiden paikat eivät muutu.
    MARKER_COLUMN,
]


def _money(block, key="value"):
    if not isinstance(block, dict):
        return None
    v = block.get(key)
    if v is None:
        return None
    try:
        return Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None


def _fmt(value):
    return "" if value is None else str(value)


def _parse_iso(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        try:
            return datetime.strptime(value[:10], "%Y-%m-%d")
        except ValueError:
            return None


def statement_rows(payload):
    """Muuntaa statement.json-vastauksen Wisen CSV-vientiä vastaaviksi riveiksi.

    Kenttien nimet on johdettu Wisen dokumentaatiosta eikä niitä ole voitu
    varmistaa oikeaa vastausta vasten. --verify vertaa tulosta käsin
    ladattuun tiliotteeseen, mikä paljastaa väärin arvatun kentän.
    """
    if not isinstance(payload, dict):
        return []

    rows = []
    for tx in payload.get("transactions") or []:
        if not isinstance(tx, dict):
            continue

        dt = _parse_iso(tx.get("date"))
        amount = tx.get("amount") or {}
        details = tx.get("details") or {}
        if not isinstance(details, dict):
            details = {}
        merchant = details.get("merchant") or {}
        if not isinstance(merchant, dict):
            merchant = {}
        exchange = tx.get("exchangeDetails") or {}
        if not isinstance(exchange, dict):
            exchange = {}
        from_amount = exchange.get("fromAmount") or {}
        to_amount = exchange.get("toAmount") or {}

        rows.append(
            {
                "TransferWise ID": _fmt(tx.get("referenceNumber")),
                # parse_wise lukee päivän muodossa dd-mm-yyyy.
                "Date": dt.strftime("%d-%m-%Y") if dt else "",
                "Date Time": _fmt(tx.get("date")),
                "Amount": _fmt(_money(amount)),
                "Currency": _fmt(amount.get("currency") if isinstance(amount, dict) else None),
                "Description": _fmt(details.get("description")),
                "Payment Reference": _fmt(details.get("paymentReference")),
                "Running Balance": _fmt(_money(tx.get("runningBalance"))),
                "Exchange From": _fmt(
                    from_amount.get("currency") if isinstance(from_amount, dict) else None
                ),
                "Exchange To": _fmt(
                    to_amount.get("currency") if isinstance(to_amount, dict) else None
                ),
                "Exchange Rate": _fmt(exchange.get("rate")),
                "Payer Name": _fmt(details.get("senderName")),
                "Payee Name": _fmt(details.get("recipientName") or details.get("payeeName")),
                "Payee Account Number": _fmt(
                    details.get("recipientAccount") or details.get("senderAccount")
                ),
                "Merchant": _fmt(merchant.get("name")),
                "Card Last Four Digits": _fmt(details.get("cardLastFourDigits")),
                "Card Holder Full Name": _fmt(details.get("cardHolderFullName")),
                "Attachment": "",
                "Note": "",
                "Total fees": _fmt(_money(tx.get("totalFees"))),
                "Exchange To Amount": _fmt(
                    _money(to_amount) if isinstance(to_amount, dict) else None
                ),
                "Transaction Type": _fmt(tx.get("type")),
                "Transaction Details Type": _fmt(details.get("type")),
            }
        )
    return rows


def statement_filename(balance_id, currency, start, end):
    return f"statement_{balance_id}_{currency}_{start.isoformat()}_{end.isoformat()}.csv"


def write_statement_csv(path, rows):
    """Kirjoittaa tiliotteen atomisesti.

    Katkennut tiliote näyttäisi seuraavalla ajolla jo olemassa olevalta, ja
    existing_statement ohittaisi sen pysyvästi.
    """
    buffer = io.StringIO(newline="")
    # Käsin ladatussa tiliotteessa on sarakkeita, joita oma vienti ei tunne
    # (Wise Assets -rahaston kurssit). Ne säilytetään ennen merkkisaraketta,
    # jotta tiliotetta täydennettäessä mikään ei katoa.
    extra = []
    for r in rows:
        for k in r:
            if k not in STATEMENT_COLUMNS and k not in extra and k is not None:
                extra.append(k)
    fieldnames = STATEMENT_COLUMNS[:-1] + extra + [MARKER_COLUMN]
    writer = csv.DictWriter(buffer, fieldnames=fieldnames)
    writer.writeheader()
    # csv_safety.escape_cell estää solujen tulkitsemisen kaavoiksi taulukkolaskennassa.
    for r in rows:
        row = {k: escape_cell(v) for k, v in r.items() if k != MARKER_COLUMN}
        row[MARKER_COLUMN] = MARKER_VALUE
        writer.writerow(row)
    atomic_write(path, buffer.getvalue())


def statement_dir(year, root=None):
    return os.path.join(root or project_root(), str(year), "tiliotteet", "ajantasaiset")


def existing_statement(directory, balance_id):
    """Käsin ladattu tiliote samalle saldolle, jos sellainen on."""
    if not os.path.isdir(directory):
        return None
    for name in sorted(os.listdir(directory)):
        if (
            name.startswith("statement_")
            and f"_{balance_id}_" in name
            and name.endswith(".csv")
        ):
            return os.path.join(directory, name)
    return None


def compare_to_existing(path, rows):
    """Vertaa noudettuja rivejä käsin ladattuun tiliotteeseen.

    Palauttaa erot sanakirjana. Tämä on koko integraation tärkein tarkistus:
    jos jokin kenttä on arvattu väärin, se näkyy tässä.
    """
    with open(path, "r", encoding="utf-8") as f:
        old = list(csv.DictReader(f))

    def total(records, column):
        s = Decimal(0)
        for r in records:
            raw = (r.get(column) or "").strip()
            if not raw:
                continue
            try:
                s += Decimal(raw)
            except InvalidOperation:
                continue
        return s

    marked = bool(old) and is_marked(list(old[0].keys()))

    def _clean_id(val):
        # Vain oman viennin solut puretaan; käsin ladatun tiliotteen
        # heittomerkit ovat aitoja.
        return unescape_if_marked(val or "", marked).strip()

    old_ids = {_clean_id(r.get("TransferWise ID")) for r in old}
    new_ids = {_clean_id(r.get("TransferWise ID")) for r in rows}

    return {
        "rows_existing": len(old),
        "rows_api": len(rows),
        "amount_existing": total(old, "Amount"),
        "amount_api": total(rows, "Amount"),
        "only_in_existing": sorted(i for i in old_ids - new_ids if i),
        "only_in_api": sorted(i for i in new_ids - old_ids if i),
    }


def sync_year(client, year, root=None, overwrite=False, verify=False, out=print):
    """Noutaa kaikkien saldojen tiliotteet yhdelle tilikaudelle."""
    year = str(year)
    # Tiliotteet haetaan tilikauden rajapäivien mukaan, ei vuodenvaihteesta:
    # muuten poikkeavalla tilikaudella noudettaisiin väärä jakso ja osa
    # tapahtumista jäisi kokonaan hakematta.
    from fiscal_year import period_for_label

    period = period_for_label(year)
    start = period.start
    end = period.end
    today = date.today()
    end = min(end, today)

    directory = statement_dir(year, root)
    if not verify:
        os.makedirs(directory, exist_ok=True)

    results = []
    for balance in client.get_balances() or []:
        if not isinstance(balance, dict):
            continue
        balance_id = balance.get("id")
        currency = (balance.get("currency") or "").upper()
        if not balance_id or not currency:
            continue

        payload = client.get_statement(balance_id, currency, start, end)
        rows = statement_rows(payload)

        target = os.path.join(
            directory, statement_filename(balance_id, currency, start, end)
        )
        prior = existing_statement(directory, balance_id)

        entry = {
            "balance_id": balance_id,
            "currency": currency,
            "rows": len(rows),
            "path": target,
            "written": False,
            "comparison": None,
        }

        if prior:
            entry["comparison"] = compare_to_existing(prior, rows)
            c = entry["comparison"]
            match = (
                c["rows_existing"] == c["rows_api"]
                and c["amount_existing"] == c["amount_api"]
            )
            out(
                f"{currency} {balance_id}: rajapinta {c['rows_api']} riviä / "
                f"{c['amount_api']}, tiedosto {c['rows_existing']} riviä / "
                f"{c['amount_existing']} -> {'TÄSMÄÄ' if match else 'EROAA'}"
            )
        else:
            out(f"{currency} {balance_id}: {len(rows)} riviä, ei aiempaa tiliotetta")

        if verify:
            results.append(entry)
            continue

        # Tarkistus tehdään saldon eikä tiedostonimen perusteella: noudon
        # aikaväli päättyy tähän päivään, joten nimi eroaa käsin ladatusta.
        # Nimen varassa syntyisi toinen tiliote samalle saldolle, ja
        # rebuild_accounting.find_statement_file() ottaa niistä sen jonka
        # sattuu löytämään ensin.
        if prior and not overwrite:
            out(f"  ohitetaan, tiliote on jo olemassa: {os.path.basename(prior)}")
        else:
            if prior and os.path.abspath(prior) != os.path.abspath(target):
                # Uusi sisältö vanhan nimen alle ja vasta sitten nimenvaihto:
                # kumpikin askel on atominen, joten samalle saldolle ei
                # missään vaiheessa ole kahta tiliotetta.
                write_statement_csv(prior, rows)
                os.replace(prior, target)
                out(f"  korvattu vanha {os.path.basename(prior)}")
            else:
                write_statement_csv(target, rows)
            entry["written"] = True
            out(f"  kirjoitettu {os.path.basename(target)}")

        results.append(entry)

    return results


def main(argv=None):
    ap = argparse.ArgumentParser(description="Nouda Wise-tiliotteet rajapinnasta.")
    ap.add_argument("--year", default=str(date.today().year))
    ap.add_argument(
        "--verify",
        action="store_true",
        help="Vertaa rajapinnan dataa olemassa oleviin tiliotteisiin, älä kirjoita",
    )
    ap.add_argument(
        "--overwrite",
        action="store_true",
        help="Korvaa olemassa olevat tiliotetiedostot",
    )
    args = ap.parse_args(argv)

    from config import MissingCredential, wise_settings
    from wise_client import WiseClient, WiseError

    try:
        settings = wise_settings()
    except MissingCredential as e:
        raise SystemExit(str(e))

    # Tiliote vaatii vahvan tunnistautumisen myös pelkin lukuoikeuksin, joten
    # allekirjoittaja rakennetaan tässä eikä vain maksamista varten. Ilman
    # tätä nouto kaatui ScaRequirediin vaikka avain oli olemassa ja .env
    # osoitti siihen - ja virheilmoitus kehotti asettamaan sen uudelleen.
    signer = None
    key_path = settings.get("private_key_path")
    if key_path:
        if not os.path.exists(key_path):
            raise SystemExit(
                f"WISE_PRIVATE_KEY_PATH osoittaa tiedostoon jota ei ole: {key_path}"
            )
        from wise_payments import make_signer

        signer = make_signer(key_path)

    try:
        with WiseClient(
            settings["token"],
            profile_id=settings["profile_id"],
            signer=signer,
        ) as client:
            if not client.profile_id:
                client.profile_id = client.get_business_profile_id()
                print(f"Business-profiili: {client.profile_id}")
            sync_year(
                client,
                args.year,
                overwrite=args.overwrite,
                verify=args.verify,
            )
    except WiseError as e:
        raise SystemExit(f"Wise-virhe: {e}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
