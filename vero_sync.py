"""Verotilin tapahtumat Verohallinnolta ja vertailu kirjanpitoon.

    python vero_sync.py --year 2026 --csv "Tapahtumat 1234567-1.csv"
    python vero_sync.py --year 2026            # Vero API (varmenne .env:ssä)
    python vero_sync.py --balance               # saldoerittely (API)

API:n asetukset .env:ssä: VERO_ENV (sandbox|test|verification|production),
VERO_BASE_URL (verifiointiosoite hyväksymistestauksessa),
VERO_SOFTWARE_KEY, VERO_CERT_PATH, VERO_KEY_PATH, sandboxissa VERO_SANDBOX_KEY.
"""

import argparse
import csv
import json
import os
import sys
from datetime import date


def _client():
    from config import get_secret, load_dotenv
    from vero_client import VeroClient

    load_dotenv()
    env = get_secret("VERO_ENV", required=False, default="production")
    cert = None
    if env != "sandbox":
        cert = tuple(os.path.expanduser(get_secret(v)) for v in ("VERO_CERT_PATH", "VERO_KEY_PATH"))
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "rebuild_config.json"), encoding="utf-8") as f:
        business_id = json.load(f).get("business_id")
    return VeroClient(
        business_id,
        software_key=get_secret("VERO_SOFTWARE_KEY", required=env != "sandbox"),
        environment=env,
        cert=cert,
        sandbox_key=get_secret("VERO_SANDBOX_KEY", required=env == "sandbox"),
        # Hyväksymistestauksen verifiointiosoite (API-portaali, "URL Integration
        # verification") tai muu poikkeava osoite.
        base_url=get_secret("VERO_BASE_URL", required=False),
    )


def _verify(year):
    """Hyväksymistestaus: jokainen skenaario vaatii yhden onnistuneen kutsun.

    Paina API-portaalissa ensin "Aloita testaus" kunkin rajapinnan
    skenaariossa, aja tämä ja päivitä sivu.
    """
    import os as _os

    from vero_client import VeroError

    _os.environ["VERO_ENV"] = "verification"
    today = date.today()
    calls = [
        ("GetBalanceSpecification", lambda c: c.get_balance_specification()),
        ("GetTransactions", lambda c: c.get_transactions(date(year, 1, 1), today, tax_types=["VAT"])),
        ("GetVATPeriods", lambda c: c.get_vat_periods(year)),
    ]
    failed = 0
    with _client() as c:
        for name, call in calls:
            try:
                result = call(c)
                size = len(result) if isinstance(result, list) else len(result or {})
                print(f"  OK    {name} ({size} kohdetta)")
            except VeroError as e:
                failed += 1
                print(f"  VIRHE {name}: {e}")
    print("\nPäivitä API-portaalin skenaariosivut ja lopeta testaus." if not failed else "")
    return 1 if failed else 0


# API-portaalin skenaarion "Kelvollinen henkilötunnus" testihenkilö.
VERIFY_HETU = "150261-7828"
VERIFY_INCOME_TYPES = ["000024"]  # Palkkaa


def _verify_withholding():
    """Verokorttikyselyn hyväksymistestaus (GetWithholdingPercentage).

    Yksi kutsu kattaa kaikki kolme skenaariota: maksupäivä huomenna,
    portaalin testihenkilötunnus ja tarkistetut kentät. Paina ensin
    "Aloita testaus" jokaisessa kolmessa skenaariossa.
    """
    from datetime import timedelta

    from vero_client import VeroError

    os.environ["VERO_ENV"] = "verification"
    with _client() as c:
        try:
            rows = c.get_withholding_percentage(
                date.today() + timedelta(days=1), VERIFY_HETU, VERIFY_INCOME_TYPES
            )
        except VeroError as e:
            print(f"  VIRHE GetWithholdingPercentage: {e}")
            return 1
    print(f"  OK    GetWithholdingPercentage ({len(rows)} riviä)")
    for r in rows:
        print("        " + json.dumps(r, ensure_ascii=False))
    print("\nPäivitä API-portaalin skenaariosivut ja lopeta testaus.")
    return 0


def _vat_periods(year):
    from vero_client import VAT_FREQUENCIES

    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "rebuild_config.json"), encoding="utf-8") as f:
        configured = json.load(f).get("alv_kausi")
    with _client() as c:
        periods = c.get_vat_periods(year)
        if not periods:
            # Vuosikauden kausi ilmestyy vasta myöhemmin; edellinen vuosi kertoo rekisteröinnin.
            print(f"Vuodelle {year} ei vielä verokausia, edellinen vuosi:")
            periods = c.get_vat_periods(year - 1)
    for p in periods:
        print(f"  {p.get('Period')}  {p.get('Frequency')}  {p.get('Status')}  erä {p.get('DueDate')}")
    registered = {VAT_FREQUENCIES.get(p.get("Frequency")) for p in periods} - {None}
    if registered and configured not in registered:
        print(f"\nHUOM: rekisteröity kausi {', '.join(sorted(registered))}, asetuksissa alv_kausi={configured}")
        return 1
    print(f"\nalv_kausi={configured} vastaa Verohallinnon tietoja." if registered else "\nEi verokausia.")
    return 0


# --- Etusivun Verot-paneeli ---------------------------------------------------
#
# Sovellus hakee tilan taustalla käynnistyksessä (kerran 6 tunnissa) ja
# w-näppäimellä. Tulos talletetaan, jotta paneeli näyttää viimeksi nähdyn
# tilan heti eikä verkkokutsu viivytä käynnistystä.

STATUS_AFTER_SECONDS = 6 * 3600


def _status_path():
    config_home = os.environ.get("XDG_CONFIG_HOME") or "~/.config"
    return os.path.join(os.path.expanduser(config_home), "kirjanpito", "vero_tila.json")


def api_configured() -> bool:
    """Onko Vero API -avain ja varmenne asetettu (.env)."""
    from config import get_secret, load_dotenv

    load_dotenv()
    if not get_secret("VERO_SOFTWARE_KEY", required=False):
        return False
    paths = [get_secret(v, required=False) for v in ("VERO_CERT_PATH", "VERO_KEY_PATH")]
    return all(p and os.path.exists(os.path.expanduser(p)) for p in paths)


def _amount(item) -> float:
    for key in ("CalculatedBalance", "CurrentBalance", "Amount", "TotalAmount", "RemainingAmount", "OpenAmount"):
        if isinstance(item, dict) and item.get(key) not in (None, ""):
            try:
                return float(item[key])
            except (TypeError, ValueError):
                pass
    return 0.0


def fetch_status(year: int, root: str, client=None) -> dict:
    """Saldoerittely ja verotilin veloitukset vs. pääkirja, talletettavassa muodossa."""
    from datetime import datetime

    from vero_tax_account import from_api, reconcile

    own = client is None
    c = client or _client()
    try:
        balance = c.get_balance_specification() or {}
        events = from_api(c.get_transactions(date(year, 1, 1), date(year, 12, 31)))
    finally:
        if own:
            c.close()
    ledger_path = os.path.join(root, str(year), "päiväkirja_cleaned.csv")
    with open(ledger_path, encoding="utf-8") as f:
        ledger = list(csv.DictReader(f, delimiter=";"))
    r = reconcile(events, ledger, year, opening_covers_earlier=False)
    upcoming = [
        {
            "tax_type": str(i.get("TaxType") or ""),
            "due": str(i.get("DueDate") or "")[:10],
            **({"period": str(i["Period"])[:10]} if i.get("Period") else {}),
            "amount": _amount(i),
        }
        for i in (balance.get("UpcomingTaxes") or []) + (balance.get("TaxesIncluded") or [])
        if isinstance(i, dict)
    ]
    return {
        "year": year,
        "fetched": datetime.now().isoformat(timespec="seconds"),
        "total_debt": float(balance.get("TotalDebt") or 0),
        "due_on_forecast": float(balance.get("TotalDueOnForecastDate") or 0),
        "unused_payments": float(balance.get("GeneralReferencePayments") or 0)
        + float(balance.get("SelfAssessedTaxPayments") or 0),
        "upcoming": upcoming,
        "charges": float(r["total"]),
        "booked": float(r["booked"]),
        "missing": float(r["missing"]),
    }


def save_status(status: dict, path=None) -> None:
    from paths import atomic_write

    target = path or _status_path()
    os.makedirs(os.path.dirname(target), exist_ok=True)
    atomic_write(target, json.dumps(status, ensure_ascii=False))


def load_status(path=None) -> dict | None:
    try:
        with open(path or _status_path(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def status_age_seconds(status: dict | None, now=None) -> float | None:
    from datetime import datetime

    try:
        fetched = datetime.fromisoformat(status["fetched"])
    except (TypeError, KeyError, ValueError):
        return None
    return ((now or datetime.now()) - fetched).total_seconds()


def main(argv=None):
    from paths import project_root
    from vero_tax_account import from_api, read_omavero_csv, reconcile

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--year", type=int, default=date.today().year)
    ap.add_argument("--csv", help="OmaVeron tapahtumahaun CSV-vienti API:n sijaan")
    ap.add_argument("--balance", action="store_true", help="Näytä saldoerittely (API)")
    ap.add_argument("--vat-periods", action="store_true", help="ALV-verokaudet vs. alv_kausi")
    ap.add_argument(
        "--verify", action="store_true",
        help="API-portaalin hyväksymistestaus: yksi kutsu kuhunkin rajapintaan verifiointiosoitteeseen",
    )
    ap.add_argument(
        "--verify-verokortti", action="store_true",
        help="Verokorttikyselyn (GetWithholdingPercentage) hyväksymistestaus",
    )
    args = ap.parse_args(argv)

    if args.verify_verokortti:
        return _verify_withholding()
    if args.verify:
        return _verify(args.year)
    if args.vat_periods:
        return _vat_periods(args.year)

    if args.balance:
        with _client() as c:
            print(json.dumps(c.get_balance_specification(), indent=2, ensure_ascii=False))
        return 0

    if args.csv:
        with open(args.csv, "rb") as f:
            events = read_omavero_csv(f.read())
    else:
        with _client() as c:
            events = from_api(c.get_transactions(date(args.year, 1, 1), date(args.year, 12, 31)))

    ledger_path = os.path.join(project_root(), str(args.year), "päiväkirja_cleaned.csv")
    with open(ledger_path, encoding="utf-8") as f:
        ledger = list(csv.DictReader(f, delimiter=";"))
    r = reconcile(events, ledger, args.year, opening_covers_earlier=bool(args.csv))

    print(f"Verotilin veloitukset {args.year} (kirjauspäivän mukaan):")
    for account, amount in sorted(r["charges"].items()):
        print(f"  {amount:>10.2f}  {account}")
    print(f"  {r['total']:>10.2f}  yhteensä")
    print(f"- {r['covered_by_opening']:>8.2f}  edellisen kauden, jo avaavassa saldossa")
    print(f"- {r['booked']:>8.2f}  kirjattu tilille 2920")
    if not args.csv:
        print("  (API ei palauta tulorekisterin veloituksia; ne näkyvät vain --csv-viennissä)")
    status = "kirjanpito ajan tasalla" if abs(r["missing"]) < 1 else "PUUTTUU kirjanpidosta"
    print(f"= {r['missing']:>8.2f}  {status}")
    return 0 if abs(r["missing"]) < 1 else 1


if __name__ == "__main__":
    sys.exit(main())
