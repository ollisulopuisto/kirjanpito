"""Vero API -asiakas: verotilin saldoerittely ja tapahtumahaku.

Rajapinnat (Payment-ryhmä, API-portaalin kuvaus päivitetty 2026-11-30):

    POST /Financial/Payment/GetBalanceSpecification/v1
         {"BusinessId": "...", "BalanceDate": "yyyy-MM-dd"}
         -> TaxesIncluded[], UpcomingTaxes[], PaymentArrangementOrRecoveryMeasure[],
            GeneralReferencePayments, SelfAssessedTaxPayments, ...,
            TotalDueOnForecastDate, TotalDebt

    POST /Financial/Payment/GetTransactions/v1
         {"BusinessId", "TransactionType": 1|2|3, "TaxTypes": [...],
          "TransactionFilter": 1..6, "TimePeriod": {"Type": 1|2,
          "StartDate", "EndDate"}, "IncludePayments": bool}
         -> {"BusinessId", "Transactions": [{TransactionType, EffectiveDate,
             TaxType, Amount, FilingPeriod, DueDate, PostedDate, ...}]}

Data on samaa, joka näkyy OmaVerossa. Oman yrityksen tietoihin ei tarvita
Suomi.fi-valtuutusta (Vero-AuthorizationToken).

YMPÄRISTÖT

- sandbox: api-sandbox.vero.fi, avain otsakkeessa Ocp-Apim-Subscription-Key,
  ei varmennetta. Vastaukset ovat staattisia malleja.
- test: apitest.vero.fi, testivarmenne + Vero-SoftwareKey. Testiosoitteet
  voivat poiketa tuotannon poluista; ne näkyvät API-portaalissa (URL Test),
  joten base_url ja polut ovat ylikirjoitettavissa.
- production: api.vero.fi, tuotantovarmenne + Vero-SoftwareKey.

Varmenne on asiakasvarmenne (TLS), joka annetaan tiedostoparina
(varmenne, yksityisavain). Avain on salattu ja sen salasana macOS:n
avainnipussa (vero_cert.py protect). Juuri myönnetty tuotantovarmenne voi palauttaa
500 kunnes se on asennettu; virkaaikana luotu toimii yleensä seuraavana päivänä.
"""

import re
import time
from datetime import date

import httpx

ENVIRONMENTS = {
    "sandbox": "https://api-sandbox.vero.fi",
    "test": "https://apitest.vero.fi",
    "verification": "https://api.vero.fi",
    "production": "https://api.vero.fi",
}

# Tuotantopolut. Muiden ympäristöjen polut johdetaan näistä API-portaalin
# kuvausten mukaan (Payment- ja SAT-rajapinnat, luettu 2026-12-04):
#   tuotanto      https://api.vero.fi/Financial/Payment/GetTransactions/v1
#   verifiointi   https://api.vero.fi/Financial/Payment/Verification/GetTransactions/v1
#   testi         https://apitest.vero.fi/FIS/Financial/Payment/Test/GetTransactions/v1
BALANCE_PATH = "/Financial/Payment/GetBalanceSpecification/v1"
TRANSACTIONS_PATH = "/Financial/Payment/GetTransactions/v1"
VAT_PERIODS_PATH = "/Return/SAT/GetVATPeriods/v1"
# Ennakonpidätystiedot maksajille (Henkilöverotus, IIT). Verifiointi:
# /Return/IIT/Verification/GetWithholdingPercentage/v1.
WITHHOLDING_PATH = "/Return/IIT/GetWithholdingPercentage/v1"

VAT_FREQUENCIES = {"VATMON": "kuukausi", "VATQTR": "neljannes", "VATANN": "vuosi"}


def environment_path(path: str, environment: str) -> str:
    """Tuotantopolku ympäristön poluksi (verifiointi ja testi lisäävät osan)."""
    if environment not in ("verification", "test"):
        return path
    head, op, version = path.rsplit("/", 2)
    marker = "Verification" if environment == "verification" else "Test"
    out = f"{head}/{marker}/{op}/{version}"
    return "/FIS" + out if environment == "test" else out

# Verolajit, joita osakeyhtiöllä tavallisesti on. API vaatii listan.
# Tuotanto hylkää (TS002) KTR, EMP ja NGL, vaikka ne ovat kuvauksessa (4.12.2026).
DEFAULT_TAX_TYPES = ["VAT", "CIT", "SOC", "WTH", "XCR"]

USER_AGENT = "kirjanpito/1.0 (macOS; Python httpx)"


class VeroError(Exception):
    """Vero API palautti virheen tai yhteys katkesi."""


class VeroAuthError(VeroError):
    """Varmenne tai ohjelmistoavain ei kelpaa."""


class VeroNoAccess(VeroError):
    """1040: kutsujalla ei ole oikeutta asiakkaan tietoihin."""


class VeroClient:
    def __init__(
        self,
        business_id,
        software_key=None,
        environment="production",
        cert=None,
        sandbox_key=None,
        base_url=None,
        transport=None,
        timeout=30.0,
        max_retries=2,
        sleep=time.sleep,
        software_id=None,
    ):
        if not business_id:
            raise VeroError("Y-tunnus puuttuu.")
        if environment not in ENVIRONMENTS:
            raise VeroError(f"Tuntematon ympäristö {environment!r}: {', '.join(ENVIRONMENTS)}")
        if environment == "sandbox":
            if not sandbox_key:
                raise VeroAuthError("Sandboxiin tarvitaan Ocp-Apim-Subscription-Key.")
        elif not software_key or not cert:
            raise VeroAuthError(
                f"Ympäristöön {environment} tarvitaan varmenne ja Vero-SoftwareKey "
                "(API-portaalin ohjelmistorekisteröinti)."
            )
        self.business_id = business_id
        self.environment = environment
        self._max_retries = max_retries
        self._sleep = sleep
        self._headers = {
            "User-Agent": USER_AGENT,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if environment == "sandbox":
            self._headers["Ocp-Apim-Subscription-Key"] = sandbox_key
        else:
            self._headers["Vero-SoftwareKey"] = software_key
        if software_id:
            self._headers["Vero-SoftwareId"] = software_id
        client_kwargs = {}
        if cert and transport is None:
            # Asiakasvarmenne SSL-kontekstina: salatun avaimen salasana
            # haetaan macOS:n avainnipusta (vero_cert.ssl_context).
            from vero_cert import ssl_context

            client_kwargs["verify"] = ssl_context(*cert[:2])
        self._client = httpx.Client(
            base_url=(base_url or ENVIRONMENTS[environment]).rstrip("/"),
            timeout=timeout,
            transport=transport,
            **client_kwargs,
        )

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self._client.close()

    def _post(self, path, body):
        """POST JSON. 429 ja 500 yritetään uudelleen; muut virheet nostetaan."""
        attempt = 0
        while True:
            try:
                r = self._client.post(
                    environment_path(path, self.environment), json=body, headers=self._headers
                )
            except httpx.HTTPError as e:
                raise VeroError(f"Yhteysvirhe {path}: {e}") from e

            if r.status_code == 200:
                try:
                    return r.json()
                except ValueError as e:
                    raise VeroError(f"Kelvoton JSON polussa {path}: {e}") from e

            if r.status_code in (429, 500) and attempt < self._max_retries:
                attempt += 1
                self._sleep(2 ** attempt)
                continue

            try:
                err = r.json()
            except ValueError:
                err = {}
            code = str(err.get("ErrorCode") or "")
            text = err.get("ErrorText") or r.text[:300]
            if r.status_code in (401, 403):
                raise VeroAuthError(f"Vero API hylkäsi tunnistautumisen ({r.status_code}): {text}")
            if code == "1040":
                raise VeroNoAccess(f"Ei oikeutta tietoihin (1040): {text}")
            if r.status_code == 500:
                raise VeroError(
                    f"Vero API 500 polussa {path}: {text}. Uusi varmenne voi vaatia "
                    "vuorokauden ennen kuin se toimii."
                )
            raise VeroError(f"Vero API {r.status_code} ({code or '-'}) polussa {path}: {text}")

    def get_balance_specification(self, balance_date=None):
        """Saldoerittely: erääntyneet ja tulevat verot, käyttämättömät maksut.

        balance_date: tänään - 30 päivää eteenpäin (ennuste).
        """
        body = {"BusinessId": self.business_id}
        if balance_date:
            body["BalanceDate"] = _iso(balance_date)
        return self._post(BALANCE_PATH, body)

    def get_transactions(
        self,
        start,
        end,
        tax_types=None,
        transaction_type=1,
        transaction_filter=1,
        include_payments=True,
        by_filing_period=False,
    ):
        """Verotilin tapahtumat aikaväliltä (oletuksena kaikki tyypit, maksut mukana).

        Maksuja voi pyytää vain tapahtumapäivän mukaisessa haussa.
        """
        body = {
            "BusinessId": self.business_id,
            "TransactionType": transaction_type,
            "TaxTypes": list(tax_types or DEFAULT_TAX_TYPES),
            "TransactionFilter": transaction_filter,
            "TimePeriod": {
                "Type": 2 if by_filing_period else 1,
                "StartDate": _iso(start),
                "EndDate": _iso(min(end, date.today()) if isinstance(end, date) else end),
            },
        }
        if include_payments and not by_filing_period:
            body["IncludePayments"] = True
        payload = self._post(TRANSACTIONS_PATH, body) or {}
        return payload.get("Transactions") or []


def _vat_periods(self, year):
    """ALV-verokaudet vuodelta: [{Period, Frequency, StartDate, EndDate, Status, DueDate}]."""
    payload = self._post(VAT_PERIODS_PATH, {"BusinessId": self.business_id, "FilingYear": int(year)}) or {}
    return payload.get("FilingPeriod") or []


VeroClient.get_vat_periods = _vat_periods

HETU_CHECK = "0123456789ABCDEFHJKLMNPRSTUVWXY"
HETU_RE = re.compile(r"(\d{6})([-+A-FU-Y])(\d{3})([0-9A-Y])")


def valid_hetu(value: str) -> bool:
    """Henkilötunnuksen muoto, välimerkki (myös 2023 lisätyt) ja tarkiste."""
    m = HETU_RE.fullmatch(value or "")
    if not m:
        return False
    return HETU_CHECK[int(m.group(1) + m.group(3)) % 31] == m.group(4)


def _withholding_percentage(self, payment_date, recipient_id, income_types, today=None):
    """Verokortin ennakonpidätysprosentit maksupäivälle.

    Syöte tarkistetaan ennen kutsua (API-portaalin hyväksymisehto):
    maksupäivä ei menneisyydessä, kelvollinen henkilötunnus, 1-10
    kuusinumeroista tulotyyppiä. Palauttaa listan
    {IncomeType, WithholdingPercentage (0.205 = 20,5 %), IncomeLimit,
    AdditionalPercentage, ValidFrom, ...}. Tyhjä lista: verokorttia ei
    ole, pyydä se palkansaajalta.
    """
    if isinstance(payment_date, str):
        payment_date = date.fromisoformat(payment_date)
    if payment_date < (today or date.today()):
        raise VeroError(f"Maksupäivä {payment_date} on menneisyydessä.")
    if not valid_hetu(recipient_id):
        raise VeroError("Henkilötunnus on virheellinen (muoto tai tarkiste).")
    types = [str(t).zfill(6) for t in income_types]
    if not 1 <= len(types) <= 10 or not all(re.fullmatch(r"\d{6}", t) for t in types):
        raise VeroError(f"Tulotyyppejä 1-10, kuusinumeroisina: {types}")
    if not 9 <= len(self.business_id) <= 11:
        raise VeroError(f"Maksajan tunnus {self.business_id!r} on väärän mittainen.")
    body = {
        "PaymentDate": payment_date.isoformat(),
        "PayerId": self.business_id,
        "PaymentRecipientId": recipient_id,
        "IncomeTypes": list(dict.fromkeys(types)),
    }
    payload = self._post(WITHHOLDING_PATH, body) or {}
    return payload.get("WithholdingPercentages") or []


VeroClient.get_withholding_percentage = _withholding_percentage


def _iso(value):
    return value.isoformat() if hasattr(value, "isoformat") else str(value)
