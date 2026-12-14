"""Stripe-rajapinta jäsenmaksutuottojen täsmäytykseen (integraation Step 4).

Supporting Cast reitittää maksut Stripen kautta, joten Stripe on kirjanpidon
kannalta alkuperäislähde: bruttomyynti, Stripen palkkiot, Supporting Castin
provisio ja pankkiin maksettu nettotilitys.

Tämä moduuli EI kirjaa vientejä. monthly_totals() palauttaa saman rakenteen
kuin parsers.parse_supporting_cast_orders(), joten rebuild_accounting voi
käyttää olemassa olevaa kirjauslogiikkaa (1910 / 8560 / 3000 / 2939 ja
ALV-kannan vaihto 1.9.2024) sellaisenaan. Vain datan lähde vaihtuu CSV:stä
rajapintaan.

Rahamäärät tulevat Stripeltä sentteinä kokonaislukuina; ne muunnetaan
Decimaliksi jakamalla sadalla, ei koskaan floatin kautta.
"""

import time
from datetime import UTC, datetime
from decimal import Decimal

import httpx

BASE_URL = "https://api.stripe.com"

# Tapahtumatyypit, jotka ovat myyntiä.
CHARGE_TYPES = {"charge", "payment"}
REFUND_TYPES = {"refund", "payment_refund"}
APPLICATION_FEE_TYPES = {"application_fee"}


class StripeError(Exception):
    """Stripe-rajapinnan virhe."""


class StripeAuthError(StripeError):
    """Avain puuttuu tai se hylättiin."""


def _cents(value):
    """Sentit Decimal-euroiksi ilman float-välivaihetta."""
    try:
        return (Decimal(int(value)) / Decimal(100)).quantize(Decimal("0.01"))
    except (TypeError, ValueError):
        return Decimal("0.00")


class StripeClient:
    def __init__(
        self,
        api_key,
        base_url=BASE_URL,
        transport=None,
        timeout=30.0,
        max_retries=3,
        backoff=0.5,
        max_pages=100,
    ):
        if not api_key:
            raise StripeAuthError("STRIPE_API_KEY puuttuu.")
        self.max_retries = max_retries
        self.backoff = backoff
        self.max_pages = max_pages
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout,
            transport=transport,
        )

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self._client.close()

    # -- sisäinen ----------------------------------------------------------

    def _get(self, path, params=None):
        last = None
        for attempt in range(self.max_retries):
            try:
                r = self._client.get(path, params=params)
            except httpx.HTTPError as e:
                last = StripeError(f"Yhteysvirhe {path}: {e}")
                self._sleep(attempt)
                continue

            if r.status_code in (401, 403):
                raise StripeAuthError(
                    f"Stripe hylkäsi avaimen ({r.status_code}). Tarkista STRIPE_API_KEY."
                )
            if r.status_code == 429 or r.status_code >= 500:
                last = StripeError(f"Stripe palautti {r.status_code} polussa {path}")
                self._sleep(attempt)
                continue
            if r.status_code >= 400:
                raise StripeError(f"Stripe palautti {r.status_code}: {self._message(r)}")
            try:
                return r.json()
            except ValueError as e:
                raise StripeError(f"Kelvoton JSON polussa {path}: {e}") from e

        raise last or StripeError(f"Stripe-kutsu epäonnistui: {path}")

    @staticmethod
    def _message(response):
        try:
            return response.json().get("error", {}).get("message") or response.text[:200]
        except ValueError:
            return response.text[:200]

    def _sleep(self, attempt):
        if self.backoff:
            time.sleep(self.backoff * (2**attempt))

    def _paginate(self, path, params):
        params = dict(params or {})
        params.setdefault("limit", 100)
        out = []
        for _ in range(self.max_pages):
            page = self._get(path, params=params)
            data = page.get("data") or []
            out.extend(data)
            if not page.get("has_more") or not data:
                break
            params["starting_after"] = data[-1].get("id")
        return out

    # -- julkinen rajapinta ------------------------------------------------

    def list_payouts(self, created_gte=None, created_lte=None, **params):
        query = dict(params)
        if created_gte is not None:
            query["created[gte]"] = int(created_gte)
        if created_lte is not None:
            query["created[lte]"] = int(created_lte)
        return self._paginate("/v1/payouts", query)

    def list_balance_transactions(self, payout=None, created_gte=None,
                                  created_lte=None, **params):
        query = dict(params)
        if payout:
            query["payout"] = payout
        if created_gte is not None:
            query["created[gte]"] = int(created_gte)
        if created_lte is not None:
            query["created[lte]"] = int(created_lte)
        return self._paginate("/v1/balance_transactions", query)

    # -- erittelyt ---------------------------------------------------------

    @staticmethod
    def summarise(transactions):
        """Erittelee tapahtumat kirjanpidon eriin."""
        gross = Decimal("0.00")
        proc_fee = Decimal("0.00")
        application_fee = Decimal("0.00")
        refunds = Decimal("0.00")
        count = 0

        for tx in transactions or []:
            ttype = (tx.get("type") or "").lower()
            if ttype in CHARGE_TYPES:
                gross += _cents(tx.get("amount"))
                proc_fee += _cents(tx.get("fee"))
                count += 1
            elif ttype in REFUND_TYPES:
                refunds += abs(_cents(tx.get("amount")))
                proc_fee += _cents(tx.get("fee"))
            elif ttype in APPLICATION_FEE_TYPES:
                application_fee += abs(_cents(tx.get("amount")))
            # payout-rivit ovat rahansiirtoa pankkiin, ei tuottoa eikä kulua

        return {
            "gross": gross,
            "proc_fee": proc_fee,
            "app_fee": application_fee,
            "refunds": refunds,
            "net": gross - proc_fee - application_fee - refunds,
            "count": count,
        }

    def payout_breakdown(self, payout_id):
        breakdown = self.summarise(self.list_balance_transactions(payout=payout_id))
        breakdown["payout_id"] = payout_id
        return breakdown

    def monthly_totals(self, year):
        """Kuukausisummat samassa muodossa kuin parse_supporting_cast_orders().

        Palauttaa {"YYYY-MM": {"date", "gross", "app_fee", "proc_fee", "count"}},
        jolloin rebuild_accounting voi käyttää sitä CSV:n sijasta.
        """
        start = int(datetime(year, 1, 1, tzinfo=UTC).timestamp())
        end = int(datetime(year + 1, 1, 1, tzinfo=UTC).timestamp()) - 1
        transactions = self.list_balance_transactions(created_gte=start, created_lte=end)

        monthly = {}
        for tx in transactions:
            created = tx.get("created")
            if created is None:
                continue
            when = datetime.fromtimestamp(int(created), tz=UTC)
            key = when.strftime("%Y-%m")
            day = when.strftime("%Y-%m-%d")

            bucket = monthly.setdefault(
                key,
                {
                    "date": day,
                    "gross": Decimal("0.00"),
                    "app_fee": Decimal("0.00"),
                    "proc_fee": Decimal("0.00"),
                    "refunds": Decimal("0.00"),
                    "count": 0,
                },
            )
            bucket["date"] = max(bucket["date"], day)

            part = self.summarise([tx])
            bucket["gross"] += part["gross"]
            bucket["app_fee"] += part["app_fee"]
            bucket["proc_fee"] += part["proc_fee"]
            bucket["refunds"] += part["refunds"]
            bucket["count"] += part["count"]

        return monthly
