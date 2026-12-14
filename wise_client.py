"""Wise Platform API -asiakas: saldot ja tiliotteet.

Korvaa Wise-tiliotteiden CSV-lataamisen käsin. Vain lukevia kutsuja.

Tässä luki aiemmin, että RSA-allekirjoitukset koskevat vain maksamista.
Ensimmäinen oikea kutsu osoitti sen vääräksi: profiilit ja saldot tulevat
pelkällä tunnuksella, mutta tiliote vastaa 403:lla ja otsakkeilla

    x-2fa-approval-result: REJECTED
    x-2fa-approval: <kertakäyttöinen haaste>

Kyse ei ole tunnuksen oikeuksista - lukuoikeudet riittävät - vaan vahvasta
tunnistautumisesta (SCA). Haaste allekirjoitetaan RSA-yksityisavaimella ja
pyyntö uusitaan x-signature-otsakkeen kanssa. Julkinen avain rekisteröidään
Wise-hallinnassa. Ilman avainta tiliotetta ei saa lainkaan, joten se koskee
myös tätä lukevaa polkua.

Päätepisteet on tarkistettu Wisen dokumentaatiosta:
  GET /v1/profiles
  GET /v4/profiles/{profileId}/balances?types=STANDARD
  GET /v1/profiles/{profileId}/activities
  GET /v1/profiles/{profileId}/balance-statements/{balanceId}/statement.json
       (ei käytettävissä henkilökohtaisella tunnuksella Suomessa, ks. alla)

Huom: /v3/.../borderless-accounts/... on poistumassa käytöstä, älä käytä.

Poistettu: get_transfers ja iter_transfers (GET /v1/transfers, sivutettuna).
Ne hakivat lähtevät maksut ilman vahvaa tunnistautumista, viitteineen ja
kurssitietoineen. Tarkoitus oli täsmäyttää lähtevät laskumaksut viitteellä,
mutta mittaus osoitti ettei siinä ole saatavaa: tiliotteen rivit ja siirrot
liittyvät kentällä TransferWise ID (TRANSFER-<id>), ja 84 osumassa 85:stä
viite oli jo tiliotteen Payment Reference -sarakkeessa - rajapinta ei
lisännyt yhtäkään. Viitetäsmäys on rebuild_accounting.py:ssä ja lukee
tiliotetta. Koodi testeineen löytyy git-historiasta:

    git log -S iter_transfers -- wise_client.py
"""

import time
from datetime import UTC, date, datetime

import httpx

PRODUCTION_BASE_URL = "https://api.wise.com"
SANDBOX_BASE_URL = "https://api.sandbox.transferwise.tech"

# Wise haluaa millisekunnit ja Z-päätteen.
_TS_FORMAT = "%Y-%m-%dT%H:%M:%S.{ms}Z"

# Saldolajit. SAVINGS ovat jarit; ilman niitä yhteissaldo jää vajaaksi.
BALANCE_TYPES = ("STANDARD", "SAVINGS")

class WiseError(Exception):
    """Wise-rajapinnan virhe."""


class ScaRequired(WiseError):
    """Wise vaatii vahvan tunnistautumisen eikä avainta ole.

    Erillään WiseAuthErrorista, koska korjaus on eri: tunnus on kunnossa,
    puuttuva asia on RSA-avainpari ja sen julkisen puolen rekisteröinti.
    """


class WiseAuthError(WiseError):
    """Token puuttuu, on väärä tai sillä ei ole oikeuksia."""


def _format_timestamp(value, end_of_day=False):
    """ISO-8601 millisekunnein. date -> vuorokauden alku tai loppu."""
    if isinstance(value, str):
        return value
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(UTC)
        return value.strftime(_TS_FORMAT.format(ms=f"{value.microsecond // 1000:03d}"))
    if isinstance(value, date):
        if end_of_day:
            return value.strftime("%Y-%m-%d") + "T23:59:59.999Z"
        return value.strftime("%Y-%m-%d") + "T00:00:00.000Z"
    raise WiseError(f"Kelvoton aikaleima: {value!r}")


class WiseClient:
    def __init__(
        self,
        token,
        profile_id=None,
        base_url=PRODUCTION_BASE_URL,
        signer=None,
        transport=None,
        timeout=30.0,
        max_retries=3,
        backoff=0.5,
    ):
        if not token:
            raise WiseAuthError("WISE_API_TOKEN puuttuu.")
        self.profile_id = profile_id
        self.signer = signer
        self.base_url = base_url.rstrip("/")
        self.max_retries = max_retries
        self.backoff = backoff
        self._client = httpx.Client(
            base_url=self.base_url,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            },
            timeout=timeout,
            transport=transport,
        )

    # -- konteksti ---------------------------------------------------------

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self._client.close()

    # -- sisäinen ----------------------------------------------------------

    def _get(self, path, params=None, headers=None, signed=False):
        last = None
        for attempt in range(self.max_retries):
            try:
                r = self._client.get(path, params=params, headers=headers or {})
            except httpx.HTTPError as e:  # verkkovirhe
                last = WiseError(f"Yhteysvirhe {path}: {e}")
                self._sleep(attempt, None)
                continue

            if r.status_code in (401, 403):
                challenge = r.headers.get("x-2fa-approval")
                if challenge and not signed:
                    # Wise ei hylännyt tunnusta vaan pyytää vahvaa
                    # tunnistautumista. Tiliote vaatii sen aina, myös
                    # lukuoikeuksin.
                    if not self.signer:
                        raise ScaRequired(
                            f"{path} vaatii vahvan tunnistautumisen (SCA). "
                            "Aseta WISE_PRIVATE_KEY_PATH ja rekisteröi julkinen "
                            "avain Wise-hallinnassa."
                        )
                    return self._get(
                        path,
                        params=params,
                        headers={
                            "x-2fa-approval": challenge,
                            "x-signature": self.signer(challenge),
                        },
                        signed=True,
                    )
                rejected = (
                    r.headers.get("x-2fa-approval-result", "").upper() == "REJECTED"
                )
                if signed and (challenge or rejected):
                    # Allekirjoitus hylättiin. Tämä ei ole tunnuksesta kiinni,
                    # joten viesti ei saa ohjata tarkistamaan tunnusta.
                    raise ScaRequired(
                        f"Wise hylkäsi SCA-allekirjoituksen polussa {path} "
                        f"(x-2fa-approval-result: REJECTED). Allekirjoitus itsessään "
                        "voi olla oikein: tarkista Wise-hallinnasta, että julkinen "
                        "avain on rekisteröity, ja huomaa että tiliotteiden ja "
                        "maksamisen rajapintakäyttö on Wisen ohjeen mukaan rajattu "
                        "osaan maista - siinä tapauksessa avain ei auta vaan "
                        "käyttöoikeus on pyydettävä Wisen tuesta."
                    )
                raise WiseAuthError(
                    f"Wise hylkäsi tunnistautumisen ({r.status_code}) polussa {path}. "
                    "Tarkista WISE_API_TOKEN ja sen oikeudet."
                )
            if r.status_code == 429 or r.status_code >= 500:
                last = WiseError(f"Wise palautti {r.status_code} polussa {path}")
                self._sleep(attempt, r.headers.get("Retry-After"))
                continue
            if r.status_code >= 400:
                raise WiseError(
                    f"Wise palautti {r.status_code} polussa {path}: {r.text[:200]}"
                )
            try:
                return r.json()
            except ValueError as e:
                raise WiseError(f"Wise palautti kelvotonta JSONia polussa {path}: {e}")

        raise last or WiseError(f"Wise-kutsu epäonnistui: {path}")

    def _sleep(self, attempt, retry_after):
        if not self.backoff:
            return
        delay = self.backoff * (2**attempt)
        if retry_after:
            try:
                delay = max(delay, float(retry_after))
            except ValueError:
                pass
        time.sleep(delay)

    def _require_profile(self, profile_id=None):
        pid = profile_id or self.profile_id
        if not pid:
            raise WiseError(
                "profile_id puuttuu. Anna se konstruktorille, aseta WISE_PROFILE_ID "
                "tai hae get_business_profile_id():llä."
            )
        return pid

    # -- julkinen rajapinta ------------------------------------------------

    def get_profiles(self):
        return self._get("/v1/profiles")

    def get_business_profile_id(self):
        for p in self.get_profiles():
            if p.get("type") == "business":
                return p.get("id")
        raise WiseError("Business-profiilia ei löytynyt.")

    def get_balances(self, profile_id=None, types="STANDARD"):
        pid = self._require_profile(profile_id)
        return self._get(f"/v4/profiles/{pid}/balances", params={"types": types})

    def get_all_balances(self, profile_id=None):
        """Kaikki saldot, myös jarit.

        types=STANDARD palauttaa vain käyttötilit. ALV-jarissa on oikeaa
        rahaa, joten pelkkä STANDARD antaa liian pienen yhteissaldon - vika
        joka ei näy virheenä vaan vääränä lukuna.
        """
        out = []
        for kind in BALANCE_TYPES:
            for b in self.get_balances(profile_id=profile_id, types=kind) or []:
                if isinstance(b, dict):
                    b.setdefault("type", kind)
                    out.append(b)
        return out

    def get_activities(self, profile_id=None, **params):
        """Tilin tapahtumasyöte. Ei vaadi vahvaa tunnistautumista.

        Tämä ei ole tiliote eikä korvaa sitä: summat ovat muotoiltuja
        merkkijonoja ilman suuntaa, eikä viitettä tai palkkioerittelyä ole.
        Kelpaa sen kysymiseen, onko uutta tapahtunut - ei kirjanpidoksi.
        """
        pid = self._require_profile(profile_id)
        return self._get(f"/v1/profiles/{pid}/activities", params=params or None)

    def get_statement(
        self,
        balance_id,
        currency,
        interval_start,
        interval_end,
        profile_id=None,
        statement_type="COMPACT",
    ):
        pid = self._require_profile(profile_id)
        return self._get(
            f"/v1/profiles/{pid}/balance-statements/{balance_id}/statement.json",
            params={
                "currency": currency,
                "intervalStart": _format_timestamp(interval_start),
                "intervalEnd": _format_timestamp(interval_end, end_of_day=True),
                "type": statement_type,
            },
        )
