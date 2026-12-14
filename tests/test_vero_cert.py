import base64
import datetime

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

import vero_cert


def _sign(csr_b64, issuer_name="Data Providers Issuing CA"):
    """Myönnetään CSR:stä varmenne kuten varmennepalvelu (testin CA)."""
    csr = x509.load_der_x509_csr(base64.b64decode(csr_b64))
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.datetime.now(datetime.UTC)
    return (
        x509.CertificateBuilder()
        .subject_name(csr.subject)
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer_name)]))
        .public_key(csr.public_key())
        .serial_number(1)
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=730))
        .sign(ca_key, hashes.SHA256())
    )


def test_csr_subject_and_format():
    key_pem, csr_b64 = vero_cert.make_key_and_csr("1234567-1", "Esimerkki Oy", key_size=2048)
    assert "BEGIN" not in csr_b64 and "\n" not in csr_b64
    csr = x509.load_der_x509_csr(base64.b64decode(csr_b64))
    assert csr.is_signature_valid
    assert csr.subject.rfc4514_string() == "CN=1234567-1,O=Esimerkki Oy,C=FI"
    assert b"PRIVATE KEY" in key_pem


@pytest.mark.parametrize("encoding", ["pem", "der", "b64"])
def test_install_accepts_formats_and_checks_key(tmp_path, monkeypatch, encoding):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(vero_cert, "_company", lambda root=None: ("1234567-1", "Esimerkki Oy"))
    monkeypatch.setattr(vero_cert, "KEY_SIZE", 2048)
    vero_cert.main(["csr", "--no-keychain"])
    csr_b64 = (tmp_path / "kirjanpito" / "keys" / "vero_csr.txt").read_text().strip()
    cert = _sign(csr_b64)
    der = cert.public_bytes(serialization.Encoding.DER)
    data = {"pem": cert.public_bytes(serialization.Encoding.PEM), "der": der,
            "b64": base64.b64encode(der)}[encoding]
    downloaded = tmp_path / "varmenne.cer"
    downloaded.write_bytes(data)
    assert vero_cert.main(["install", str(downloaded)]) == 0
    installed = tmp_path / "kirjanpito" / "keys" / "vero_cert.pem"
    assert oct(installed.stat().st_mode & 0o777) == "0o600"

    # Toisen avaimen varmenne (esim. Kitsasin) hylätään.
    _other_key, other_csr = vero_cert.make_key_and_csr("1234567-1", "Esimerkki Oy", key_size=2048)
    downloaded.write_bytes(_sign(other_csr).public_bytes(serialization.Encoding.PEM))
    with pytest.raises(SystemExit, match="ei vastaa"):
        vero_cert.main(["install", str(downloaded)])


def test_csr_refuses_to_overwrite_key(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(vero_cert, "_company", lambda root=None: ("1234567-1", "Esimerkki Oy"))
    monkeypatch.setattr(vero_cert, "KEY_SIZE", 2048)
    vero_cert.main(["csr", "--no-keychain"])
    with pytest.raises(SystemExit, match="jo olemassa"):
        vero_cert.main(["csr", "--no-keychain"])


def test_protect_encrypts_key_and_install_still_matches(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(vero_cert, "_company", lambda root=None: ("1234567-1", "Esimerkki Oy"))
    monkeypatch.setattr(vero_cert, "KEY_SIZE", 2048)
    store = {}
    monkeypatch.setattr(vero_cert, "keychain_set", lambda s: store.__setitem__("pw", s))
    monkeypatch.setattr(vero_cert, "keychain_get", lambda: store.get("pw"))
    vero_cert.main(["csr"])  # salaa ja vie salasanan "avainnippuun"
    key_path = tmp_path / "kirjanpito" / "keys" / "vero_key.pem"
    assert b"ENCRYPTED PRIVATE KEY" in key_path.read_bytes() and store["pw"]
    csr_b64 = (tmp_path / "kirjanpito" / "keys" / "vero_csr.txt").read_text().strip()
    downloaded = tmp_path / "c.pem"
    downloaded.write_bytes(_sign(csr_b64).public_bytes(serialization.Encoding.PEM))
    assert vero_cert.main(["install", str(downloaded)]) == 0
    ctx = vero_cert.ssl_context(str(tmp_path / "kirjanpito" / "keys" / "vero_cert.pem"), str(key_path))
    assert ctx is not None
    assert vero_cert.protect_key(str(key_path)) is False
