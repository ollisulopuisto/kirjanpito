import datetime as dt
from decimal import Decimal

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from lxml import etree

import tulorekisteri as tr

PAYER = tr.Party("1234567-1", "Testi Henkilö", "0401234567")
EARNER = tr.Earner("010190-123A")


@pytest.fixture(scope="module")
def keypair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "1234567-1")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(1).not_valid_before(now).not_valid_after(now + dt.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    return key, cert.public_bytes(serialization.Encoding.PEM)


def _slip(items, pct="20.5"):
    return tr.Payslip(dt.date(2026, 12, 12), dt.date(2026, 12, 1), dt.date(2026, 12, 31), items, Decimal(pct))


def test_payslip_yel_with_phone_benefit_and_km_allowance():
    slip = _slip([
        tr.PayItem(tr.AIKAPALKKA, Decimal("1000.00")),
        tr.PayItem(tr.PUHELINETU, Decimal("20.00")),
        tr.PayItem(tr.KM_VEROVAPAA, Decimal("64.80"), kilometers=120),
    ])
    assert slip.taxable == Decimal("1020.00")
    assert slip.withholding == Decimal("209.10")
    assert slip.net_pay == Decimal("855.70")  # verovapaa km-korvaus maksetaan sellaisenaan
    assert slip.sotu == Decimal("19.48")  # 1,91 % vuonna 2026


def test_benefit_only_month_withholds_nothing_but_pays_sotu():
    slip = _slip([tr.PayItem(tr.PUHELINETU, Decimal("20.00"))])
    assert slip.withholding == 0 and slip.net_pay == 0
    assert slip.sotu == Decimal("0.38")  # OmaVero: 0,38 €/kk puhelinedusta


def test_validation_rejects_missing_details():
    with pytest.raises(tr.TulorekisteriError):
        _slip([tr.PayItem(tr.KM_VEROVAPAA, Decimal(10))]).validate()
    with pytest.raises(tr.TulorekisteriError):
        _slip([tr.PayItem(tr.AIKAPALKKA, Decimal(10))], pct="61").validate()


def test_wage_report_matches_schema_and_signature_rules(keypair):
    key, pem = keypair
    slip = _slip([
        tr.PayItem(tr.AIKAPALKKA, Decimal("1000.00")),
        tr.PayItem(tr.PUHELINETU, Decimal("20.00")),
        tr.PayItem(tr.PAIVARAHA, Decimal("51.00"), allowance_codes=(tr.ALLOWANCE_FULL,)),
    ])
    root = tr.build_wage_report(slip, PAYER, EARNER, "D1", "R1")
    tr.validate(root)
    signed = tr.sign(root, key, pem)
    tr.validate(signed)
    tr.verify(signed, pem)
    sig = signed[-1]
    assert etree.QName(sig).localname == "Signature"  # juuren viimeinen lapsi
    ds = {"ds": tr.NS["ds"]}
    assert sig.find(".//ds:Reference", ds).get("URI") == ""
    assert sig.find(".//ds:CanonicalizationMethod", ds).get("Algorithm") == "http://www.w3.org/2001/10/xml-exc-c14n#"
    assert sig.find(".//ds:SignatureMethod", ds).get("Algorithm").endswith("rsa-sha256")
    assert sig.find(".//ds:Transform", ds).get("Algorithm").endswith("enveloped-signature")
    assert sig.find(".//ds:X509Certificate", ds) is not None
    codes = [e.text for e in signed.iter("TransactionCode")]
    assert codes == ["201", "330", "331", "402"]
    assert [e.text for e in signed.iter("ExceptionCode")] == ["3", "4", "5"]
    assert signed.findtext(".//PensionActCode") == "3"


def test_payer_summary_and_echo_match_schema(keypair):
    key, pem = keypair
    ps = tr.build_payer_summary(2026, 12, Decimal("19.48"), PAYER, "D2", "R2")
    tr.validate(ps)
    tr.validate(tr.sign(ps, key, pem))
    assert ps.findtext(".//SummaryTransactionCode") == "102"
    tr.validate(tr.sign(tr.build_echo(), key, pem))


STATUS = b"""<?xml version="1.0"?>
<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body>
<sr:StatusResponseFromIR xmlns:sr="http://www.tulorekisteri.fi/2017/1/StatusResponseFromIR">
<StatusResponse><DeliveryDataStatus>2</DeliveryDataStatus><IRDeliveryId>abc</IRDeliveryId>
<InvalidItems><Item><ItemId>R1</ItemId><ItemErrors><ErrorInfo><ErrorCode>1234</ErrorCode>
<ErrorMessage>Virhe</ErrorMessage></ErrorInfo></ItemErrors></Item></InvalidItems>
</StatusResponse></sr:StatusResponseFromIR></s:Body></s:Envelope>"""


def test_parse_status_reports_item_errors():
    st = tr.parse_status(STATUS)
    assert st.status == 2 and st.ir_delivery_id == "abc" and not st.ok
    assert st.invalid == [("R1", ["1234: Virhe"])]


def test_client_echo_sends_signed_soap(tmp_path, keypair):
    key, pem = keypair
    (tmp_path / "c.pem").write_bytes(pem)
    (tmp_path / "k.pem").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    seen = {}

    def handler(request):
        seen["action"] = request.headers["SOAPAction"]
        seen["path"] = request.url.path
        body = etree.fromstring(request.content)
        echo = next(body.iter(f"{{{tr.NS['echo']}}}Echo"))
        tr.verify(echo, pem)
        return httpx.Response(200, content=request.content)

    with tr.Client(str(tmp_path / "c.pem"), str(tmp_path / "k.pem"),
                   transport=httpx.MockTransport(handler)) as c:
        assert c.echo("ping") == "ping"
    assert seen == {"action": '"SendEcho"', "path": "/20170526/EchoService.svc"}


def test_income_limit_splits_withholding():
    D = Decimal
    slip = tr.Payslip(
        payment_date=dt.date(2026, 12, 31), start=dt.date(2026, 12, 1), end=dt.date(2026, 12, 31),
        items=[tr.PayItem(tr.AIKAPALKKA, D("2000"))], withholding_percent=D("6.5"),
        income_limit=D("27000"), additional_percent=D("35"), earned_before=D("26000"),
    )
    # 1000 € rajaan asti 6,5 %, loput 1000 € 35 %.
    assert slip.withholding == D("415.00")
    slip.earned_before = D("0")
    assert slip.withholding == D("130.00")
    slip.earned_before = D("30000")
    assert slip.withholding == D("700.00")
    assert "lisä 35 %" in slip.lines()[1][0]


def test_fetch_tax_card_converts_percentages():
    class Fake:
        def get_withholding_percentage(self, payment_date, hetu, types):
            assert types == [tr.WAGE_INCOME_TYPE]
            return [{"IncomeType": "000024", "WithholdingPercentage": 0.065, "IncomeLimit": 27000,
                     "AdditionalPercentage": 0.35, "ValidFrom": "2026-01-01"}]

    card = tr.fetch_tax_card("150261-7828", dt.date(2026, 12, 6), client=Fake())
    assert card == {"percent": Decimal("6.5"), "income_limit": Decimal("27000"),
                    "additional_percent": Decimal("35"), "valid_from": "2026-01-01"}

    class Empty:
        def get_withholding_percentage(self, *a):
            return []

    with pytest.raises(tr.TulorekisteriError, match="--ennakonpidatys"):
        tr.fetch_tax_card("150261-7828", dt.date(2026, 12, 6), client=Empty())
