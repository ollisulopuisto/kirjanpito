"""Tapahtumien nouto kaikilta Wise-tileiltä Enable Bankingin kautta.

--write päivittää tiliotteet (enable_banking_wise.py); ilman sitä tämä
vertaa rajapintaa käsin ladattuihin, kuten alla.

Tämä vastaa yhteen kysymykseen ennen kuin mitään kirjoitetaan kirjanpitoon:
mitkä Wisen CSV-tiliotteen sarakkeista PSD2-aineisto oikeasti täyttää.
Vastaus on mitattavissa, koska vertailukohta on olemassa - samoilta
jaksoilta on käsin ladatut tiliotteet.

Miksi vertailu on ensin: Wisen oma tiliote kantaa kentät, joiden varassa
jälleenrakennus tekee työnsä - Total fees, Exchange Rate, Exchange To
Amount. PSD2-aineistossa niille ei ole vastinetta. Jos ne puuttuvat, nouto
ei korvaa tiliotetta vaan täydentää sitä, ja se on eri asia kuin mitä
tästä toivoi.

TILIT

Jokainen tili kysytään, myös jarit. Wisen jarit jakavat päätilin IBANin ja
osa tulee pelkällä UIDilla, joten IBANin perusteella suodattaminen
pudottaisi ALV-jarin - juuri sen rahan, jota kirjanpidossa seurataan
omalla tilillään.
"""

import argparse
import sys
from datetime import date

from enable_banking_statement import (
    compare,
    describe,
    read_csv_statement,
    to_statement_row,
)

# Sarakkeet, joita Wisen tiliote kantaa ja joiden saapuminen halutaan tietää.
# Järjestys on sama kuin CSV:ssä, jotta raportin voi lukea tiliotteen rinnalla.
WATCHED_COLUMNS = [
    "Date",
    "Amount",
    "Currency",
    "Description",
    "Payment Reference",
    "TransferWise ID",
    "Total fees",
]

# Apuavaimet, jotka to_statement_row palauttaa jatkokäyttöä varten mutta
# jotka eivät ole tiliotteen sarakkeita.
_HELPER_KEYS = {"date", "amount", "raw"}


def account_label(account):
    """Tilin tunniste ihmiselle.

    Jarin nimi ei ole nimikentässä. Wisen jarit tulevat PSD2:sta tyhjällä
    namella, ja se mitä käyttäjä kutsuu jarin nimeksi - "ALV", "Bonuksia" -
    on details-kentässä. Käyttötilillä details on pelkkä valuutta, joten
    name tulee ensin.

    IBAN on account_idin sisällä, ei tilin juuressa, joten juuresta
    lukeminen ei löytäisi sitä koskaan.

    Kaiken puuttuessa jäljelle jää UID: ruma mutta yksikäsitteinen. Tyhjä
    olisi pahempi, koska silloin kaksi tiliä näyttäisi raportissa samalta.
    """
    account = account or {}
    for key in ("name", "details"):
        value = (account.get(key) or "").strip()
        if value:
            return str(value)

    account_id = account.get("account_id") or {}
    iban = account_id.get("iban")
    if iban:
        return f"...{str(iban)[-4:]}"
    other = account_id.get("other") or {}
    if other.get("identification"):
        return f"...{str(other['identification'])[-4:]}"

    return str(account.get("uid") or "tuntematon")


def fetch_all(client, accounts, start, end):
    """Tapahtumat jokaiselta tililtä tiliotteen rivimuodossa.

    Tyhjäkin tili raportoidaan. Tyhjyys on tulos sekin: se erottaa
    "ei tapahtumia" tilanteesta "tiliä ei kysytty".
    """
    results = []
    for account in accounts or []:
        uid = (account or {}).get("uid")
        if not uid:
            continue
        transactions = client.get_transactions(uid, date_from=start, date_to=end) or []
        results.append(
            {
                "account": account,
                "label": account_label(account),
                "rows": [to_statement_row(t) for t in transactions],
            }
        )
    return results


def coverage(rows):
    """Montako riviä täyttää kunkin sarakkeen.

    Lasketaan arvoista eikä avaimista. to_statement_row palauttaa
    Total feesin aina, arvonaan tyhjä merkkijono, koska palkkiolle ei ole
    vastinetta PSD2-aineistossa - avaimista laskettuna palkkio näyttäisi
    saapuvan.
    """
    if not rows:
        return {}

    counts = {}
    for row in rows:
        for key, value in (row or {}).items():
            if key in _HELPER_KEYS:
                continue
            counts.setdefault(key, 0)
            if value not in (None, "", []):
                counts[key] += 1
    return counts


def missing_columns(rows):
    """Sarakkeet, joita yksikään rivi ei täytä."""
    counts = coverage(rows)
    return [c for c in WATCHED_COLUMNS if not counts.get(c)]


def statements_by_currency(directory):
    """Käsin ladatut tiliotteet valuutoittain."""
    import os

    found = {}
    if not directory or not os.path.isdir(directory):
        return found
    for name in sorted(os.listdir(directory)):
        if not name.startswith("statement_") or not name.endswith(".csv"):
            continue
        parts = name.split("_")
        for part in parts:
            if len(part) == 3 and part.isalpha() and part.isupper():
                found.setdefault(part, []).append(os.path.join(directory, name))
                break
    return found


def assign_statements(results, directory):
    """Mikä tiliote kuuluu millekin tilille.

    Valuutta ei riitä tunnisteeksi. Wisessä on useampi EUR-tili - päätili
    ja jarit - ja tiedostonimi kantaa Wisen oman saldotunnuksen, jolla ei
    ole vastinetta PSD2:n UIDissa. Pelkkä valuuttahaku antoi jarille
    päätilin tiliotteen ja raportoi 179 puuttuvaa tapahtumaa, joita ei ole
    olemassa. Väärä hälytys on pahempi kuin puuttuva vertailu: se vie
    tunteja etsimään aukkoa, jota ei ole.

    Tiliote annetaan sille samanvaluuttaiselle tilille, jonka tapahtumiin
    se oikeasti osuu. Aineisto ratkaisee, ei nimi.
    """
    assigned = {}
    by_currency = statements_by_currency(directory)

    for currency, paths in by_currency.items():
        candidates = [
            i for i, entry in enumerate(results)
            if (entry["account"].get("currency") or "").upper() == currency
            and entry["rows"]
        ]
        if not candidates:
            continue
        for path in paths:
            csv_rows = read_csv_statement(path)
            best, best_score = None, 0
            for i in candidates:
                score = compare(results[i]["rows"], csv_rows)["matched"]
                if score > best_score:
                    best, best_score = i, score
            if best is not None and best not in assigned:
                assigned[best] = path
    return assigned


def report(results, directory=None, out=print):
    """Kattavuus ja vertailu tiliotteeseen, tili kerrallaan."""
    assigned = assign_statements(results, directory) if directory else {}

    for index, entry in enumerate(results):
        rows = entry["rows"]
        currency = (entry["account"].get("currency") or "").upper()
        out(f"\n{entry['label']}  ({currency}, {len(rows)} tapahtumaa)")

        if not rows:
            continue

        counts = coverage(rows)
        for column in WATCHED_COLUMNS:
            got = counts.get(column, 0)
            mark = " " if got == len(rows) else ("-" if got == 0 else "~")
            out(f"  {mark} {column:<20} {got}/{len(rows)}")

        if not directory:
            continue
        csv_path = assigned.get(index)
        if not csv_path:
            out("  (ei ladattua tiliotetta vertailuun)")
            continue

        import os

        out(f"  vertailu: {os.path.basename(csv_path)}")
        # describe palauttaa yhden monirivisen merkkijonon. Ilman
        # splitlinesia silmukka kävisi sen merkki kerrallaan.
        text = describe(compare(rows, read_csv_statement(csv_path)))
        for line in text.splitlines():
            out(f"    {line}")


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Nouda tapahtumat Enable Bankingista ja vertaa tiliotteeseen."
    )
    ap.add_argument("--year", default=str(date.today().year))
    ap.add_argument("--no-compare", action="store_true",
                    help="Älä vertaa ladattuihin tiliotteisiin")
    # Tuore lataus ei ole vielä tilikauden hakemistossa, ja juuri tuoreus
    # ratkaisee: eri jakso kuin nouto näyttäisi eron rajauksena.
    ap.add_argument("--bank",
                    help="Nouda vain tietty pankki (esim. wise, holvi); oletuksena kaikki")
    ap.add_argument("--statements", metavar="HAKEMISTO",
                    help="Vertaa tämän hakemiston tiliotteisiin")
    ap.add_argument("--write", action="store_true",
                    help="Päivitä Wisen tiliotteet (ajantasaiset/) rajapinnasta")
    args = ap.parse_args(argv)

    if args.write:
        from enable_banking_wise import SyncError, sync_year

        try:
            sync_year(args.year)
        except SyncError as e:
            raise SystemExit(str(e))
        return 0

    from config import MissingCredential, enable_banking_settings
    from enable_banking_auth import (
        aspsp_name,
        days_left,
        list_sessions,
        load_session,
        normalize_bank,
        usable_accounts,
    )
    from enable_banking_client import EnableBankingClient, EnableBankingError
    from fiscal_year import period_for_label

    if args.bank:
        try:
            bank = normalize_bank(args.bank)
        except ValueError as e:
            raise SystemExit(str(e))
        session = load_session(bank=bank)
        if not session:
            raise SystemExit(
                f"Ei valtuutusta pankille {aspsp_name(bank)}. "
                f"Aja ensin: python3 enable_banking_auth.py --bank {bank}"
            )
        sessions = [(bank, session)]
    else:
        sessions = list_sessions()
        if not sessions:
            raise SystemExit(
                "Ei valtuutusta. Aja ensin: python3 enable_banking_auth.py"
            )

    active_sessions = []
    had_error = False
    for bank, session in sessions:
        label = session.get("aspsp") or aspsp_name(bank)
        if days_left(session) <= 0:
            bank_flag = f" --bank {bank}" if bank != "wise" else ""
            msg = (
                f"Suostumus ({label}) on umpeutunut. "
                f"Aja: python3 enable_banking_auth.py{bank_flag}"
            )
            if args.bank:
                raise SystemExit(msg)
            print(f"Varoitus: {msg}", file=sys.stderr)
            had_error = True
            continue
        active_sessions.append((bank, label, session))

    try:
        settings = enable_banking_settings()
    except MissingCredential as e:
        raise SystemExit(str(e))

    period = period_for_label(args.year)
    end = min(period.end, date.today())

    bank_results = []
    if active_sessions:
        with EnableBankingClient(
            settings["application_id"], settings["private_key_pem"]
        ) as client:
            for bank, label, session in active_sessions:
                try:
                    results = fetch_all(
                        client, usable_accounts(session), period.start, end
                    )
                    bank_results.append((bank, label, results))
                except EnableBankingError as e:
                    if args.bank:
                        raise SystemExit(f"Enable Banking -virhe ({label}): {e}")
                    print(f"Varoitus ({label}): {e}", file=sys.stderr)
                    had_error = True

    print(f"Tilikausi {args.year}: {period.start} - {end}")
    for bank, label, results in bank_results:
        directory = None
        if not args.no_compare:
            if args.statements and (args.bank or bank == "wise"):
                directory = args.statements
            elif bank == "wise":
                from wise_sync import statement_dir

                directory = statement_dir(args.year)
        if len(sessions) > 1 or bank != "wise":
            print(f"\n[{label}]")
        report(results, directory)
    return 1 if had_error else 0


if __name__ == "__main__":
    sys.exit(main())
