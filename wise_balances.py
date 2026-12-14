"""Wise-saldojen automaattinen seuranta.

Tiliotetta ei saa rajapinnasta suomalaisella yritystilillä - tiliotteet ja
maksaminen on rajattu osaan maista, ks. wise_watch.py. Saldot saa: ne eivät
vaadi vahvaa tunnistautumista, vaan pelkkä API-tunnus riittää. Tämä moduuli
tekee niistä aikasarjan, jotta saldo on tiedossa myös niiltä päiviltä joina
tiliotetta ei satuttu lataamaan.

Kaksi asiaa, jotka eivät ole ilmeisiä:

Saldoja on kahta lajia. `types=STANDARD` palauttaa vain käyttötilit, ja
juuri se oli aiemmin ainoa haettu laji. Jarit (`SAVINGS`) jäivät kokonaan
pois, vaikka ALV-jarissa on oikeaa rahaa - sama raha, joka kirjanpidossa
istuu omalla tilillään. Puuttuminen ei näkynyt virheenä vaan liian pienenä
yhteissaldona, mikä on pahempi vika kuin kaatuminen.

Rivi kirjoitetaan vain muutoksesta. Sovellus käynnistetään monta kertaa
päivässä, ja jokaisen käynnistyksen tallentaminen tekisi taulusta lokin
jossa sama luku toistuu satoja kertoja. Siksi rivillä on kaksi aikaa:
`changed_at` kertoo milloin saldo muuttui tähän lukuun, `seen_at` milloin
se viimeksi varmistettiin rajapinnasta. Käyttöliittymä tarvitsee
jälkimmäistä, jotta vanha luku ei näytä tuoreelta.
"""

import argparse
import sqlite3
import sys
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from paths import db_path

SCHEMA = """
CREATE TABLE IF NOT EXISTS wise_balances (
    balance_id   INTEGER NOT NULL,
    changed_at   TEXT NOT NULL,
    seen_at      TEXT NOT NULL,
    currency     TEXT NOT NULL,
    amount       TEXT NOT NULL,
    balance_type TEXT,
    name         TEXT,
    PRIMARY KEY (balance_id, changed_at)
)
"""


def _connect(path=None):
    conn = sqlite3.connect(path or db_path())
    conn.row_factory = sqlite3.Row
    conn.execute(SCHEMA)
    return conn


def _amount(balance):
    """Saldon määrä Decimalina, tai None jos sitä ei ole.

    Decimal(str(...)) eikä Decimal(float): rajapinta antaa JSON-liukuluvun,
    ja 266.59 ei ole esitettävissä binäärisenä tarkasti.
    """
    block = balance.get("amount")
    value = block.get("value") if isinstance(block, dict) else None
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def snapshot_rows(balances, fetched_at=None):
    """Rajapinnan saldot tallennettavaan muotoon.

    Puutteellinen saldo ohitetaan eikä arvata: väärä luku kirjanpidon
    vieressä on harhaanjohtavampi kuin puuttuva.
    """
    fetched_at = fetched_at or datetime.now(UTC)
    rows = []
    for b in balances or []:
        if not isinstance(b, dict):
            continue
        balance_id = b.get("id")
        amount = _amount(b)
        if balance_id is None or amount is None:
            continue
        block = b.get("amount") if isinstance(b.get("amount"), dict) else {}
        rows.append(
            {
                "balance_id": balance_id,
                "currency": (b.get("currency") or block.get("currency") or "").upper(),
                "amount": amount,
                "balance_type": b.get("type"),
                "name": b.get("name"),
                "fetched_at": fetched_at,
            }
        )
    return rows


def save_snapshot(balances, path=None, fetched_at=None):
    """Tallentaa muuttuneet saldot. Palauttaa kirjoitettujen rivien määrän."""
    fetched_at = fetched_at or datetime.now(UTC)
    stamp = fetched_at.isoformat()
    written = 0

    with _connect(path) as conn:
        for row in snapshot_rows(balances, fetched_at):
            prior = conn.execute(
                "SELECT changed_at, amount FROM wise_balances "
                "WHERE balance_id = ? ORDER BY changed_at DESC LIMIT 1",
                (row["balance_id"],),
            ).fetchone()

            if prior and Decimal(prior["amount"]) == row["amount"]:
                conn.execute(
                    "UPDATE wise_balances SET seen_at = ? "
                    "WHERE balance_id = ? AND changed_at = ?",
                    (stamp, row["balance_id"], prior["changed_at"]),
                )
                continue

            conn.execute(
                "INSERT OR REPLACE INTO wise_balances "
                "(balance_id, changed_at, seen_at, currency, amount, "
                " balance_type, name) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    row["balance_id"],
                    stamp,
                    stamp,
                    row["currency"],
                    str(row["amount"]),
                    row["balance_type"],
                    row["name"],
                ),
            )
            written += 1

    return written


def _row(r):
    return {
        "balance_id": r["balance_id"],
        "changed_at": r["changed_at"],
        "seen_at": r["seen_at"],
        "currency": r["currency"],
        "amount": Decimal(r["amount"]),
        "balance_type": r["balance_type"],
        "name": r["name"],
    }


def latest(path=None):
    """Tuorein rivi saldoa kohden."""
    with _connect(path) as conn:
        rows = conn.execute(
            "SELECT b.* FROM wise_balances b JOIN ("
            "  SELECT balance_id, MAX(changed_at) AS changed_at"
            "  FROM wise_balances GROUP BY balance_id"
            ") m ON m.balance_id = b.balance_id AND m.changed_at = b.changed_at"
            " ORDER BY b.currency, b.balance_type, b.balance_id"
        ).fetchall()
    return [_row(r) for r in rows]


def history(path=None, balance_id=None):
    """Saldon muutokset aikajärjestyksessä."""
    sql = "SELECT * FROM wise_balances"
    params = ()
    if balance_id is not None:
        sql += " WHERE balance_id = ?"
        params = (balance_id,)
    sql += " ORDER BY changed_at"
    with _connect(path) as conn:
        return [_row(r) for r in conn.execute(sql, params).fetchall()]


def total(path=None, currency="EUR"):
    """Yhteissaldo valuutassa: käyttötilit ja jarit yhteensä.

    Muita valuuttoja ei muunneta tässä. Kurssin valinta on kirjanpidollinen
    päätös ja kuuluu exchange.py:hyn, ei saldonäyttöön.
    """
    want = (currency or "").upper()
    return sum(
        (r["amount"] for r in latest(path) if r["currency"] == want),
        Decimal(0),
    )


def summary(path=None, now=None, currency="EUR"):
    """Yhden rivin yhteenveto käyttöliittymään.

    Lukuun kuuluu aina sen ikä. Ilman ikää vanha saldo näyttää tuoreelta,
    ja juuri sitä varten tämä rivi on olemassa - jos verkko oli poikki,
    näytöllä on eilinen luku eikä käyttäjä tiedä sitä.
    """
    rows = latest(path)
    if not rows:
        return "Wise: ei saldotietoa"

    now = now or datetime.now(UTC)
    seen = max(r["seen_at"] for r in rows)
    when = "tänään" if seen[:10] == now.date().isoformat() else seen[:10]
    return f"Wise {total(path, currency)} {currency} · {when}"


def refresh(path=None, now=None):
    """Noutaa saldot ja tallentaa ne. Palauttaa (onnistui, viesti).

    Missing credentials and Wise API failures return a failure message.
    Internal client errors and persistence errors propagate.
    """
    import config
    import wise_client

    try:
        settings = config.wise_settings()
    except config.MissingCredential as e:
        return False, str(e)

    try:
        with wise_client.WiseClient(
            settings["token"], profile_id=settings["profile_id"]
        ) as client:
            if not client.profile_id:
                client.profile_id = client.get_business_profile_id()
            balances = client.get_all_balances()
    except wise_client.WiseError as e:
        return False, str(e)

    written = save_snapshot(balances, path, fetched_at=now)
    return True, f"{written} muuttunutta saldoa"


def fetch_and_save(client, path=None, fetched_at=None):
    """Noutaa kaikki saldot ja tallentaa muuttuneet."""
    balances = client.get_all_balances()
    written = save_snapshot(balances, path, fetched_at)
    return balances, written


def main(argv=None):
    ap = argparse.ArgumentParser(description="Nouda ja tallenna Wise-saldot.")
    ap.add_argument("--history", type=int, metavar="SALDO_ID",
                    help="Näytä saldon muutoshistoria, älä nouda")
    ap.add_argument("--offline", action="store_true",
                    help="Näytä viimeksi tallennetut saldot, älä nouda")
    args = ap.parse_args(argv)

    if args.history:
        for r in history(balance_id=args.history):
            print(f"{r['changed_at'][:19]}  {r['amount']:>12} {r['currency']}")
        return 0

    if not args.offline:
        from config import MissingCredential, wise_settings
        from wise_client import WiseClient, WiseError

        try:
            settings = wise_settings()
        except MissingCredential as e:
            raise SystemExit(str(e))

        try:
            with WiseClient(
                settings["token"], profile_id=settings["profile_id"]
            ) as client:
                if not client.profile_id:
                    client.profile_id = client.get_business_profile_id()
                _, written = fetch_and_save(client)
        except WiseError as e:
            raise SystemExit(f"Wise-virhe: {e}")

        print(f"{written} muuttunutta saldoa tallennettu")

    for r in latest():
        label = r["name"] or ("jar" if r["balance_type"] == "SAVINGS" else "")
        age = "" if r["seen_at"] == r["changed_at"] else f"  (muuttui {r['changed_at'][:10]})"
        print(f"{r['amount']:>12} {r['currency']}  {label:<10}{age}")

    print(f"{'':>12} ---")
    print(f"{total():>12} EUR  yhteensä")
    return 0


if __name__ == "__main__":
    sys.exit(main())
