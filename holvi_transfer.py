"""Holvi -> Wise -siirron turvallinen summa.

Holvi Flexissä (0 €/kk) jokainen lähtevä SEPA-siirto maksaa, ja maksu
veloitetaan siirron päälle. Koko saldon siirtäminen jättäisi tilin miinukselle,
joten siirrettävä enimmäismäärä on saldo miinus maksu miinus varalle jätetty
summa.

Siirtoa ei tehdä tästä: Enable Bankingin sovellus on rekisteröity vain
tilitietojen lukuun (AIS), ja maksun vahvistus vaatii joka tapauksessa
vahvan tunnistautumisen Holvin sovelluksessa. Moduuli laskee summan ja
näyttää Wisen vastaanottajatiedot, jotka liitetään Holvin maksulomakkeelle.

Maksu 0,25 € on kolmannen osapuolen sivulta, ei Holvin omasta hinnastosta.
Tarkista se ensimmäisestä oikeasta siirrosta ja anna tarvittaessa --fee.
Saldo annetaan käsin, koska Holvi-tiliä ei ole vielä liitetty mihinkään.
"""

import argparse
import sys
from decimal import ROUND_DOWN, Decimal, InvalidOperation

CENT = Decimal("0.01")
HOLVI_SEPA_FEE = Decimal("0.25")


def recipient_name(config_path=None):
    """Siirron vastaanottaja: yhtiön nimi rebuild_config.json:sta."""
    import json

    if config_path is None:
        from paths import rebuild_config_path

        config_path = rebuild_config_path()
    try:
        with open(config_path, encoding="utf-8") as f:
            return json.load(f).get("company_name") or ""
    except (OSError, ValueError):
        return ""


def parse_amount(text):
    """Rahamäärä tekstistä: sallii välilyönnit, pilkun ja €-merkin."""
    cleaned = (text or "").replace(" ", "").replace(" ", "")
    cleaned = cleaned.replace("€", "").replace(",", ".")
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        raise ValueError(f"Ei rahamäärä: {text!r}") from None
    if not value.is_finite() or value < 0:
        raise ValueError(f"Ei rahamäärä: {text!r}")
    return value


def max_transfer(balance, fee=HOLVI_SEPA_FEE, reserve=Decimal(0)):
    """Suurin summa, jonka siirrettyä saldoksi jää vähintään `reserve`.

    Pyöristys alaspäin: ylöspäin pyöristetty summa voisi ylittää saldon.
    """
    room = Decimal(balance) - Decimal(fee) - Decimal(reserve)
    if room <= 0:
        return Decimal(0)
    return room.quantize(CENT, rounding=ROUND_DOWN)


def check_amount(amount, balance, fee=HOLVI_SEPA_FEE, reserve=Decimal(0)):
    """Nostaa ValueErrorin, jos siirto tekisi tilin miinukselle."""
    if amount <= 0:
        raise ValueError("Summan pitää olla positiivinen")
    limit = max_transfer(balance, fee, reserve)
    if amount > limit:
        raise ValueError(
            f"Summa {amount} ylittää turvallisen enimmäismäärän {limit} "
            f"(saldo {balance}, maksu {fee}, varalla {reserve})")


def _iban(account):
    """IBAN istunnon tililtä: Enable Banking antaa sen kohdassa account_id."""
    return (account.get("account_id") or {}).get("iban") or account.get("iban")


def wise_destination(session, iban=None, name=None):
    """Wisen vastaanottajatiedot Enable Banking -istunnosta.

    Siirto on euroina, joten kelpaa vain EUR-käyttötili: GBP-tililläkin on
    IBAN, ja jarit (SVGS) eivät ota maksuja vastaan. Käsin annettu IBAN
    voittaa istunnon.
    """
    name = recipient_name() if name is None else name
    if iban:
        return {"name": name, "iban": iban}
    for account in (session or {}).get("accounts") or []:
        if (account.get("currency") == "EUR"
                and account.get("cash_account_type", "CACC") == "CACC"
                and _iban(account)):
            return {"name": name, "iban": _iban(account)}
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Laske turvallinen Holvi -> Wise -siirron summa.")
    ap.add_argument("balance", help="Holvi-tilin saldo, esim. 1234,56")
    ap.add_argument("--fee", default=str(HOLVI_SEPA_FEE),
                    help="siirron maksu (oletus %(default)s)")
    ap.add_argument("--reserve", default="0",
                    help="summa, jonka haluat jättää tilille (oletus 0)")
    ap.add_argument("--amount",
                    help="tarkista tämä summa enimmäismäärää vasten")
    ap.add_argument("--iban", help="Wisen IBAN, jos istuntoa ei ole")
    args = ap.parse_args(argv)

    try:
        balance = parse_amount(args.balance)
        fee = parse_amount(args.fee)
        reserve = parse_amount(args.reserve)
        limit = max_transfer(balance, fee, reserve)
        amount = parse_amount(args.amount) if args.amount else limit
        check_amount(amount, balance, fee, reserve)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1

    from enable_banking_auth import load_session
    dest = wise_destination(load_session(), iban=args.iban)

    print(f"Saldo        {balance:>10.2f} €")
    print(f"Siirto       {amount:>10.2f} €")
    print(f"Maksu        {fee:>10.2f} €")
    print(f"Jää tilille  {balance - amount - fee:>10.2f} €")
    if dest:
        print(f"\nVastaanottaja {dest['name']}\nIBAN          {dest['iban']}")
    else:
        print("\nWisen IBAN puuttuu: anna --iban tai aja enable_banking_auth.py")
    if amount == 0:
        print("\nSaldo ei riitä siirtoon.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
