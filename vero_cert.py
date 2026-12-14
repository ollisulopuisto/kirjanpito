"""Vero API -varmenne: avain ja CSR omalla koneella, varmenteen asennus.

Verohallinnon varmennepalvelu antaa siirtotunnuksen ja kertakäyttöisen
salasanan (turvasähköposti, 14 vrk, kerran). Varmenne noudetaan
verkkopalvelussa liittämällä niiden lisäksi CSR, ja valmis varmenne
ladataan koneelle. Rajapintaa (SignNewCertificate, SOAP) ei tarvita.

    python vero_cert.py csr        # avain + CSR, tulostaa liitettävän CSR:n
    python vero_cert.py install ~/Downloads/<varmenne>   # tarkistus ja asennus

CSR:n kohde on varmennepalvelun kuvauksen mukaan C=FI, O=<yrityksen nimi>,
CN=<Y-tunnus>; SERIALNUMBER lisätään myönnettäessä. Avain 3072 bittiä
(sallitut 2048, 3072, 4096). Yksityisavain ei lähde koneelta: se luodaan
hakemistoon ~/.config/kirjanpito/keys/ oikeuksin 0600.
"""

import argparse
import base64
import json
import os
import sys
import textwrap

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

KEY_SIZE = 3072


KEYCHAIN_ACCOUNT = "kirjanpito"
KEYCHAIN_SERVICE = "kirjanpito-vero-key"


def keychain_get() -> str | None:
    """Avaimen salasana macOS:n avainnipusta, tai None."""
    import subprocess

    try:
        r = subprocess.run(
            ["security", "find-generic-password", "-a", KEYCHAIN_ACCOUNT, "-s", KEYCHAIN_SERVICE, "-w"],
            capture_output=True, text=True, check=False,
        )
    except OSError:
        return None
    if r.returncode != 0:
        return None
    return r.stdout.strip() or None


def keychain_set(secret: str) -> None:
    """Tallentaa salasanan avainnippuun.

    Salasana annetaan security-ohjelmalle syötteenä (security -i), ei
    komentorivillä, jottei se näy prosessilistassa.
    """
    import subprocess

    if not secret.replace("-", "").replace("_", "").isalnum():
        raise ValueError("Salasanassa saa olla vain kirjaimia, numeroita, - ja _.")
    cmd = (
        f"add-generic-password -U -a {KEYCHAIN_ACCOUNT} -s {KEYCHAIN_SERVICE} "
        f"-l 'Kirjanpito: Vero API -avaimen salasana' -w {secret}\n"
    )
    r = subprocess.run(["security", "-i"], input=cmd, capture_output=True, text=True, check=False)
    if r.returncode != 0 or keychain_get() != secret:
        raise OSError(f"Avainnippuun tallennus epäonnistui: {r.stderr.strip()}")


def load_private_key(key_pem: bytes, password: str | None = None):
    """Yksityisavain; salattu avain avataan avainnipun salasanalla."""
    try:
        return serialization.load_pem_private_key(key_pem, password=None)
    except TypeError:
        pw = password or keychain_get()
        if not pw:
            raise OSError("Avain on salattu, mutta salasanaa ei löydy avainnipusta.") from None
        return serialization.load_pem_private_key(key_pem, password=pw.encode())


def protect_key(key_path: str, password: str | None = None) -> bool:
    """Salaa avaintiedoston ja vie salasanan avainnippuun. False jos jo salattu."""
    import secrets as _secrets

    with open(key_path, "rb") as f:
        key_pem = f.read()
    try:
        key = serialization.load_pem_private_key(key_pem, password=None)
    except TypeError:
        return False  # jo salattu
    pw = password or _secrets.token_urlsafe(32)
    if password is None:
        keychain_set(pw)
    encrypted = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(pw.encode()),
    )
    tmp = key_path + ".tmp"
    _write_private(tmp, encrypted)
    os.replace(tmp, key_path)
    return True


def keys_dir():
    config_home = os.environ.get("XDG_CONFIG_HOME") or "~/.config"
    return os.path.join(os.path.expanduser(config_home), "kirjanpito", "keys")


def _company(root=None):
    from paths import project_root

    with open(os.path.join(root or project_root(), "rebuild_config.json"), encoding="utf-8") as f:
        cfg = json.load(f)
    return cfg["business_id"], cfg["company_name"]


def make_key_and_csr(business_id, company_name, key_size=KEY_SIZE):
    """(yksityisavain PEM, CSR base64 ilman alku- ja loppurivejä)."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=key_size)
    subject = x509.Name([
        x509.NameAttribute(NameOID.COUNTRY_NAME, "FI"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, company_name),
        x509.NameAttribute(NameOID.COMMON_NAME, business_id),
    ])
    csr = x509.CertificateSigningRequestBuilder().subject_name(subject).sign(key, hashes.SHA256())
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    csr_b64 = base64.b64encode(csr.public_bytes(serialization.Encoding.DER)).decode("ascii")
    return key_pem, csr_b64


def load_certificate(raw: bytes) -> x509.Certificate:
    """Varmenne PEM-, DER- tai pelkkänä base64-tekstinä (verkkopalvelun lataus)."""
    text = raw.strip()
    if b"-----BEGIN CERTIFICATE-----" in text:
        return x509.load_pem_x509_certificate(text)
    try:
        return x509.load_der_x509_certificate(raw)
    except ValueError:
        pass
    der = base64.b64decode(b"".join(text.split()), validate=True)
    return x509.load_der_x509_certificate(der)


def matches_key(cert: x509.Certificate, key_pem: bytes, password: str | None = None) -> bool:
    key = load_private_key(key_pem, password)
    pub = lambda k: k.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return pub(cert.public_key()) == pub(key.public_key())


def _write_private(path, data: bytes):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)


def cmd_csr(args):
    key_path = os.path.join(keys_dir(), "vero_key.pem")
    if os.path.exists(key_path) and not args.force:
        raise SystemExit(
            f"Avain on jo olemassa: {key_path}. Sen yli kirjoittaminen tekisi jo "
            "noudetun varmenteen käyttökelvottomaksi. Uusi avain: --force."
        )
    business_id, company = _company()
    key_pem, csr_b64 = make_key_and_csr(business_id, company)
    _write_private(key_path, key_pem)
    if not args.no_keychain:
        protect_key(key_path)
    # Verkkopalvelun lomake ottaa PEM-rungon (64 merkin rivit) ilman
    # BEGIN/END-rivejä; rajapinta (SignNewCertificate) yhden rivin base64:n.
    body = "\n".join(textwrap.wrap(csr_b64, 64))
    csr_path = os.path.join(keys_dir(), "vero_csr_body.txt")
    with open(csr_path, "w", encoding="ascii") as f:
        f.write(body + "\n")
    with open(os.path.join(keys_dir(), "vero_csr.txt"), "w", encoding="ascii") as f:
        f.write(csr_b64 + "\n")
    print(f"Avain: {key_path} (0600, salattu; salasana avainnipussa, ei lähde koneelta)")
    print(f"CSR:   {csr_path}  (C=FI, O={company}, CN={business_id})\n")
    print("Liitä varmennepalvelun lomakkeelle (BEGIN/END-rivien väliin):")
    print(f"  pbcopy < {csr_path}\n")
    print(body)
    return 0


def cmd_install(args):
    key_path = os.path.join(keys_dir(), "vero_key.pem")
    with open(key_path, "rb") as f:
        key_pem = f.read()
    with open(os.path.expanduser(args.file), "rb") as f:
        cert = load_certificate(f.read())
    if not matches_key(cert, key_pem):
        raise SystemExit(
            "Varmenne ei vastaa avainta vero_key.pem. Se on noudettu toisella CSR:llä "
            "(esim. Kitsasin varmenne) - tätä ei voi käyttää."
        )
    cert_path = os.path.join(keys_dir(), "vero_cert.pem")
    _write_private(cert_path, cert.public_bytes(serialization.Encoding.PEM))
    issuer = cert.issuer.rfc4514_string()
    print(f"Asennettu: {cert_path}")
    print(f"  kohde:     {cert.subject.rfc4514_string()}")
    print(f"  myöntäjä:  {issuer}")
    print(f"  voimassa:  {cert.not_valid_before_utc:%d.%m.%Y} - {cert.not_valid_after_utc:%d.%m.%Y}")
    env = "test" if "Test" in issuer else "production"
    print("\n.env (~/.config/kirjanpito/.env):")
    print(f"  VERO_ENV={env}")
    print(f"  VERO_CERT_PATH={cert_path}")
    print(f"  VERO_KEY_PATH={key_path}")
    print("  VERO_SOFTWARE_KEY=<API-portaalin ohjelmistorekisteröinnistä>")
    return 0


def cmd_protect(args):
    key_path = os.path.join(keys_dir(), "vero_key.pem")
    if protect_key(key_path):
        print(f"Salattu: {key_path}. Salasana macOS:n avainnipussa ({KEYCHAIN_SERVICE}).")
    else:
        print(f"Avain on jo salattu: {key_path}")
    return 0


def ssl_context(cert_path: str, key_path: str):
    """TLS-konteksti asiakasvarmenteella; salatun avaimen salasana avainnipusta."""
    import ssl

    ctx = ssl.create_default_context()
    ctx.load_cert_chain(cert_path, key_path, password=lambda: (keychain_get() or "").encode())
    return ctx


def main(argv=None):
    ap = argparse.ArgumentParser(description="Vero API -varmenne")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("csr", help="Luo avain ja CSR")
    p.add_argument("--force", action="store_true", help="Korvaa olemassa oleva avain")
    p.add_argument("--no-keychain", action="store_true", help="Älä salaa avainta (testit)")
    sub.add_parser("protect", help="Salaa olemassa oleva avain, salasana avainnippuun")
    p = sub.add_parser("install", help="Asenna verkkopalvelusta ladattu varmenne")
    p.add_argument("file")
    args = ap.parse_args(argv)
    return {"csr": cmd_csr, "install": cmd_install, "protect": cmd_protect}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
