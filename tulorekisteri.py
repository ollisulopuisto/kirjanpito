"""Tulorekisteri: palkkalaskelma, palkkatietoilmoitus ja työnantajan erillisilmoitus.

    python tulorekisteri.py echo                       # yhteys- ja varmennetesti
    python tulorekisteri.py palkka --maksupaiva 2026-12-12 --alku 2026-12-01 \\
        --loppu 2026-12-31 --aikapalkka 1000 --puhelinetu 20   # verokortti Verolta
    python tulorekisteri.py palkka ... --laheta        # lähetys tuotantoon
    python tulorekisteri.py erillisilmoitus --kuukausi 2026-12 [--laheta]

Kanava on Tulorekisterin Web Service (SOAP 1.1, TLS-asiakasvarmenne).
Sama Verohallinnon Web service -varmenne kelpaa kuin Vero API:ssa
(~/.config/kirjanpito/keys, .env: VERO_CERT_PATH, VERO_KEY_PATH).
Aineisto allekirjoitetaan XML Enveloped Signaturella (exc-c14n, RSA-SHA256,
SHA256, KeyInfo/X509Data/X509Certificate) ja tarkistetaan virallisia
skeemoja vasten (tulorekisteri_schemas/) ennen lähetystä.

Henkilötunnus ja yhteyshenkilön tiedot ovat .env:ssä, eivät repossa:
TULOREKISTERI_HETU, TULOREKISTERI_YHTEYSHENKILO, TULOREKISTERI_PUHELIN,
TULOREKISTERI_EMAIL (vapaaehtoinen).

Ilmoittaminen: palkkatietoilmoitus viimeistään 5. kalenteripäivänä
maksupäivästä; työnantajan erillisilmoitus (sotu) kuukausittain
seuraavan kuun 5. päivään mennessä.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal

from lxml import etree

SCHEMA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tulorekisteri_schemas", "2027")
BASE_URL = "https://ws.tulorekisteri.fi/20170526"
SOURCE = "kirjanpito"

NS = {
    "wr": "http://www.tulorekisteri.fi/2017/1/WageReportsToIR",
    "wrt": "http://www.tulorekisteri.fi/2017/1/WageReportsToIRTypes",
    "ps": "http://www.tulorekisteri.fi/2017/1/PayerSummaryReportsToIR",
    "pst": "http://www.tulorekisteri.fi/2017/1/PayerSummaryReportsToIRTypes",
    "echo": "http://www.tulorekisteri.fi/2017/1/Echo",
    "sr": "http://www.tulorekisteri.fi/2017/1/StatusResponseFromIR",
    "ds": "http://www.w3.org/2000/09/xmldsig#",
    "soap": "http://schemas.xmlsoap.org/soap/envelope/",
}

# Koodistot (Tulorekisteri: Koodistot 2026, Palkat - Tulolajit 2026)
ID_BUSINESS, ID_HETU = 1, 2
DELIVERY_WAGE, DELIVERY_PAYER_SUMMARY = 100, 101
FAULTY_REJECT_ALL = 2
ACTION_NEW = 1
PENSION_ACT = {"TyEL": 1, "MYEL": 2, "YEL": 3}
# YEL-vakuutetulle on ilmoitettava: ei vakuuttamisvelvollisuutta työeläke- (3),
# työtapaturma- (4) eikä työttömyysvakuutukseen (5).
YEL_EXCEPTIONS = (3, 4, 5)
SUMMARY_SOTU = 102

AIKAPALKKA, PUHELINETU = 201, 330
KM_VEROVAPAA, PAIVARAHA = 311, 331
ENNAKONPIDATYS = 402
CASH_CODES = {AIKAPALKKA}
BENEFIT_CODES = {PUHELINETU}
TAX_FREE_CODES = {KM_VEROVAPAA, PAIVARAHA}
CODE_NAMES = {
    AIKAPALKKA: "Aikapalkka",
    PUHELINETU: "Puhelinetu",
    KM_VEROVAPAA: "Kilometrikorvaus (verovapaa)",
    PAIVARAHA: "Päiväraha",
    ENNAKONPIDATYS: "Ennakonpidätys",
}
# Päivärahan tyyppi (AllowanceCode): 2 osapäiväraha, 3 kokopäiväraha
ALLOWANCE_PARTIAL, ALLOWANCE_FULL = 2, 3

# Työnantajan sairausvakuutusmaksu, % palkoista maksuvuoden mukaan (2027: VNa 1044/2026)
SOTU_PERCENT = {2025: Decimal("1.87"), 2026: Decimal("1.91"), 2027: Decimal("1.87")}

CENT = Decimal("0.01")


class TulorekisteriError(Exception):
    pass


def _money(value) -> Decimal:
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


# --- Palkkalaskelma -----------------------------------------------------------


@dataclass
class PayItem:
    code: int
    amount: Decimal
    kilometers: int | None = None  # 311
    allowance_codes: tuple[int, ...] = ()  # 331

    @property
    def name(self) -> str:
        return CODE_NAMES.get(self.code, str(self.code))


@dataclass
class Payslip:
    payment_date: date
    start: date
    end: date
    items: list[PayItem]
    withholding_percent: Decimal
    pension_act: str = "YEL"
    # Verokortin tuloraja ja lisäprosentti; earned_before = saman vuoden
    # aiemmat ennakonpidätyksen alaiset palkat tältä maksajalta.
    income_limit: Decimal | None = None
    additional_percent: Decimal | None = None
    earned_before: Decimal = Decimal(0)

    def _sum(self, codes) -> Decimal:
        return sum((i.amount for i in self.items if i.code in codes), Decimal(0))

    @property
    def cash(self) -> Decimal:
        return self._sum(CASH_CODES)

    @property
    def benefits(self) -> Decimal:
        return self._sum(BENEFIT_CODES)

    @property
    def tax_free(self) -> Decimal:
        return self._sum(TAX_FREE_CODES)

    @property
    def taxable(self) -> Decimal:
        """Ennakonpidätyksen ja sotun peruste: rahapalkka + luontoisedut."""
        return self.cash + self.benefits

    @property
    def withholding(self) -> Decimal:
        """Ennakonpidätys; luontoisedusta ei voi pidättää enempää kuin rahaa maksetaan."""
        base, over = self.taxable, Decimal(0)
        if self.income_limit is not None and self.additional_percent is not None:
            room = max(self.income_limit - self.earned_before, Decimal(0))
            base, over = min(self.taxable, room), max(self.taxable - room, Decimal(0))
        due = _money(base * self.withholding_percent / 100 + over * (self.additional_percent or 0) / 100)
        return min(due, self.cash)

    @property
    def net_pay(self) -> Decimal:
        """Tilille maksettava: rahapalkka - ennakonpidätys + verovapaat korvaukset."""
        return self.cash - self.withholding + self.tax_free

    @property
    def sotu(self) -> Decimal:
        rate = SOTU_PERCENT.get(self.payment_date.year)
        if rate is None:
            raise TulorekisteriError(
                f"Työnantajan sairausvakuutusmaksun prosentti vuodelle {self.payment_date.year} puuttuu."
            )
        return _money(self.taxable * rate / 100)

    def validate(self) -> None:
        if not self.items:
            raise TulorekisteriError("Laskelmalla ei ole tulolajeja.")
        if self.end < self.start:
            raise TulorekisteriError("Jakson loppu on ennen alkua.")
        for pct in (self.withholding_percent, self.additional_percent):
            if pct is not None and not Decimal(0) <= pct <= Decimal(60):
                raise TulorekisteriError("Ennakonpidätysprosentti on 0-60.")
        if self.pension_act != "YEL":
            raise TulorekisteriError("Vain YEL-vakuutetun palkka on tuettu (TyEL tulossa).")
        for i in self.items:
            if i.amount <= 0:
                raise TulorekisteriError(f"{i.name}: määrän on oltava positiivinen.")
            if i.code == KM_VEROVAPAA and not i.kilometers:
                raise TulorekisteriError("Kilometrikorvaukselle on annettava kilometrit.")
            if i.code == PAIVARAHA and not i.allowance_codes:
                raise TulorekisteriError("Päivärahalle on annettava tyyppi (osa- tai kokopäiväraha).")

    def _withholding_label(self) -> str:
        label = f"{_pct(self.withholding_percent)} %"
        if self.income_limit is not None and self.additional_percent is not None:
            left = max(self.income_limit - self.earned_before, Decimal(0))
            label += f" (lisä {_pct(self.additional_percent)} %, rajaa jäljellä {_eur(left).strip()})"
        return label

    def lines(self) -> list[tuple[str, Decimal]]:
        out = [(i.name, i.amount) for i in self.items]
        out += [
            (f"Ennakonpidätys {self._withholding_label()}", -self.withholding),
            ("Maksetaan tilille", self.net_pay),
            (f"Työnantajan sairausvakuutusmaksu {_pct(SOTU_PERCENT.get(self.payment_date.year))} %", self.sotu),
        ]
        return out


# --- Aineistot ------------------------------------------------------------------


@dataclass
class Party:
    business_id: str
    contact_name: str
    contact_phone: str
    contact_email: str | None = None


@dataclass
class Earner:
    hetu: str
    pension_act: str = "YEL"


def _el(parent, ns, tag, text=None):
    """Lapsielementti. Skeemoissa ei ole elementFormDefault-määritystä, joten
    vain juurielementti on nimiavaruudessa; ns jää dokumentaatioksi."""
    e = etree.SubElement(parent, tag)
    if text is not None:
        e.text = str(text)
    return e


def _id(parent, ns, tag, code, id_type=ID_BUSINESS):
    e = _el(parent, ns, tag)
    _el(e, ns, "Type", id_type)
    _el(e, ns, "Code", code)
    return e


def _timestamp(now=None) -> str:
    return (now or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="seconds")


def _delivery_head(dd, ns, payer: Party, delivery_type, delivery_id, production, now):
    _el(dd, ns, "Timestamp", _timestamp(now))
    _el(dd, ns, "Source", SOURCE)
    _el(dd, ns, "DeliveryDataType", delivery_type)
    _el(dd, ns, "DeliveryId", delivery_id)
    _el(dd, ns, "FaultyControl", FAULTY_REJECT_ALL)
    _el(dd, ns, "ProductionEnvironment", "true" if production else "false")
    for tag in ("DeliveryDataOwner", "DeliveryDataCreator", "DeliveryDataSender"):
        _id(dd, ns, tag, payer.business_id)


def _contacts(dd, ns, payer: Party):
    cps = _el(dd, ns, "ContactPersons")
    cp = _el(cps, ns, "ContactPerson")
    _el(cp, ns, "Name", payer.contact_name)
    _el(cp, ns, "Telephone", payer.contact_phone)
    if payer.contact_email:
        _el(cp, ns, "Email", payer.contact_email)


def _payer(dd, ns, payer: Party):
    p = _el(dd, ns, "Payer")
    ids = _el(p, ns, "PayerIds")
    _id(ids, ns, "Id", payer.business_id)


def build_wage_report(slip: Payslip, payer: Party, earner: Earner, delivery_id: str, report_id: str,
                      production: bool = True, now=None) -> etree._Element:
    """Yhden palkkatietoilmoituksen aineisto (SendWageReport, reaaliaikainen)."""
    slip.validate()
    root = etree.Element(f"{{{NS['wr']}}}WageReportRequestToIR", nsmap={"wr": NS["wr"]})
    dd = _el(root, "wrt", "DeliveryData")
    _delivery_head(dd, "wrt", payer, DELIVERY_WAGE, delivery_id, production, now)
    pp = _el(dd, "wrt", "PaymentPeriod")
    _el(pp, "wrt", "PaymentDate", slip.payment_date.isoformat())
    _el(pp, "wrt", "StartDate", slip.start.isoformat())
    _el(pp, "wrt", "EndDate", slip.end.isoformat())
    _contacts(dd, "wrt", payer)
    _payer(dd, "wrt", payer)

    reports = _el(dd, "wrt", "Reports")
    report = _el(reports, "wrt", "Report")
    rd = _el(report, "wrt", "ReportData")
    _el(rd, "wrt", "ActionCode", ACTION_NEW)
    _el(rd, "wrt", "ReportId", report_id)
    ie = _el(report, "wrt", "IncomeEarner")
    ids = _el(ie, "wrt", "IncomeEarnerIds")
    _id(ids, "wrt", "Id", earner.hetu, ID_HETU)
    pi = _el(ie, "wrt", "PensionInsurance")
    _el(pi, "wrt", "PensionActCode", PENSION_ACT[earner.pension_act])
    if earner.pension_act == "YEL":
        exc = _el(ie, "wrt", "InsuranceExceptions")
        for code in YEL_EXCEPTIONS:
            _el(exc, "wrt", "ExceptionCode", code)

    txs = _el(report, "wrt", "Transactions")

    def tx(code, amount, item: PayItem | None = None):
        t = _el(txs, "wrt", "Transaction")
        tb = _el(t, "wrt", "TransactionBasic")
        _el(tb, "wrt", "TransactionCode", code)
        _el(tb, "wrt", "Amount", f"{_money(amount):.2f}")
        if item and item.code == PAIVARAHA:
            da = _el(t, "wrt", "DailyAllowance")
            for c in item.allowance_codes:
                _el(da, "wrt", "AllowanceCode", c)
        if item and item.code == KM_VEROVAPAA:
            km = _el(t, "wrt", "KmAllowance")
            _el(km, "wrt", "Kilometers", item.kilometers)

    for item in slip.items:
        tx(item.code, item.amount, item)
    if slip.withholding > 0 or slip.taxable > 0:
        tx(ENNAKONPIDATYS, slip.withholding)
    return root


def build_payer_summary(year: int, month: int, sotu: Decimal, payer: Party, delivery_id: str,
                        report_id: str, production: bool = True, now=None) -> etree._Element:
    """Työnantajan erillisilmoitus: kuukauden sairausvakuutusmaksu (tulolaji 102)."""
    root = etree.Element(f"{{{NS['ps']}}}PayerSummaryReportRequestToIR", nsmap={"ps": NS["ps"]})
    dd = _el(root, "pst", "DeliveryData")
    _delivery_head(dd, "pst", payer, DELIVERY_PAYER_SUMMARY, delivery_id, production, now)
    _contacts(dd, "pst", payer)
    _el(dd, "pst", "ReportDate", (now or datetime.now()).date().isoformat())
    _payer(dd, "pst", payer)
    reports = _el(dd, "pst", "Reports")
    report = _el(reports, "pst", "Report")
    rd = _el(report, "pst", "ReportData")
    _el(rd, "pst", "ActionCode", ACTION_NEW)
    _el(rd, "pst", "ReportId", report_id)
    pm = _el(report, "pst", "PaymentMonth")
    _el(pm, "pst", "Month", month)
    _el(pm, "pst", "Year", year)
    txs = _el(report, "pst", "Transactions")
    t = _el(txs, "pst", "Transaction")
    tb = _el(t, "pst", "TransactionBasic")
    _el(tb, "pst", "SummaryTransactionCode", SUMMARY_SOTU)
    _el(tb, "pst", "Amount", f"{_money(sotu):.2f}")
    return root


def build_echo(data: str = "kirjanpito") -> etree._Element:
    root = etree.Element(f"{{{NS['echo']}}}Echo", nsmap={"ire": NS["echo"]})
    _el(root, "echo", "Data", data[:10])
    return root


# --- Allekirjoitus ja skeemat -----------------------------------------------------


def sign(root: etree._Element, key, cert_pem: bytes) -> etree._Element:
    """Enveloped Signature juurielementin viimeiseksi lapseksi (soveltamisohje 4.2.1)."""
    from signxml import (
        CanonicalizationMethod,
        DigestAlgorithm,
        SignatureMethod,
        XMLSigner,
    )
    from signxml.algorithms import SignatureConstructionMethod

    signer = XMLSigner(
        method=SignatureConstructionMethod.enveloped,
        signature_algorithm=SignatureMethod.RSA_SHA256,
        digest_algorithm=DigestAlgorithm.SHA256,
        c14n_algorithm=CanonicalizationMethod.EXCLUSIVE_XML_CANONICALIZATION_1_0,
    )
    signer.namespaces = {"ds": NS["ds"]}
    return signer.sign(root, key=key, cert=cert_pem.decode("ascii"), reference_uri=None)


def verify(signed: etree._Element, cert_pem: bytes):
    from signxml import XMLVerifier

    return XMLVerifier().verify(signed, x509_cert=cert_pem.decode("ascii"))


_schemas: dict[str, etree.XMLSchema] = {}


def schema(name: str) -> etree.XMLSchema:
    if name not in _schemas:
        _schemas[name] = etree.XMLSchema(etree.parse(os.path.join(SCHEMA_DIR, name)))
    return _schemas[name]


def validate(root: etree._Element) -> None:
    """Skeematarkistus; Signature on skeemassa valinnainen, joten käy ennen ja jälkeen allekirjoituksen."""
    name = {
        NS["wr"]: "WageReportsToIR.xsd",
        NS["ps"]: "PayerSummaryReportsToIR.xsd",
        NS["echo"]: "Echo.xsd",
    }[etree.QName(root).namespace]
    s = schema(name)
    if not s.validate(root):
        errors = "; ".join(f"rivi {e.line}: {e.message}" for e in s.error_log)
        raise TulorekisteriError(f"Aineisto ei vastaa skeemaa {name}: {errors}")


# --- Web Service -----------------------------------------------------------------


@dataclass
class Status:
    """Käsittelypalaute (StatusResponseFromIR)."""

    status: int | None
    ir_delivery_id: str | None
    valid: list[str] = field(default_factory=list)
    invalid: list[tuple[str, list[str]]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.invalid and not self.errors and bool(self.valid)

    @property
    def unclear(self) -> bool:
        """Ei hyväksyntää eikä virhettä: ilmoitus on voinut mennä perille."""
        return not (self.valid or self.invalid or self.errors)


def soap_envelope(body: etree._Element) -> bytes:
    env = etree.Element(f"{{{NS['soap']}}}Envelope", nsmap={"soapenv": NS["soap"]})
    etree.SubElement(env, f"{{{NS['soap']}}}Header")
    b = etree.SubElement(env, f"{{{NS['soap']}}}Body")
    b.append(copy.deepcopy(body))  # append siirtäisi alkuperäisen elementin kirjekuoreen
    return etree.tostring(env, xml_declaration=True, encoding="utf-8")


def _errors(node) -> list[str]:
    return [
        f"{e.findtext('ErrorCode')}: {e.findtext('ErrorMessage')}"
        + (f" ({d})" if (d := e.findtext("ErrorDetails")) else "")
        for e in node.iter("ErrorInfo")
    ]


def parse_status(xml: bytes) -> Status:
    try:
        doc = etree.fromstring(xml)
    except etree.XMLSyntaxError as e:
        raise TulorekisteriError(f"Vastaus ei ole XML:ää: {e}") from e
    fault = doc.find(".//soap:Fault", NS)
    if fault is not None:
        raise TulorekisteriError(f"SOAP-virhe: {fault.findtext('faultstring') or etree.tostring(fault)[:300]!r}")
    sr = next(doc.iter("StatusResponse"), None)
    if sr is None:
        raise TulorekisteriError("Vastauksessa ei ole käsittelypalautetta (StatusResponse).")
    status = sr.findtext("DeliveryDataStatus")
    out = Status(int(status) if status else None, sr.findtext("IRDeliveryId"))
    for item in sr.iterfind("ValidItems/Item"):
        out.valid.append(item.findtext("ItemId") or item.findtext("IRItemId"))
    for item in sr.iterfind("InvalidItems/Item"):
        out.invalid.append((item.findtext("ItemId") or "", _errors(item)))
    for tag in ("MessageErrors", "DeliveryErrors"):
        node = sr.find(tag)
        if node is not None:
            out.errors.extend(_errors(node))
    return out


class Client:
    """Tulorekisterin Web Service -asiakas (TLS-asiakasvarmenne, allekirjoitetut sanomat)."""

    def __init__(self, cert_path: str, key_path: str, base_url: str = BASE_URL, transport=None, timeout=60.0):
        import httpx

        import vero_cert

        with open(cert_path, "rb") as f:
            self.cert_pem = f.read()
        with open(key_path, "rb") as f:
            self.key = vero_cert.load_private_key(f.read())
        kwargs = {"transport": transport} if transport else {"verify": vero_cert.ssl_context(cert_path, key_path)}
        self._http = httpx.Client(base_url=base_url, timeout=timeout, **kwargs)

    def close(self):
        self._http.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def signed(self, root):
        out = sign(root, self.key, self.cert_pem)
        validate(out)
        return out

    def _call(self, service: str, action: str, body: etree._Element) -> bytes:
        import httpx

        try:
            r = self._http.post(
                f"/{service}.svc",
                content=soap_envelope(body),
                headers={"Content-Type": "text/xml; charset=utf-8", "SOAPAction": f'"{action}"'},
            )
        except httpx.HTTPError as e:
            raise TulorekisteriError(f"Yhteysvirhe {service}: {e}") from e
        if r.status_code >= 400 and b"Fault" not in r.content:
            raise TulorekisteriError(f"{service} HTTP {r.status_code}: {r.text[:300]}")
        return r.content

    def echo(self, data: str = "kirjanpito") -> str:
        xml = self._call("EchoService", "SendEcho", self.signed(build_echo(data)))
        doc = etree.fromstring(xml)
        fault = doc.find(".//soap:Fault", NS)
        if fault is not None:
            raise TulorekisteriError(f"SOAP-virhe: {fault.findtext('faultstring')}")
        return next((e.text for e in doc.iter("Data")), "") or ""

    def send_wage_report(self, root) -> Status:
        """Allekirjoittaa ja lähettää; allekirjoitettu aineisto jää self.last_signed:iin."""
        self.last_signed = self.signed(root)
        return parse_status(self._call("WageReportService", "SendWageReport", self.last_signed))

    def send_payer_summary(self, root) -> Status:
        self.last_signed = self.signed(root)
        return parse_status(self._call("PayerSummaryReportService", "SendPayerSummaryReport", self.last_signed))


# --- Asetukset ja loki ------------------------------------------------------------


def _cert() -> tuple[str, str]:
    from config import get_secret, load_dotenv

    load_dotenv()
    return tuple(os.path.expanduser(get_secret(v)) for v in ("VERO_CERT_PATH", "VERO_KEY_PATH"))


def _config():
    from config import get_secret, load_dotenv
    from paths import project_root

    load_dotenv()
    with open(os.path.join(project_root(), "rebuild_config.json"), encoding="utf-8") as f:
        cfg = json.load(f)
    payer = Party(
        business_id=cfg["business_id"],
        contact_name=get_secret("TULOREKISTERI_YHTEYSHENKILO"),
        contact_phone=get_secret("TULOREKISTERI_PUHELIN"),
        contact_email=get_secret("TULOREKISTERI_EMAIL", required=False),
    )
    palkat = cfg.get("palkat") or {}
    earner = Earner(hetu=get_secret("TULOREKISTERI_HETU"), pension_act=palkat.get("elakevakuutus", "YEL"))
    return payer, earner, _cert()


def log_path(year: int) -> str:
    from paths import project_root

    return os.path.join(project_root(), str(year), "tulorekisteri", "ilmoitukset.json")


def load_log(year: int) -> list[dict]:
    try:
        with open(log_path(year), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def append_log(year: int, entry: dict) -> None:
    from paths import atomic_write

    entries = load_log(year) + [entry]
    os.makedirs(os.path.dirname(log_path(year)), exist_ok=True)
    atomic_write(log_path(year), json.dumps(entries, ensure_ascii=False, indent=2))


def month_sotu(year: int, month: int) -> Decimal:
    """Kuukauden aikana maksettujen (lähetettyjen) palkkojen sotu."""
    return sum(
        (Decimal(e["sotu"]) for e in load_log(year)
         if e.get("type") == "palkka" and e.get("sent") and e["payment_date"][:7] == f"{year}-{month:02d}"),
        Decimal(0),
    )


# --- CLI ------------------------------------------------------------------------


def _eur(v: Decimal) -> str:
    return f"{v:>10,.2f} €".replace(",", " ").replace(".", ",")


def _print_status(st: Status) -> None:
    print(f"Tila {st.status}, tulorekisterin aineistoviite {st.ir_delivery_id or '-'}")
    for item in st.valid:
        print(f"  OK    {item}")
    for item, errs in st.invalid:
        print(f"  HYLÄTTY {item}")
        for e in errs:
            print(f"        {e}")
    for e in st.errors:
        print(f"  VIRHE {e}")


def _write_xml(year: int, name: str, root) -> str:
    """Aineisto talteen. Allekirjoitettua ei muotoilla: välilyönnit rikkoisivat allekirjoituksen."""
    from paths import atomic_write

    signed = root.find(f"{{{NS['ds']}}}Signature") is not None
    path = os.path.join(os.path.dirname(log_path(year)), name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    atomic_write(path, etree.tostring(root, xml_declaration=True, encoding="utf-8", pretty_print=not signed).decode())
    return path


def cmd_echo(_args) -> int:
    with Client(*_cert()) as c:
        print(f"SendEcho: vastaus {c.echo()!r} - yhteys, varmenne ja allekirjoitus kunnossa.")
    return 0


# Vero API:n tulotyyppi palkalle (GetWithholdingPercentage, IncomeTypes):
# 000024 "Palkkaa". 000001 on etuuksien maksajille ("Etuutta varten palkan
# prosentti"), 000029 palkka kertatulona (API-portaalin sallitut arvot 5.12.2026).
WAGE_INCOME_TYPE = "000024"


def _pct(value) -> str:
    return format(Decimal(str(value)).normalize(), "f").replace(".", ",")


def fetch_tax_card(hetu: str, payment_date: date, client=None) -> dict:
    """Verokortti Verolta maksupäivälle: {percent, income_limit, additional_percent, valid_from}.

    Prosentit Vero API:sta desimaaleina (0.065 = 6,5 %); palautetaan
    prosentteina. Maksupäivä ei voi olla menneisyydessä.
    """
    from vero_client import VeroError

    try:
        if client is None:
            import vero_sync

            os.environ.setdefault("VERO_ENV", "production")
            with vero_sync._client() as c:
                rows = c.get_withholding_percentage(payment_date, hetu, [WAGE_INCOME_TYPE])
        else:
            rows = client.get_withholding_percentage(payment_date, hetu, [WAGE_INCOME_TYPE])
    except VeroError as e:
        raise TulorekisteriError(f"Verokortin haku epäonnistui: {e}") from e
    row = next((r for r in rows if r.get("IncomeType") == WAGE_INCOME_TYPE), None)
    if not row:
        raise TulorekisteriError(
            "Verolla ei ole verokorttia maksupäivälle. Anna prosentti: --ennakonpidatys."
        )

    def pct(v):
        return None if v is None else (Decimal(str(v)) * 100).quantize(Decimal("0.01")).normalize()

    return {
        "percent": pct(row["WithholdingPercentage"]),
        "income_limit": None if row.get("IncomeLimit") is None else Decimal(str(row["IncomeLimit"])),
        "additional_percent": pct(row.get("AdditionalPercentage")),
        "valid_from": row.get("ValidFrom"),
    }


def earned_this_year(year: int, before: date) -> Decimal:
    """Vuoden lähetetyt ennakonpidätyksen alaiset palkat ennen maksupäivää."""
    return sum(
        (Decimal(e["cash"]) + Decimal(e["benefits"]) for e in load_log(year)
         if e.get("type") == "palkka" and e.get("sent") and e["payment_date"] < before.isoformat()),
        Decimal(0),
    )


def prepare_wage(payment_date: date, start: date, end: date, items: list[PayItem],
                 percent: Decimal | None = None) -> tuple[Payslip, dict]:
    """Tarkistettu palkkalaskelma ja verokortti. percent=None hakee kortin Verolta."""
    _, earner, _ = _config()
    if percent is not None:
        card = {"percent": Decimal(str(percent)), "income_limit": None,
                "additional_percent": None, "valid_from": None}
    else:
        card = fetch_tax_card(earner.hetu, payment_date)
    slip = Payslip(
        payment_date=payment_date,
        start=start,
        end=end,
        items=items,
        withholding_percent=card["percent"],
        pension_act=earner.pension_act,
        income_limit=card["income_limit"],
        additional_percent=card["additional_percent"],
        earned_before=earned_this_year(payment_date.year, payment_date),
    )
    slip.validate()
    return slip, card


def send_wage(slip: Payslip, send: bool = False):
    """Palkkatietoilmoitus laskelmasta: (lokimerkintä, Status tai None, xml-polku).

    send=False vain rakentaa ja tarkistaa aineiston. Jos lähetys katkeaa, lokiin
    jää merkintä virheestä: tulorekisteri on voinut ottaa ilmoituksen vastaan.
    """
    payer, earner, cert = _config()
    year = slip.payment_date.year
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    delivery_id = f"PT-{slip.payment_date:%Y%m%d}-{stamp}"
    report_id = f"PT-{slip.payment_date:%Y%m%d}-{uuid.uuid4().hex[:8]}"
    root = build_wage_report(slip, payer, earner, delivery_id, report_id, production=True)
    validate(root)
    entry = {
        "type": "palkka", "delivery_id": delivery_id, "report_id": report_id,
        "payment_date": slip.payment_date.isoformat(), "start": slip.start.isoformat(),
        "end": slip.end.isoformat(), "cash": str(slip.cash), "benefits": str(slip.benefits),
        "tax_free": str(slip.tax_free), "withholding": str(slip.withholding),
        "net_pay": str(slip.net_pay), "sotu": str(slip.sotu), "sent": False,
    }
    if not send:
        return entry, None, _write_xml(year, f"{delivery_id}.xml", root)
    with Client(*cert) as c:
        try:
            st = c.send_wage_report(root)
        except TulorekisteriError as e:
            append_log(year, {**entry, "error": str(e)})
            raise
        entry.update(sent=st.ok, ir_delivery_id=st.ir_delivery_id, status=st.status)
        if st.unclear:
            entry["error"] = f"käsittelyn tulos puuttuu (tila {st.status})"
        append_log(year, entry)
        path = _write_xml(year, f"{delivery_id}.xml", c.last_signed)
    return entry, st, path


def cmd_palkka(args) -> int:
    items = []
    if args.aikapalkka:
        items.append(PayItem(AIKAPALKKA, _money(args.aikapalkka)))
    if args.puhelinetu:
        items.append(PayItem(PUHELINETU, _money(args.puhelinetu)))
    if args.km_korvaus:
        items.append(PayItem(KM_VEROVAPAA, _money(args.km_korvaus), kilometers=args.km))
    if args.paivaraha:
        code = ALLOWANCE_FULL if args.paivaraha_tyyppi == "koko" else ALLOWANCE_PARTIAL
        items.append(PayItem(PAIVARAHA, _money(args.paivaraha), allowance_codes=(code,)))
    slip, card = prepare_wage(
        date.fromisoformat(args.maksupaiva), date.fromisoformat(args.alku), date.fromisoformat(args.loppu),
        items, args.ennakonpidatys,
    )
    if args.ennakonpidatys is None:
        print(f"Verokortti Verolta (voimassa {card['valid_from']}): {_pct(card['percent'])} %"
              + (f", tuloraja {_eur(card['income_limit']).strip()}, lisäprosentti "
                 f"{_pct(card['additional_percent'])} %" if card["income_limit"] is not None else ""))
    print(f"Palkkalaskelma, maksupäivä {slip.payment_date:%d.%m.%Y} (jakso {slip.start:%d.%m.}-{slip.end:%d.%m.%Y}):")
    for name, amount in slip.lines():
        print(f"  {name:<44}{_eur(amount)}")
    _, st, path = send_wage(slip, send=args.laheta)
    if st is None:
        print(f"\nIlmoitus tarkistettu skeemaa vasten: {path}")
        print("Ei lähetetty. Lähetä tuotantoon: lisää --laheta")
        return 0
    _print_status(st)
    return 0 if st.ok else 1


def send_payer_summary(year: int, month: int, sotu: Decimal | None = None, send: bool = False):
    """Työnantajan erillisilmoitus kuukaudelle: (sotu, Status tai None, xml-polku).

    send=False vain rakentaa ja tarkistaa aineiston skeemaa vasten. Lähetetty
    kirjataan lokiin, josta payroll_taxes näkee kuukauden ilmoitetuksi.
    """
    payer, _, cert = _config()
    sotu = Decimal(str(sotu)) if sotu is not None else month_sotu(year, month)
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    delivery_id = f"TE-{year}{month:02d}-{stamp}"
    root = build_payer_summary(year, month, sotu, payer, delivery_id, delivery_id, production=True)
    validate(root)
    if not send:
        return sotu, None, _write_xml(year, f"{delivery_id}.xml", root)
    with Client(*cert) as c:
        st = c.send_payer_summary(root)
        path = _write_xml(year, f"{delivery_id}.xml", c.last_signed)
    append_log(year, {"type": "erillisilmoitus", "delivery_id": delivery_id, "month": f"{year}-{month:02d}",
                      "sotu": str(sotu), "sent": st.ok, "ir_delivery_id": st.ir_delivery_id, "status": st.status})
    return sotu, st, path


def cmd_erillisilmoitus(args) -> int:
    year, month = (int(x) for x in args.kuukausi.split("-"))
    sotu, st, path = send_payer_summary(year, month, args.sotu, send=args.laheta)
    print(f"Työnantajan erillisilmoitus {month:02d}/{year}: sairausvakuutusmaksu {_eur(sotu).strip()}")
    if st is None:
        print(f"Tarkistettu skeemaa vasten: {path}\nEi lähetetty. Lähetä tuotantoon: lisää --laheta")
        return 0
    _print_status(st)
    return 0 if st.ok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("echo", help="Yhteystesti (SendEcho), ei lähetä tietoja")
    p = sub.add_parser("palkka", help="Palkkalaskelma ja palkkatietoilmoitus")
    p.add_argument("--maksupaiva", required=True)
    p.add_argument("--alku", required=True, help="Ansaintajakson alku")
    p.add_argument("--loppu", required=True, help="Ansaintajakson loppu")
    p.add_argument("--aikapalkka", type=Decimal)
    p.add_argument("--puhelinetu", type=Decimal)
    p.add_argument("--km-korvaus", type=Decimal, help="Verovapaa kilometrikorvaus, €")
    p.add_argument("--km", type=int, help="Kilometrit")
    p.add_argument("--paivaraha", type=Decimal)
    p.add_argument("--paivaraha-tyyppi", choices=("koko", "osa"), default="koko")
    p.add_argument("--ennakonpidatys", type=Decimal,
                   help="Verokortin prosentti käsin; oletus: haetaan Verolta maksupäivälle")
    p.add_argument("--laheta", action="store_true", help="Lähetä Tulorekisteriin (tuotanto)")
    p = sub.add_parser("erillisilmoitus", help="Työnantajan erillisilmoitus (sotu)")
    p.add_argument("--kuukausi", required=True, help="VVVV-KK")
    p.add_argument("--sotu", type=Decimal, help="Oletus: kuukauden lähetetyistä palkoista")
    p.add_argument("--laheta", action="store_true")
    args = ap.parse_args(argv)
    try:
        return {"echo": cmd_echo, "palkka": cmd_palkka, "erillisilmoitus": cmd_erillisilmoitus}[args.cmd](args)
    except TulorekisteriError as e:
        print(f"Virhe: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
