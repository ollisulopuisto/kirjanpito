"""Enable Bankingin valtuutus ja istunnon säilytys.

Suostumus haetaan selaimessa: sovellus pyytää /auth-päätepisteeltä osoitteen,
käyttäjä tunnistautuu Wisen sivulla, ja selain palaa redirect_urliin, jonka
kyselyparametrissa on kertakäyttöinen koodi. Koodi vaihdetaan istunnoksi.

Redirect-osoite on https://localhost:8765/callback. Skeema on https
siksi, ettei Enable Banking hyväksy http:tä; portissa ei kuunneltu mitään,
joten selain ilmoittaa yhteysvirheen - se on tarkoitus. Koodi jää
osoiteriville, ja se riittää. Siksi tässä ei ole paikallista palvelinta
eikä itse allekirjoitettua varmennetta.

Oma verkkotunnus ei kelpaa redirectiksi, vaikka sivua ei tarvittaisikaan:
peliteoria.fi/kirjanpito/callback ohjasi edelleen ja selain pysähtyi
ERR_TOO_MANY_REDIRECTS-virheeseen ennen kuin koodillinen osoite ehti
osoiteriville. Olematon sivu on turvallisempi kuin elävä palvelin, joka
saattaa ohjata muualle.

MÄÄRÄAIKAISUUS

Suostumus on voimassa enintään 180 vuorokautta - Wisen ilmoittama
maximum_consent_validity on 15552000 sekuntia, mikä on tasan se. Sen
jälkeen tapahtumia ei saa ennen kuin käyttäjä tunnistautuu uudelleen.
Umpeutuminen ei ole vika vaan sääntely, joten siitä muistutetaan ajoissa:
jälkikäteen huomattuna kirjanpitoon on jo ehtinyt syntyä aukko.

Istuntotunnus on salaisuus - sillä pääsee tilitapahtumiin - joten se
tallennetaan .env:n viereen oikeuksin 0600, ei projektikansioon, joka on
pilvisynkronoitu.
"""

import argparse
import json
import os
import sys
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

# Muistutus tulee tätä ennen, ei umpeutumispäivänä.
REAUTH_WARNING_DAYS = 14

# Wisen ilmoittama yläraja. Lyhyempi vain pakottaisi uusimaan turhaan.
CONSENT_DAYS = 180

REDIRECT_URL = "https://localhost:8765/callback"

BANK_ASPSP_NAMES = {
    "wise": "Wise",
    "holvi": "Holvi",
}


def normalize_bank(bank=None):
    """Normalisoi ja validoi pankin tunnisteen."""
    if bank is None:
        return "wise"
    slug = str(bank).strip().lower()
    if slug not in BANK_ASPSP_NAMES:
        supported = ", ".join(sorted(BANK_ASPSP_NAMES))
        raise ValueError(f"Tuntematon pankki: {bank!r}. Tuetut: {supported}")
    return slug


def aspsp_name(bank=None):
    """Muuntaa pankin nimen Enable Bankingin ASPSP-nimeksi."""
    return BANK_ASPSP_NAMES[normalize_bank(bank)]


def session_path(path=None, bank=None):
    """Istuntotiedoston sijainti: tunnusten kanssa samaan hakemistoon.

    Ei projektikansioon: se on pilvisynkronoitu, ja istuntotunnuksella
    pääsee tilitapahtumiin. Sama sijainti kuin .env:llä ja avaimilla.
    """
    if path:
        return str(path)
    config_home = os.environ.get("XDG_CONFIG_HOME") or "~/.config"
    slug = normalize_bank(bank)
    filename = (
        "enable_banking_session.json"
        if slug == "wise"
        else f"enable_banking_session_{slug}.json"
    )
    return os.path.join(
        os.path.expanduser(config_home), "kirjanpito",
        filename,
    )


def code_from_input(text):
    """Koodi joko sellaisenaan tai koko redirect-osoitteesta.

    Koko osoitteen liittäminen on käyttäjälle helpompaa kuin yhden
    parametrin etsiminen, ja väärin leikattu koodi paljastuisi vasta
    /sessions-kutsussa epämääräisenä virheenä.
    """
    text = (text or "").strip()
    if not text:
        raise ValueError("Tyhjä syöte.")

    if "://" not in text:
        return text

    params = parse_qs(urlparse(text).query)
    code = (params.get("code") or [None])[0]
    if not code:
        raise ValueError(
            f"Osoitteessa ei ole code-parametria: {text[:120]}. "
            "Jos siinä on error, valtuutus keskeytyi selaimessa."
        )
    return code


def save_session(session, path=None, bank=None):
    """Tallentaa istunnon oikeuksin 0600."""
    target = session_path(path, bank=bank)
    # Atominen kirjoitus: kesken katkennut tallennus tyhjentäisi istunnon,
    # ja pankkisuostumus pitäisi tehdä selaimessa uudelleen kaikille tileille.
    # Väliaikaistiedosto on 0600 alusta asti, joten tunnus ei ole hetkeäkään
    # muiden luettavissa.
    from paths import atomic_write

    os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
    atomic_write(target, json.dumps(session, indent=2, ensure_ascii=False), mode=0o600)
    return target


def load_session(path=None, bank=None):
    """Tallennettu istunto, tai None jos sitä ei ole."""
    target = session_path(path, bank=bank)
    if not os.path.exists(target):
        return None
    with open(target, "r", encoding="utf-8") as f:
        try:
            return json.load(f)
        except ValueError:
            return None


def list_sessions():
    """Palauttaa kaikki tallennetut pankki-istunnot listana [(bank, session), ...]."""
    base_dir = os.path.dirname(session_path())
    if not os.path.isdir(base_dir):
        return []
    found = []
    for name in sorted(os.listdir(base_dir)):
        if name == "enable_banking_session.json":
            bank = "wise"
        elif name.startswith("enable_banking_session_") and name.endswith(".json"):
            bank = name[len("enable_banking_session_"):-len(".json")]
            if bank not in BANK_ASPSP_NAMES:
                print(
                    f"Varoitus: ohitetaan tuntematon istuntotiedosto {name}",
                    file=sys.stderr,
                )
                continue
        else:
            continue
        session = load_session(os.path.join(base_dir, name))
        if session:
            found.append((bank, session))
        else:
            print(f"Varoitus: ohitetaan virheellinen istuntotiedosto {name}", file=sys.stderr)
    return found


def _valid_until(session):
    raw = (session or {}).get("valid_until")
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw))
    except ValueError:
        return None


def days_left(session, now=None):
    """Vuorokausia suostumuksen umpeutumiseen. Mennyt aika on 0, ei miinus."""
    until = _valid_until(session)
    if until is None:
        return 0
    now = now or datetime.now(UTC)
    if until.tzinfo is None:
        until = until.replace(tzinfo=UTC)
    return max(0, (until - now).days)


def needs_reauth(session, now=None, warn_days=REAUTH_WARNING_DAYS):
    """Pitääkö käyttäjä ohjata tunnistautumaan uudelleen."""
    if not session or not session.get("session_id"):
        return True
    return days_left(session, now) <= warn_days


def usable_accounts(session):
    """Istunnon tilit.

    IBANilla ei suodateta. Wisen jarit jakavat päätilin IBANin, ja osa
    tileistä tulee pelkällä UIDilla - ALV-jar niiden joukossa. IBAN-suodatus
    pudottaisi juuri sen rahan, jota kirjanpidossa seurataan omalla
    tilillään.
    """
    return [a for a in (session or {}).get("accounts") or [] if a.get("uid")]


def authorize(client, redirect_url=REDIRECT_URL, valid_days=CONSENT_DAYS,
              country="FI", psu_type="business", bank="Wise"):
    """Palauttaa osoitteen, joka avataan selaimessa."""
    started = client.start_authorization(
        aspsp_name=aspsp_name(bank),
        aspsp_country=country,
        redirect_url=redirect_url,
        valid_days=valid_days,
        psu_type=psu_type,
    )
    return started.get("url") or started.get("redirect_url"), started


def complete(client, code, path=None, now=None, bank=None):
    """Vaihtaa koodin istunnoksi ja tallentaa sen."""
    created = client.create_session(code)
    session = {
        "session_id": created.get("session_id") or created.get("id"),
        "aspsp": aspsp_name(bank),
        "valid_until": (created.get("access") or {}).get("valid_until")
        or created.get("valid_until"),
        "created_at": (now or datetime.now(UTC)).isoformat(),
        "accounts": created.get("accounts") or [],
    }
    save_session(session, path, bank=bank)
    return session


def main(argv=None):
    ap = argparse.ArgumentParser(description="Enable Bankingin valtuutus.")
    ap.add_argument("--status", action="store_true",
                    help="Näytä tallennetun istunnon tila, älä valtuuta")
    ap.add_argument("--code", help="Selaimesta saatu koodi tai koko osoite")
    # Enable Bankingin liittymä on maakohtainen, ja tili voi olla muussa
    # maassa kuin käyttäjä: Control Panel listaa nämä Wise-tilit
    # belgialaisina. Väärä maa antaa tyhjän tililistan eikä virhettä.
    ap.add_argument("--bank", default="wise",
                    help="Pankki (esim. wise, holvi; oletus wise)")
    ap.add_argument("--country", default="FI",
                    help="ASPSP:n maa, oletus FI (Control Panelissa BE)")
    args = ap.parse_args(argv)
    try:
        bank = normalize_bank(args.bank)
    except ValueError as e:
        raise SystemExit(str(e))

    if args.status:
        session = load_session(bank=bank)
        if not session:
            print(f"Ei tallennettua istuntoa ({aspsp_name(bank)}). Aja ilman --status.")
            return 1
        left = days_left(session)
        label = session.get("aspsp") or aspsp_name(bank)
        print(f"Istunto {session['session_id']} ({label})")
        print(f"Voimassa {left} vrk ({session.get('valid_until')})")
        for a in usable_accounts(session):
            print(f"  {a.get('uid')}  {a.get('currency')}  "
                  f"{a.get('iban') or a.get('name') or ''}")
        if needs_reauth(session):
            print("\nUusi valtuutus tarvitaan. Aja ilman --status.")
        return 0

    from config import MissingCredential, enable_banking_settings
    from enable_banking_client import EnableBankingClient, EnableBankingError

    try:
        settings = enable_banking_settings()
    except MissingCredential as e:
        raise SystemExit(str(e))

    try:
        with EnableBankingClient(
            settings["application_id"], settings["private_key_pem"]
        ) as client:
            if args.code:
                session = complete(client, code_from_input(args.code), bank=bank)
                print(f"Istunto {session['session_id']} ({session['aspsp']}) tallennettu, "
                      f"voimassa {days_left(session)} vrk")
                for a in usable_accounts(session):
                    print(f"  {a.get('uid')}  {a.get('currency')}  "
                          f"{a.get('iban') or a.get('name') or ''}")
                return 0

            url, _ = authorize(client, country=args.country, bank=bank)
            bank_label = aspsp_name(bank)
            print(f"Avaa tämä selaimessa ja tunnistaudu pankkiin ({bank_label}):\n")
            print(url)
            print("\nKopioi sen jälkeen selaimen osoiterivi ja aja:")
            bank_flag = f" --bank {bank}" if bank != "wise" else ""
            print(f"  python3 enable_banking_auth.py{bank_flag} --code '<osoite>'")
    except EnableBankingError as e:
        raise SystemExit(f"Enable Banking -virhe: {e}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
