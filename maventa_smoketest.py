"""Maventa-rajapinnan ensimmäinen oikea kutsu - ja skeeman tarkistus.

Skripti on VAIN LUKEVA: se hakee tokenin, listaa saapuneet laskut ja lukee
yhden laskun metatiedot. Se ei lähetä laskuja eikä muuta mitään.

Varsinainen tarkoitus ei ole "toimiiko yhteys" vaan "pitävätkö oletuksemme
paikkansa". Kenttien nimet on johdettu swagger-määrittelystä eikä niitä ole
nähty oikeassa vastauksessa; julkaistu skeema on sopimus, ei todiste. Siksi
skripti vertaa saatua vastausta siihen, mitä maventa_client olettaa, ja
kertoo erot nimeltä.

Käyttö:
    cp .env.example .env        # täytä MAVENTA_CLIENT_ID / _SECRET / _VENDOR_API_KEY
    python maventa_smoketest.py
    python maventa_smoketest.py --stage      # testiympäristöä vasten
    python maventa_smoketest.py --raw        # tulosta koko JSON
"""

import argparse
import json
import sys

# maventa_client olettaa nämä. Jos jokin puuttuu oikeasta vastauksesta, se
# näkyy tässä listassa eikä vasta siinä, että kenttä on hiljaa None.
EXPECTED_INVOICE_FIELDS = (
    "id",
    "number",
    "reference",
    "status",
    "direction",
    "date",
    "date_due",
    "sum",
    "sum_tax",
    "currency",
    "received_at",
    "sender",
    "files",
)
EXPECTED_SENDER_FIELDS = ("name", "bid", "eia", "country")
EXPECTED_FILE_FIELDS = ("id", "filename", "mimetype", "type")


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
        print(f"   .. dokumentoimattomia kenttiä: {', '.join(extra[:12])}")
    return missing


def main(argv=None):
    ap = argparse.ArgumentParser(description="Maventa-rajapinnan savutesti (vain luku).")
    ap.add_argument("--stage", action="store_true", help="käytä testiympäristöä")
    ap.add_argument("--raw", action="store_true", help="tulosta koko JSON-vastaus")
    ap.add_argument("--limit", type=int, default=5, help="montako laskua listataan")
    args = ap.parse_args(argv)

    from config import (
        MissingCredential,
        get_secret,
        load_dotenv,
        redact,
        secret_storage_warnings,
    )
    from maventa_client import (
        PRODUCTION_BASE_URL,
        STAGE_BASE_URL,
        MaventaAuthError,
        MaventaClient,
        MaventaError,
        invoice_from_metadata,
        sender_name,
    )

    load_dotenv()

    # Maventan integraatiosopimuksen kohta 5 koskee tunnusten säilytystä.
    # Tarkistus on ennen tunnusten lukua, jotta huomautus näkyy silloinkin
    # kun jokin avain vielä puuttuu. Se ei estä ajoa.
    for warning in secret_storage_warnings():
        print(f"HUOM  {warning}\n")

    try:
        client_id = get_secret("MAVENTA_CLIENT_ID")
        client_secret = get_secret("MAVENTA_CLIENT_SECRET")
        vendor_api_key = get_secret("MAVENTA_VENDOR_API_KEY")
    except MissingCredential as e:
        raise SystemExit(f"{e}")

    base_url = STAGE_BASE_URL if args.stage else (
        get_secret("MAVENTA_BASE_URL", required=False) or PRODUCTION_BASE_URL
    )

    print(f"ympäristö     : {base_url}")
    print(f"client_id     : {redact(client_id)}")
    print(f"client_secret : {redact(client_secret)}")
    print(f"vendor_api_key: {redact(vendor_api_key)}")

    with MaventaClient(
        client_id=client_id,
        client_secret=client_secret,
        vendor_api_key=vendor_api_key,
        base_url=base_url,
    ) as client:
        # --- 1. Token ---------------------------------------------------
        print("\n1. POST /oauth2/token")
        try:
            token = client.get_token()
        except MaventaAuthError as e:
            raise SystemExit(f"   tunnistautuminen epäonnistui:\n   {e}")
        except MaventaError as e:
            raise SystemExit(f"   virhe: {e}")
        print(f"   OK  token saatu ({redact(token)})")

        # --- 2. Saapuneet laskut ---------------------------------------
        print("\n2. GET /v1/invoices?direction=RECEIVED")
        try:
            invoices = client.list_incoming_invoices(limit=args.limit)
        except MaventaError as e:
            raise SystemExit(f"   virhe: {e}")
        print(f"   OK  {len(invoices)} laskua")
        if not invoices:
            print("\n   Ei laskuja - skeemaa ei voi tarkistaa. Kokeile ilman --stage,")
            print("   jos tuotantotilillä on saapuneita laskuja.")
            return 0

        for inv in invoices[:args.limit]:
            print(
                f"       {inv.get('number') or '(ei numeroa)':<18}"
                f" {sender_name(inv) or '(ei lähettäjää)':<28}"
                f" {inv.get('date_due') or ''}"
            )

        # --- 3. Skeeman tarkistus --------------------------------------
        first = invoices[0]
        if args.raw:
            print("\nkoko JSON:")
            print(json.dumps(first, indent=2, ensure_ascii=False)[:4000])

        print("\n3. Vastaavatko kentät oletuksiamme?")
        missing = check_keys("   lasku", first.keys(), EXPECTED_INVOICE_FIELDS)

        sender = first.get("sender")
        if isinstance(sender, dict):
            missing += check_keys("   sender", sender.keys(), EXPECTED_SENDER_FIELDS)
        else:
            print(f"\n   sender\n   XX  ei ole olio vaan {type(sender).__name__}")
            missing.append("sender")

        files = first.get("files") or []
        if files and isinstance(files[0], dict):
            missing += check_keys("   files[0]", files[0].keys(), EXPECTED_FILE_FIELDS)
        else:
            print("\n   files\n   ..  laskulla ei ole liitetiedostoja")

        # --- 4. Rakentuuko lasku metatiedoista? -------------------------
        print("\n4. invoice_from_metadata()")
        built = invoice_from_metadata(first)
        for field in ("supplier_name", "supplier_y_tunnus", "invoice_number",
                      "reference_number", "invoice_date", "due_date",
                      "total_amount", "currency"):
            value = getattr(built, field)
            print(f"   {_mark(value not in (None, ''))} {field:<18} {value}")

        print("\n" + "=" * 60)
        if missing:
            print("Skeema EROAA oletuksista. Puuttuvat kentät:")
            for f in dict.fromkeys(missing):
                print(f"   - {f}")
            print("\nKorjaa maventa_client.py näiden mukaan ennen kuin luotat tuloksiin.")
            return 1
        print("Skeema vastaa oletuksia. maventa_client on ajan tasalla.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
