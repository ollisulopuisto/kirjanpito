"""Enable Banking: tunnistautuminen ja tapahtumien muunnos.

Wisen oma rajapinta ei anna hakea tiliotteita suomalaiselle yritystilille.
Enable Banking on PSD2-tilitietopalvelu, jolle rajoitus ei päde.

Näissä testeissä ei ole verkkoa. Ne kiinnittävät kaksi asiaa: että JWT on
sitä muotoa jota Enable Banking odottaa, ja että tapahtumien muunnos
tiliotteen muotoon säilyttää suunnan - se on koko syy käyttää tätä
rajapintaa Wisen aktiviteettisyötteen sijaan.
"""

import base64
import datetime
import json
import os
import sys
from decimal import Decimal

import httpx
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import enable_banking_statement as ebs
from enable_banking_client import (
    ApplicationNotActive,
    EnableBankingAuthError,
    EnableBankingClient,
    EnableBankingError,
    SessionExpired,
    make_jwt,
)

APP_ID = "00000000-0000-4000-8000-000000000000"


@pytest.fixture(scope="module")
def key_pem():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )


def decode(part):
    return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))


# --- JWT --------------------------------------------------------------


def test_the_jwt_has_the_shape_enable_banking_expects(key_pem):
    """Muoto on Enable Bankingin määräämä, ei valittavissa."""
    header, payload, _ = make_jwt(key_pem, APP_ID).split(".")

    assert decode(header) == {"typ": "JWT", "alg": "RS256", "kid": APP_ID}
    body = decode(payload)
    assert body["iss"] == "enablebanking.com"
    assert body["aud"] == "api.enablebanking.com"
    assert body["exp"] - body["iat"] == 3600


def test_the_application_id_goes_in_the_header_not_the_payload(key_pem):
    """kid kertoo palvelimelle, millä julkisella avaimella tarkistetaan."""
    header, payload, _ = make_jwt(key_pem, APP_ID).split(".")
    assert decode(header)["kid"] == APP_ID
    assert APP_ID not in decode(payload).values()


def test_the_signature_verifies_against_the_public_key(key_pem):
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    token = make_jwt(key_pem, APP_ID)
    header, payload, signature = token.split(".")
    public = serialization.load_pem_private_key(key_pem, password=None).public_key()

    public.verify(
        base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4)),
        f"{header}.{payload}".encode(),
        padding.PKCS1v15(),
        hashes.SHA256(),
    )


def test_the_token_carries_no_padding(key_pem):
    """base64url JWT:ssä on ilman = -täytettä."""
    assert "=" not in make_jwt(key_pem, APP_ID)


def test_a_missing_application_id_is_refused(key_pem):
    with pytest.raises(EnableBankingAuthError):
        EnableBankingClient(application_id="", private_key_pem=key_pem)


# --- virheiden luokittelu ---------------------------------------------


def client_with(handler, key_pem):
    return EnableBankingClient(
        application_id=APP_ID,
        private_key_pem=key_pem,
        transport=httpx.MockTransport(handler),
    )


def test_a_rejected_token_says_what_to_check(key_pem):
    with client_with(lambda r: httpx.Response(401, json={}), key_pem) as c, pytest.raises(EnableBankingAuthError) as excinfo:
        c.get_application()
    assert "julkinen avain" in str(excinfo.value)


def test_an_expired_consent_is_its_own_error(key_pem):
    """Vanhentunut suostumus ei ole vika vaan sääntely.

    Kutsujan on ohjattava käyttäjä selaimeen, ei yritettävä uudelleen,
    joten se ei saa näyttää samalta kuin väärä avain.
    """
    def handler(request):
        return httpx.Response(422, json={"message": "session is not valid"})

    with client_with(handler, key_pem) as c, pytest.raises(SessionExpired):
        c.get_transactions("acc-1")


def test_other_failures_are_not_explained_away(key_pem):
    with client_with(lambda r: httpx.Response(500, text="boom"), key_pem) as c, pytest.raises(EnableBankingError) as excinfo:
        c.get_application()
    assert not isinstance(excinfo.value, (EnableBankingAuthError, SessionExpired))


# --- sivutus ----------------------------------------------------------


def test_transactions_are_fetched_across_pages(key_pem):
    pages = [
        {"transactions": [{"id": 1}, {"id": 2}], "continuation_key": "k1"},
        {"transactions": [{"id": 3}], "continuation_key": None},
    ]
    seen = []

    def handler(request):
        seen.append(request.url.params.get("continuation_key"))
        return httpx.Response(200, json=pages[min(len(seen) - 1, len(pages) - 1)])

    with client_with(handler, key_pem) as c:
        rows = c.get_transactions("acc-1")

    assert [r["id"] for r in rows] == [1, 2, 3]
    assert seen == [None, "k1"]


def test_paging_is_bounded(key_pem):
    """Rikkinäinen continuation_key ei saa jäädä pyörimään."""
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(200, json={"transactions": [{"id": 1}],
                                         "continuation_key": "aina sama"})

    with client_with(handler, key_pem) as c:
        c.get_transactions("acc-1", max_pages=4)
    assert len(calls) == 4


def test_the_date_range_is_passed_through(key_pem):
    seen = {}

    def handler(request):
        seen.update(dict(request.url.params))
        return httpx.Response(200, json={"transactions": []})

    with client_with(handler, key_pem) as c:
        c.get_transactions("acc-1", date_from=datetime.date(2026, 7, 1),
                           date_to=datetime.date(2026, 7, 31))
    assert seen["date_from"] == "2026-07-01"
    assert seen["date_to"] == "2026-07-31"


# --- muunnos ----------------------------------------------------------


def tx(amount, indicator, **extra):
    return {
        "transaction_amount": {"amount": amount, "currency": "EUR"},
        "credit_debit_indicator": indicator,
        "booking_date": "2026-07-15",
        **extra,
    }


def test_direction_becomes_the_sign_of_the_amount():
    """Tämä on koko syy käyttää tätä rajapintaa.

    Wisen aktiviteettisyötteessä summa on "1 EUR" ilman suuntaa, eikä
    sisään ja ulos erotu. PSD2-aineistossa suunta on omassa kentässään.
    """
    assert ebs.to_statement_row(tx("10.00", "CRDT"))["amount"] == Decimal("10.00")
    assert ebs.to_statement_row(tx("10.00", "DBIT"))["amount"] == Decimal("-10.00")


def test_an_unknown_direction_is_refused_not_guessed():
    """Väärä etumerkki olisi kirjanpidossa pahempi kuin puuttuva rivi."""
    assert ebs.to_statement_row(tx("10.00", ""))["amount"] is None
    assert ebs.to_statement_row(tx("10.00", "OTHER"))["amount"] is None


def test_a_negative_amount_with_dbit_does_not_double_negate():
    """Etumerkki otetaan suunnasta, ei summan merkistä."""
    assert ebs.to_statement_row(tx("-10.00", "DBIT"))["amount"] == Decimal("-10.00")


def test_the_date_is_formatted_like_the_csv():
    """CSV:ssä päivä on DD-MM-YYYY, ei ISO."""
    assert ebs.to_statement_row(tx("1.00", "CRDT"))["Date"] == "15-07-2026"


def test_the_value_date_is_used_when_there_is_no_booking_date():
    row = ebs.to_statement_row({
        "transaction_amount": {"amount": "1.00", "currency": "EUR"},
        "credit_debit_indicator": "CRDT",
        "value_date": "2026-07-16",
    })
    assert row["date"] == datetime.date(2026, 7, 16)


def test_the_counterparty_and_message_become_the_description():
    row = ebs.to_statement_row(tx(
        "1.00", "DBIT",
        creditor={"name": "Maventa Oy"},
        remittance_information=["Lasku 123", "kiitos"],
    ))
    assert "Maventa Oy" in row["Description"]
    assert "Lasku 123" in row["Description"]


def test_a_numeric_remittance_line_is_taken_as_the_reference():
    row = ebs.to_statement_row(tx("1.00", "CRDT",
                                  remittance_information=["Lasku", "1232"]))
    assert row["Payment Reference"] == "1232"


def test_a_missing_reference_is_empty_not_guessed():
    row = ebs.to_statement_row(tx("1.00", "CRDT",
                                  remittance_information=["ei numeroa"]))
    assert row["Payment Reference"] == ""


def test_fees_are_empty_rather_than_zero():
    """Nolla väittäisi, ettei palkkiota ollut. Tyhjä myöntää, ettei tiedetä.

    Wisen CSV:ssä on Total fees -sarake; PSD2-aineistossa ei ole vastinetta,
    ja palkkio saattaa olla oma tapahtumansa. Se on vertailun avoin kysymys.
    """
    assert ebs.to_statement_row(tx("1.00", "DBIT"))["Total fees"] == ""


def test_read_csv_statement_unescapes_formula_escaped_cells(tmp_path):
    """CSV:n suojausmerkit (apostrofit) puretaan heti sisäänluvussa."""
    csv_file = tmp_path / "escaped_statement.csv"
    csv_file.write_text(
        "Date,Amount,Currency,Description,Payment Reference,TransferWise ID,Total fees,Kirjanpito Escaped\n"
        "15-07-2026,10.00,EUR,'=Test description,'+InvoiceRef,'=TRANSFER-1,,v1\n"
        "16-07-2026,-5.00,EUR,'@DangerCorp,12345,'-TRANSFER-2,,v1\n",
        encoding="utf-8",
    )
    rows = ebs.read_csv_statement(str(csv_file))
    assert len(rows) == 2
    assert rows[0]["Description"] == "=Test description"
    assert rows[0]["Payment Reference"] == "+InvoiceRef"
    assert rows[0]["TransferWise ID"] == "=TRANSFER-1"
    assert rows[0]["amount"] == Decimal("10.00")

    assert rows[1]["Description"] == "@DangerCorp"
    assert rows[1]["Payment Reference"] == "12345"
    assert rows[1]["TransferWise ID"] == "-TRANSFER-2"
    assert rows[1]["amount"] == Decimal("-5.00")


def test_read_csv_statement_keeps_apostrophes_without_marker(tmp_path):
    """Ilman merkkisaraketta tiedosto on pankin oma: heittomerkit ovat aitoja."""
    csv_file = tmp_path / "bank_statement.csv"
    csv_file.write_text(
        "Date,Amount,Currency,Description,Payment Reference,TransferWise ID,Total fees\n"
        "15-07-2026,10.00,EUR,'=Test,'+Ref,'=T-1,\n",
        encoding="utf-8",
    )
    rows = ebs.read_csv_statement(str(csv_file))
    assert rows[0]["Description"] == "'=Test"
    assert rows[0]["TransferWise ID"] == "'=T-1"


# --- vertailu ---------------------------------------------------------


def csv_rows(*pairs):
    return [{"date": d, "amount": Decimal(a)} for d, a in pairs]


def api_rows(*pairs):
    return [{"date": d, "amount": Decimal(a)} for d, a in pairs]


def test_identical_sets_match_completely():
    day = datetime.date(2026, 7, 15)
    result = ebs.compare(api_rows((day, "10.00"), (day, "-5.00")),
                         csv_rows((day, "10.00"), (day, "-5.00")))
    assert result["matched"] == 2
    assert result["missing"] == [] and result["extra"] == []


def test_a_transaction_only_on_the_statement_is_reported_as_missing():
    """Tämä on vakava tapaus: kirjaamatta jäävä tapahtuma."""
    day = datetime.date(2026, 7, 15)
    result = ebs.compare(api_rows((day, "10.00")),
                         csv_rows((day, "10.00"), (day, "-5.00")))
    assert result["missing"] == [(day, Decimal("-5.00"))]


def test_a_transaction_only_in_the_api_is_reported_as_extra():
    day = datetime.date(2026, 7, 15)
    result = ebs.compare(api_rows((day, "10.00"), (day, "0.11")),
                         csv_rows((day, "10.00")))
    assert result["extra"] == [(day, Decimal("0.11"))]


def test_duplicate_amounts_on_the_same_day_are_counted_not_collapsed():
    """Kaksi samansuuruista tapahtumaa samana päivänä on tavallista."""
    day = datetime.date(2026, 7, 15)
    result = ebs.compare(api_rows((day, "10.00")),
                         csv_rows((day, "10.00"), (day, "10.00")))
    assert result["missing"] == [(day, Decimal("10.00"))]
    assert result["matched"] == 1


def test_unusable_rows_are_listed_separately():
    """Suunnaton tapahtuma ei ole 'puuttuva' vaan lukukelvoton."""
    result = ebs.compare([{"date": None, "amount": None}], [])
    assert len(result["unusable"]) == 1


def test_describe_names_the_numbers():
    day = datetime.date(2026, 7, 15)
    text = ebs.describe(ebs.compare(api_rows((day, "10.00")),
                                    csv_rows((day, "10.00"), (day, "-5.00"))))
    assert "puuttuu" in text
    assert "-5.00" in text


def test_the_key_may_arrive_as_text(key_pem):
    """PEM luetaan tiedostosta tekstinä, ja niin config sen antaa.

    cryptography ottaa vastaan vain tavuja, joten ilman muunnosta kutsu
    kaatuu TypeErroriin vasta ensimmäisellä oikealla pyynnöllä.
    """
    as_text = key_pem.decode("utf-8") if isinstance(key_pem, bytes) else key_pem

    assert make_jwt(as_text, APP_ID).count(".") == 2


def test_an_inactive_application_says_so(key_pem):
    """403 "not active" ei ole tunnistautumisvika.

    Vasta rekisteröity sovellus on Inactive, ja aktivointi tapahtuu kerran
    Control Panelissa kytkemällä tili - ei koodista. Yleinen
    "tarkista applicationId ja avain" ohjaisi etsimään vikaa juuri siitä,
    mikä on kunnossa.
    """
    def handler(request):
        return httpx.Response(403, json={"code": 403,
                                         "message": "Application is not active"})

    with client_with(handler, key_pem) as c, pytest.raises(ApplicationNotActive) as e:
        c.get_aspsps()

    assert "Control Panel" in str(e.value)
