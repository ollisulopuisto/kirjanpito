"""Wisen tiliotteet Enable Bankingista - käsin latauksen korvaaja.

Tuottaa saman CSV:n, jonka Wisen web-sovellus antaa
(<vuosi>/tiliotteet/ajantasaiset/statement_<saldo>_<VAL>_<alku>_<loppu>.csv),
joten rebuild_accounting, parse_wise ja Etusivun täsmäytys lukevat sen
muuttumattomina.

MITÄ PSD2-AINEISTOSTA SAADAAN, MITÄ EI

Mitattu 2026-12-04 koko vuoden 2026 aineistolla käsin ladattua vasten:

- **Saldotunnus** on entry_referencen alussa: "100000002.CARD-4550766863".
  Tili ja tiedostonimi saadaan siitä, ei arvailemalla valuutasta - jarit
  ovat samaa valuuttaa kuin päätili.
- **Palkkiot** tulevat omina riveinään (FEE-CARD-...), kuten Wisen omassakin
  CSV:ssä. Emorivin Total fees on Wisen CSV:ssä pelkkä tieto, ja sama luku
  on kuvauksessa "(fee: 0.37 EUR)" - se luetaan sieltä.
- **Valuuttamäärä** korttiostoissa on kuvauksessa ("of 95.88 USD") ->
  Exchange To / Exchange To Amount. Wisen tarkkaa kurssia ei ole; se jää
  tyhjäksi eikä sitä lasketa, koska laskettu kurssi näyttäisi oikealta.
- **Running Balance** ei tule rajapinnasta. Se lasketaan alkusaldosta, joka
  otetaan saman tilin aiemmasta tiliotteesta. Rajapinnan saldo (ITAV)
  sisältää katevaraukset ja odottavat maksut, joten siitä taaksepäin
  laskeminen antaisi väärän alkusaldon juuri silloin kun maksuja on
  matkalla.
- **Kellonaikaa** ei ole, vain kirjauspäivä. Päivän sisäinen järjestys
  säilytetään millisekunteina, jotta rebuildin lajittelu pitää rajapinnan
  järjestyksen (palkkiorivi ennen emoriviä, kuten Wisellä).
- PSD2 antaa vain kirjatut tapahtumat. Peruutetut katevaraukset (pari
  -X/+X) puuttuvat - ne nettoutuvat nollaan.
"""

import csv
import os
import re
from datetime import date
from decimal import Decimal, InvalidOperation

from csv_safety import is_marked, unescape_if_marked

_FEE_RE = re.compile(r"\(fee: ([\d.,]+) [A-Z]{3}\)")
_CARD_RE = re.compile(r"^Card transaction of ([\d.,]+) ([A-Z]{3}) issued by (.*?)(?: \(fee: [^)]*\))?$")


def _dec(text):
    try:
        return Decimal(str(text).replace(",", ""))
    except (InvalidOperation, TypeError):
        return None


def split_reference(entry_reference):
    """("100000002", "CARD-4550766863") tai (None, alkuperäinen)."""
    ref = str(entry_reference or "")
    head, sep, tail = ref.partition(".")
    if sep and head.isdigit():
        return head, tail
    return None, ref


def _name(party):
    return ((party or {}).get("name") or "").strip() if isinstance(party, dict) else ""


def _message(transaction, tw_id):
    """Remittance-tiedon viesti ilman Wisen omaa tunnistetta."""
    info = transaction.get("remittance_information") or []
    if not isinstance(info, list):
        info = [info]
    parts = [str(x).strip() for x in info if str(x or "").strip()]
    return " ".join(p for p in parts if p != tw_id)


def _signed(transaction):
    amount = _dec((transaction.get("transaction_amount") or {}).get("amount"))
    if amount is None:
        return None
    indicator = (transaction.get("credit_debit_indicator") or "").upper()
    if indicator == "DBIT":
        return -abs(amount)
    if indicator == "CRDT":
        return abs(amount)
    return None


def to_wise_row(transaction):
    """Yksi PSD2-tapahtuma Wisen CSV-rivin muotoon (ilman Running Balancea)."""
    t = transaction or {}
    balance_id, tw_id = split_reference(t.get("entry_reference"))
    amount = _signed(t)
    currency = ((t.get("transaction_amount") or {}).get("currency") or "").upper()
    code = ((t.get("bank_transaction_code") or {}).get("code") or "").upper()
    credit = (t.get("credit_debit_indicator") or "").upper() == "CRDT"
    message = _message(t, tw_id)
    day = date.fromisoformat(str(t.get("booking_date") or t.get("value_date"))[:10])

    row = {
        "TransferWise ID": tw_id,
        "Date": day.strftime("%d-%m-%Y"),
        "Amount": f"{amount:.2f}" if amount is not None else "",
        "Currency": currency,
        "Description": message,
        "Payment Reference": "",
        "Total fees": "0.00",
        "Transaction Type": "CREDIT" if credit else "DEBIT",
        "Transaction Details Type": code,
    }

    if code == "ACCRUAL_CHARGE" and "Assets service fee" in message:
        # Sama maksu, eri sanamuoto kuin Wisen CSV:ssä. Säännöt ja
        # alkuperäisen päiväkirjan täsmäytys tuntevat CSV:n muodon.
        row["Description"] = "Wise Assets Europe Fee"
    elif code == "CARD":
        match = _CARD_RE.match(message)
        if match:
            row["Merchant"] = match.group(3)
            if match.group(2) != currency:
                row["Exchange From"] = currency
                row["Exchange To"] = match.group(2)
                row["Exchange To Amount"] = match.group(1)
        fee = _FEE_RE.search(message)
        if fee:
            row["Total fees"] = fee.group(1)
        if tw_id.startswith("FEE-"):
            row["Total fees"] = "0"
    elif code in ("TRANSFER", "DEPOSIT", "") and credit and _name(t.get("debtor")):
        payer = _name(t.get("debtor"))
        row["Payer Name"] = payer
        row["Payment Reference"] = message
        row["Description"] = (
            f"Received money from {payer} with reference {message}"
            if message else f"Received money from {payer}"
        )
    elif code in ("TRANSFER", "") and not credit and _name(t.get("creditor")):
        # Tyhjä koodi: muut pankit (Holvi) eivät kerro tapahtumatyyppiä,
        # mutta vastapuoli riittää samaan sanamuotoon kuin Wisellä.
        payee = _name(t.get("creditor"))
        row["Payee Name"] = payee
        row["Payment Reference"] = message
        row["Description"] = f"Sent money to {payee}"
        iban = ((t.get("creditor_account") or {}).get("iban") or "").replace(" ", "")
        if iban:
            row["Payee Account Number"] = " ".join(
                iban[i:i + 4] for i in range(0, len(iban), 4)
            )

    return balance_id, row


def api_rows(transactions, default_key=None):
    """Kirjatut tapahtumat saldoittain, vanhin ensin: {saldotunnus: [rivit]}.

    Wisen rivit kantavat saldotunnuksen itse; muiden pankkien rivit saavat
    default_keyn (tilin tiliotetunnus). Ilman kumpaakaan rivi ohitetaan,
    koska ei tiedetä, mihin tiliotteeseen se kuuluu. Date Time ja Running Balance lisätään
    vasta finish_rowsissa, koska ne riippuvat siitä, mihin rivit liitetään.
    """
    by_balance = {}
    for t in transactions or []:
        if (t or {}).get("status") not in (None, "BOOK"):
            continue
        balance_id, row = to_wise_row(t)
        balance_id = balance_id or default_key
        if balance_id and row["Amount"]:
            by_balance.setdefault(balance_id, []).append(row)

    for rows in by_balance.values():
        # Vakaa lajittelu: päivän sisällä rajapinnan järjestys säilyy.
        rows.sort(key=lambda r: r["Date"][6:] + r["Date"][3:5] + r["Date"][:2])
        # Palkkiorivillä Wise toistaa emorivin kauppiaan.
        merchants = {r["TransferWise ID"]: r.get("Merchant") for r in rows}
        for r in rows:
            parent = r["TransferWise ID"].removeprefix("FEE-")
            if parent != r["TransferWise ID"] and merchants.get(parent):
                r["Merchant"] = merchants[parent]
    return by_balance


def finish_rows(rows, opening):
    """Kellonaika ja juokseva saldo, vanhin ensin. Muuttaa rivejä paikallaan.

    Millisekunnit kantavat päivänsisäisen järjestyksen rebuildin
    lajitteluun, joka käyttää Date Timea.
    """
    running = Decimal(opening or 0)
    seq, last_day = 0, None
    for row in rows:
        seq = seq + 1 if row["Date"] == last_day else 0
        last_day = row["Date"]
        row["Date Time"] = f"{row['Date']} 00:00:00.{min(seq, 999):03d}"
        running += Decimal(row["Amount"])
        row["Running Balance"] = f"{running:.2f}"
    return rows


def _read(path):
    with open(path, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        marked = is_marked(reader.fieldnames)
        return [{k: unescape_if_marked(v, marked) for k, v in r.items()} for r in reader]


def _chrono_key(row):
    dt = (row.get("Date Time") or row.get("Date") or "").strip()
    # dd-mm-yyyy[ hh:mm:ss.fff]
    return dt[6:10] + dt[3:5] + dt[0:2] + dt[10:]


def opening_from_statement(path):
    """Saldo ennen tiliotteen ensimmäistä tapahtumaa, tai None."""
    rows = [r for r in _read(path) if _dec(r.get("Running Balance")) is not None]
    if not rows:
        return None
    first = min(rows, key=_chrono_key)
    return _dec(first["Running Balance"]) - (_dec(first.get("Amount")) or Decimal(0))


def closing_from_statement(path):
    """Tiliotteen viimeisen tapahtuman jälkeinen saldo, tai None."""
    rows = [r for r in _read(path) if _dec(r.get("Running Balance")) is not None]
    if not rows:
        return None
    return _dec(max(rows, key=_chrono_key)["Running Balance"])


def find_balance_statement(directory, balance_id):
    """Saman saldon tiliote hakemistosta, tai None."""
    if not directory or not os.path.isdir(directory):
        return None
    for name in sorted(os.listdir(directory)):
        if name.startswith(f"statement_{balance_id}_") and name.endswith(".csv"):
            return os.path.join(directory, name)
    return None


def _is_own_export(path):
    """Onko tiedosto tämän moduulin (tai wise_syncin) kirjoittama."""
    with open(path, "r", encoding="utf-8", newline="") as f:
        return is_marked(next(csv.reader(f), []))


def merge_statement(prior_rows, new_rows, opening):
    """Aiempi tiliote + rajapinnan uudet rivit, uusin ensin.

    Aiemman tiliotteen rivit säilyvät sellaisinaan: käsin ladatussa on
    tarkka kellonaika, kurssi ja katevarausparit, joita PSD2 ei anna.
    Parien pudottaminen siirtäisi jokaista myöhempää T-tositenumeroa,
    koska rebuild numeroi tositteet tiliotteen rivien järjestyksessä.
    Rajapinnasta lisätään vain tunnisteet, joita tiliotteessa ei vielä ole.

    Palauttaa (rivit, lisättyjen määrä).
    """
    known = {(r.get("TransferWise ID") or "").strip() for r in prior_rows}
    fresh = [r for r in new_rows if r["TransferWise ID"] not in known]
    if prior_rows:
        closing = closing_from_rows(prior_rows)
        opening = closing if closing is not None else opening
    finish_rows(fresh, opening)
    if prior_rows and fresh:
        # Tiliotteen viimeisen päivän uudet rivit tulivat sen jälkeen, kun
        # tiliote ladattiin. Kellonaika 00:00 lajittelisi ne ladattujen
        # edelle ja siirtäisi jo annettua T-numeroa.
        last_day = max(prior_rows, key=_chrono_key).get("Date")
        for seq, row in enumerate(r for r in fresh if r["Date"] == last_day):
            row["Date Time"] = f"{row['Date']} 23:59:59.{min(seq, 999):03d}"
    combined = sorted(prior_rows + fresh, key=_chrono_key, reverse=True)
    return combined, len(fresh)


def closing_from_rows(rows):
    rows = [r for r in rows if _dec(r.get("Running Balance")) is not None]
    if not rows:
        return None
    return _dec(max(rows, key=_chrono_key)["Running Balance"])


def _registry(root):
    import bank_accounts
    from paths import project_root

    try:
        return bank_accounts.load_from_file(root or project_root())
    except (OSError, ValueError):
        return []


def _statement_key_for(account, registry):
    """Tiliotetunnus tilille, jonka tapahtumissa ei ole Wisen saldotunnusta.

    Ensin asetusten bank_accounts-luettelo IBANin perusteella, sitten
    IBANin numero-osa. Wisen tileillä tätä ei käytetä: niiden rivit kantavat
    saldotunnuksen itse.
    """
    import bank_accounts

    iban = (((account or {}).get("account_id") or {}).get("iban") or "").replace(" ", "").upper()
    for entry in registry:
        if iban and entry.iban == iban:
            return entry.statement_id
    return bank_accounts.statement_key(iban) or None


def account_balance_ids(transactions):
    """Saldotunnukset, jotka tilin tapahtumissa esiintyvät."""
    return {split_reference((t or {}).get("entry_reference"))[0] for t in transactions or []} - {None}


def sync_statements(client, accounts, year, root=None, out=print, today=None):
    """Noutaa Wisen tapahtumat ja päivittää vuoden tiliotteet.

    Palauttaa listan {balance_id, currency, label, added, path}.
    """
    import shutil

    from enable_banking_sync import account_label
    from fiscal_year import period_for_label
    from wise_sync import statement_dir, statement_filename, write_statement_csv

    year = str(year)
    directory = statement_dir(year, root)
    year_dir = os.path.dirname(os.path.dirname(directory))
    if os.path.exists(os.path.join(year_dir, "locked")):
        # Lukitun kauden tilinpäätös on annettu; sen lähdeaineistoa ei muuteta.
        raise SyncError(f"Tilikausi {year} on lukittu, tiliotteita ei päivitetä.")
    period = period_for_label(year)
    end = min(period.end, today or date.today())
    prev_directory = statement_dir(int(year) - 1, root)
    archive = os.path.join(os.path.dirname(directory), "arkisto")
    os.makedirs(directory, exist_ok=True)
    registry = _registry(root)

    results = []
    for account in accounts or []:
        uid = (account or {}).get("uid")
        if not uid:
            continue
        transactions = client.get_transactions(uid, date_from=period.start, date_to=end) or []
        currency = (account.get("currency") or "").upper()
        label = account_label(account)
        key = _statement_key_for(account, registry)
        for balance_id, rows in api_rows(transactions, default_key=key).items():
            prior = find_balance_statement(directory, balance_id)
            prior_rows = _read(prior) if prior else []
            opening = None
            if not prior:
                previous = find_balance_statement(prev_directory, balance_id)
                opening = closing_from_statement(previous) if previous else None
                if opening is None:
                    out(f"  {label}: ei aiempaa tiliotetta, alkusaldo 0.00")
            merged, added = merge_statement(prior_rows, rows, opening)
            entry = {"balance_id": balance_id, "currency": currency, "label": label,
                     "added": added, "path": prior}
            results.append(entry)
            if not added:
                out(f"{label} ({currency}): ajan tasalla")
                continue

            start = period.start
            target = os.path.join(directory, statement_filename(balance_id, currency, start, end))
            if prior and not _is_own_export(prior):
                # Käsin ladattu tiliote on lähdeaineistoa: se arkistoidaan,
                # ei kirjoiteta yli.
                os.makedirs(archive, exist_ok=True)
                shutil.copy2(prior, os.path.join(archive, os.path.basename(prior)))
            if prior and os.path.abspath(prior) != os.path.abspath(target):
                # Uusi sisältö vanhan nimen alle ja sitten nimenvaihto:
                # samalle saldolle ei ole hetkeäkään kahta tiliotetta.
                write_statement_csv(prior, merged)
                os.replace(prior, target)
            else:
                write_statement_csv(target, merged)
            entry["path"] = target
            out(f"{label} ({currency}): +{added} tapahtumaa -> {os.path.basename(target)}")
    return results


class SyncError(Exception):
    """Nouto ei onnistunut; viesti kertoo käyttäjälle mitä tehdä."""


def sync_year(year, root=None, out=print):
    """Koko nouto kaikista valtuutetuista pankeista: CLI:n ja TUI:n yhteinen polku.

    Umpeutunut suostumus yhdessä pankissa ei estä muiden noutoa; siitä
    varoitetaan ja jatketaan.
    """
    from config import MissingCredential, enable_banking_settings
    from enable_banking_auth import (
        aspsp_name,
        days_left,
        list_sessions,
        usable_accounts,
    )
    from enable_banking_client import EnableBankingClient, EnableBankingError

    sessions = list_sessions()
    if not sessions:
        raise SyncError("Ei pankkivaltuutuksia. Aja: python3 enable_banking_auth.py --bank <pankki>")
    try:
        settings = enable_banking_settings()
    except MissingCredential as e:
        raise SyncError(str(e)) from e

    results = []
    with EnableBankingClient(settings["application_id"], settings["private_key_pem"]) as client:
        for bank, session in sessions:
            label = session.get("aspsp") or aspsp_name(bank)
            if days_left(session) <= 0:
                out(f"{label}: suostumus umpeutunut, aja: python3 enable_banking_auth.py --bank {bank}")
                continue
            try:
                results += sync_statements(client, usable_accounts(session), year, root=root, out=out)
            except EnableBankingError as e:
                out(f"{label}: Enable Banking -virhe: {e}")
    return results


# --- Haun ajankohta ja rajoitus ----------------------------------------------
#
# Pankit rajoittavat PSD2-hakuja, joita käyttäjä ei itse käynnistä (4 kertaa
# vuorokaudessa tiliä kohden). Käynnistyksen automaattihaku ajetaan siksi vain,
# jos edellisestä on kulunut AUTO_SYNC_AFTER, ja käsin painetulla w:llä on
# lyhyt jäähy toistuvia painalluksia vastaan.

AUTO_SYNC_AFTER_SECONDS = 6 * 3600
MANUAL_COOLDOWN_SECONDS = 120


def _last_sync_path():
    config_home = os.environ.get("XDG_CONFIG_HOME") or "~/.config"
    return os.path.join(os.path.expanduser(config_home), "kirjanpito", "tiliotteet_haettu.json")


def last_sync(path=None):
    """Edellisen onnistuneen haun aika (datetime, paikallinen), tai None."""
    import json
    from datetime import datetime

    try:
        with open(path or _last_sync_path(), encoding="utf-8") as f:
            return datetime.fromisoformat(json.load(f)["at"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def record_sync(now=None, path=None):
    import json
    from datetime import datetime

    from paths import atomic_write

    target = path or _last_sync_path()
    os.makedirs(os.path.dirname(target), exist_ok=True)
    stamp = (now or datetime.now()).isoformat(timespec="seconds")
    atomic_write(target, json.dumps({"at": stamp}))


def seconds_since_sync(now=None, path=None):
    from datetime import datetime

    last = last_sync(path)
    if last is None:
        return None
    return ((now or datetime.now()) - last).total_seconds()


def relative_age(seconds):
    """Ikä ihmiselle: "juuri nyt", "5 min sitten", "3 h sitten", "eilen", "4 pv sitten"."""
    if seconds is None:
        return "ei haettu"
    s = max(0, int(seconds))
    if s < 60:
        return "juuri nyt"
    if s < 3600:
        return f"{s // 60} min sitten"
    if s < 24 * 3600:
        return f"{s // 3600} h sitten"
    days = s // (24 * 3600)
    return "eilen" if days == 1 else f"{days} pv sitten"


def age_colour(seconds):
    """Väri tuoreuden mukaan: vihreä < 1 h, tavallinen < 1 pv, keltainen < 7 pv, punainen."""
    if seconds is None:
        return "red"
    if seconds < 3600:
        return "green"
    if seconds < 24 * 3600:
        return ""
    if seconds < 7 * 24 * 3600:
        return "yellow"
    return "red"
