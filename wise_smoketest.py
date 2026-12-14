"""Wise-rajapinnan ensimmäinen oikea kutsu - ja skeeman tarkistus.

Skripti on VAIN LUKEVA: se hakee profiilit, saldot ja yhden tiliotteen.
Se ei luo eikä muuta mitään. Lukuoikeuksin luodulla tunnuksella se ei
edes voisi.

Varsinainen tarkoitus ei ole "toimiiko yhteys" vaan "pitävätkö oletuksemme
paikkansa". Tähän asti tiliotteet on noudettu käsin Wisen selainkäyttö-
liittymästä, ja wise_client on kirjoitettu dokumentaation perusteella
näkemättä yhtäkään oikeaa vastausta. Julkaistu skeema on sopimus, ei
todiste.

Erityisen tarkistuksen arvoista on tiliotteen rivien muoto, koska
rebuild_accounting lukee juuri niitä kenttiä käsin viedyistä CSV-
tiedostoista: Date, Amount, Description, TransferWise ID, Payment
Reference ja Total fees. Jos rajapinnan JSON nimeää ne toisin - ja se
nimeää - se on tiedettävä ennen kuin noutoa käytetään kirjanpitoon.

Käyttö:
    python wise_smoketest.py
    python wise_smoketest.py --days 30     # kuinka pitkä jakso tiliotteesta
    python wise_smoketest.py --raw         # tulosta koko JSON
"""

import argparse
import datetime
import json
import os
import sys

# wise_client olettaa nämä. Puuttuva kenttä näkyy tässä listassa eikä
# vasta siinä, että arvo on hiljaa None.
EXPECTED_PROFILE_FIELDS = ("id", "type")
EXPECTED_BALANCE_FIELDS = ("id", "currency", "amount")

# Nämä rebuild_accounting lukee käsin viedystä CSV:stä. Rajapinnan JSON
# ei käytä samoja nimiä, joten vastaavuus on löydettävä ennen kuin
# noudettua aineistoa voi käyttää kirjanpitoon.
CSV_FIELDS_THE_REBUILD_READS = (
    "Date",
    "Amount",
    "Description",
    "TransferWise ID",
    "Payment Reference",
    "Total fees",
)


def _mark(ok):
    return "OK " if ok else "XX "


def check_keys(label, actual, expected):
    """Vertaa saatuja avaimia odotettuihin ja palauttaa puuttuvat."""
    actual_keys = set(actual or ())
    missing = [f for f in expected if f not in actual_keys]
    extra = sorted(actual_keys - set(expected))

    print(f"\n{label}")
    for field in expected:
        print(f"   {_mark(field in actual_keys)} {field}")
    if extra:
        print(f"   .. dokumentoimattomia kenttiä: {', '.join(extra[:14])}")
    return missing


def main(argv=None):
    ap = argparse.ArgumentParser(description="Wise-rajapinnan savutesti (vain luku).")
    ap.add_argument("--days", type=int, default=30, help="tiliotteen jakson pituus")
    ap.add_argument("--raw", action="store_true", help="tulosta koko JSON-vastaus")
    args = ap.parse_args(argv)

    from config import (
        MissingCredential,
        get_secret,
        load_dotenv,
        redact,
        storage_warnings,
    )
    from wise_client import ScaRequired, WiseAuthError, WiseClient, WiseError

    load_dotenv()
    for warning in storage_warnings(load=False):
        print(f"HUOM  {warning}\n")

    try:
        token = get_secret("WISE_API_TOKEN")
    except MissingCredential as e:
        raise SystemExit(f"{e}")
    profile_id = get_secret("WISE_PROFILE_ID", required=False) or None

    # Tiliote vaatii vahvan tunnistautumisen myös lukuoikeuksin, joten
    # yksityisavain otetaan käyttöön jos se on määritetty.
    key_path = get_secret("WISE_PRIVATE_KEY_PATH", required=False) or ""
    signer = None
    if key_path and os.path.exists(os.path.expanduser(key_path)):
        from wise_payments import make_signer

        signer = make_signer(os.path.expanduser(key_path))

    print(f"tunnus     : {redact(token)}")
    print(f"profile_id : {profile_id or '(haetaan rajapinnasta)'}")
    print(f"SCA-avain  : {key_path if signer else '(ei käytössä)'}")

    with WiseClient(token=token, profile_id=profile_id, signer=signer) as client:
        # --- 1. Profiilit ------------------------------------------------
        print("\n1. GET /v1/profiles")
        try:
            profiles = client.get_profiles()
        except WiseAuthError as e:
            raise SystemExit(f"   tunnistautuminen epäonnistui:\n   {e}")
        except WiseError as e:
            raise SystemExit(f"   virhe: {e}")

        print(f"   OK  {len(profiles)} profiilia")
        for p in profiles:
            print(f"       {p.get('id')}  {p.get('type')}")

        missing = check_keys("   profiili", (profiles[0] or {}).keys(), EXPECTED_PROFILE_FIELDS)

        try:
            pid = client.get_business_profile_id()
            print(f"\n   business-profiili: {pid}")
        except WiseError as e:
            print(f"\n   XX  {e}")
            missing.append("business-profiili")
            return 1

        # --- 2. Saldot ---------------------------------------------------
        print(f"\n2. GET /v4/profiles/{pid}/balances?types=STANDARD")
        try:
            balances = client.get_balances(profile_id=pid)
        except WiseError as e:
            raise SystemExit(f"   virhe: {e}")

        print(f"   OK  {len(balances)} saldoa")
        for b in balances:
            amount = (b.get("amount") or {}).get("value")
            print(f"       {b.get('id')}  {b.get('currency'):<4} {amount}")

        if not balances:
            print("\n   Ei saldoja - tiliotetta ei voi tarkistaa.")
            return 1
        missing += check_keys("   saldo", balances[0].keys(), EXPECTED_BALANCE_FIELDS)

        # --- 3. Tiliote --------------------------------------------------
        balance = balances[0]
        end = datetime.date.today()
        start = end - datetime.timedelta(days=args.days)
        print(
            f"\n3. GET /v1/profiles/{pid}/balance-statements/{balance.get('id')}"
            f"/statement.json  ({start} - {end}, {balance.get('currency')})"
        )
        try:
            statement = client.get_statement(
                balance_id=balance.get("id"),
                currency=balance.get("currency"),
                interval_start=start,
                interval_end=end,
                profile_id=pid,
            )
        except ScaRequired as e:
            print(f"   XX  {e}")
            print(
                "\n   Tunnus ja allekirjoitus eivät ole syy: profiilit ja saldot\n"
                "   tulivat yllä ongelmitta, ja allekirjoitus on todennettavissa\n"
                "   paikallisesti rekisteröityä julkista avainta vasten.\n\n"
                "   Wisen oma ohje rajaa tiliotteiden ja maksamisen rajapintakäytön\n"
                "   maihin US, Kanada, Australia, Uusi-Seelanti, Singapore ja\n"
                "   Malesia. Suomi ei ole listalla. Jos avain on rekisteröity ja\n"
                "   allekirjoitus silti hylätään, kyse on tästä rajauksesta eikä\n"
                "   mistään, mitä koodissa voi korjata - käyttöoikeus on pyydettävä\n"
                "   Wisen tuesta.\n"
            )
            return 1
        except WiseError as e:
            print(f"   XX  virhe: {e}")
            return 1

        transactions = statement.get("transactions") or []
        print(f"   OK  {len(transactions)} tapahtumaa")
        if args.raw:
            print(json.dumps(statement, indent=2, ensure_ascii=False)[:4000])

        # --- 4. Vastaavatko rivit sitä, mitä kirjanpito lukee? ------------
        print("\n4. Tiliotteen rivin kentät")
        if not transactions:
            print("   ..  jaksolla ei ole tapahtumia; kokeile pidempää --days")
        else:
            first = transactions[0]
            print(f"   rajapinnan kentät: {', '.join(sorted(first.keys()))}")
            print("\n   Mitä rebuild_accounting lukee käsin viedystä CSV:stä:")
            for field in CSV_FIELDS_THE_REBUILD_READS:
                print(f"       {field}")
            print(
                "\n   Nämä eivät ole samat nimet. Vastaavuus on kirjoitettava\n"
                "   wise_syncin muunnokseen, ja se on nyt nähtävissä oikeasta\n"
                "   vastauksesta eikä arvattava dokumentaatiosta."
            )

        print("\n" + "=" * 60)
        if missing:
            print("Skeema EROAA oletuksista. Puuttuvat kentät:")
            for f in dict.fromkeys(missing):
                print(f"   - {f}")
            print("\nKorjaa wise_client.py näiden mukaan ennen kuin luotat tuloksiin.")
            return 1
        print("Skeema vastaa oletuksia profiilien ja saldojen osalta.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
