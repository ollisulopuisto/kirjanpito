"""Enable Banking API -asiakas: tilitapahtumat PSD2-rajapinnasta.

Miksi tämä on olemassa: Wisen oma rajapinta ei anna hakea tiliotteita
suomalaiselle yritystilille. Rajoitus on Wisen ohjeessa sallittujen maiden
listana (US, Kanada, Australia, Uusi-Seelanti, Singapore, Malesia), ja se on
todennettu - allekirjoitus, avain ja tunnus olivat kunnossa, pyyntö
hylättiin silti.

Enable Banking on suomalainen tilitietopalvelun tarjoaja (AISP). Pääsy
perustuu maksupalveludirektiiviin eikä Wisen tuote-ehtoihin, joten
maarajoitus ei koske sitä. Wise-tili on jo kytketty Enable Bankingiin
oikeuksin "detailed information about transactions", joten reitti on
todistetusti olemassa.

TUNNISTAUTUMINEN

Jokainen pyyntö allekirjoitetaan JWT:llä (RS256). Avainpari luodaan itse ja
julkinen puoli rekisteröidään Enable Bankingin Control Panelissa, joka
antaa sovellukselle applicationId:n. Se menee JWT:n kid-otsakkeeseen.

JWT muodostetaan tässä käsin cryptographyn varassa eikä pyjwt:llä, koska
cryptography on jo riippuvuutena Wisen SCA-allekirjoituksia varten eikä
RS256-token ole muuta kuin kaksi base64url-lohkoa ja allekirjoitus. Sama
ratkaisu kuin muuallakin tässä projektissa: uusi riippuvuus vain jos se
tuo jotain, mitä ei muuten saa.

KULKU

    GET  /application                      sovelluksen tiedot
    GET  /aspsps                           tuetut pankit
    POST /auth                             aloittaa valtuutuksen, palauttaa URLin
    (käyttäjä tunnistautuu selaimessa, palaa redirect_urliin ?code=...)
    POST /sessions                          koodi -> istunto ja tilit
    GET  /accounts/{uid}/transactions       tapahtumat

Valtuutus vaatii vahvan tunnistautumisen selaimessa eikä sitä voi
automatisoida. PSD2-suostumus vanhenee, joten se on toistettava aika ajoin.

MITÄ TÄMÄ EI OLE

Tämä ei ole tiliote. Kirjanpitolain kannalta pankin oma tiliote on tosite,
ja archive.py pakkaa statement_*.csv-tiedostot tilikausiarkistoon. Tästä
haettu aineisto on kirjausapuväline. Tiliotteet on ladattava käsin ainakin
tilikauden päättyessä.
"""

import base64
import datetime
import json

import httpx

API_ORIGIN = "https://api.enablebanking.com"

# JWT:n vakiokentät ovat Enable Bankingin määräämät, eivät valittavissa.
JWT_ISSUER = "enablebanking.com"
JWT_AUDIENCE = "api.enablebanking.com"
JWT_LIFETIME_SECONDS = 3600


class EnableBankingError(Exception):
    pass


class EnableBankingAuthError(EnableBankingError):
    """Tunnistautuminen ei kelvannut.

    Erillään yleisestä virheestä, koska korjaus on eri: avain tai
    applicationId on väärin, tai julkista avainta ei ole rekisteröity.
    """


class ApplicationNotActive(EnableBankingError):
    """Sovellus on rekisteröity mutta ei vielä aktivoitu.

    Erillään tunnistautumisvirheestä, koska korjaus on eri: avain ja tunnus
    ovat kunnossa, eikä koodi voi tehdä asialle mitään. Aktivointi tehdään
    kerran Control Panelissa kytkemällä oma tili.
    """


class SessionExpired(EnableBankingError):
    """PSD2-suostumus on vanhentunut ja käyttäjän on tunnistauduttava uudelleen.

    Tämä ei ole vika vaan sääntely: suostumus on määräaikainen. Kutsujan on
    ohjattava käyttäjä selaimeen, ei yritettävä uudelleen.
    """


def _b64url(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=")


def make_jwt(private_key_pem, application_id, now=None, lifetime=JWT_LIFETIME_SECONDS):
    """RS256-token Enable Bankingin vaatimassa muodossa.

    applicationId menee kid-otsakkeeseen, ei hyötykuormaan: sillä palvelin
    tietää, minkä sovelluksen julkisella avaimella allekirjoitus tarkistetaan.
    """
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    # PEM tulee tiedostosta tekstinä mutta cryptography ottaa vain tavuja.
    if isinstance(private_key_pem, str):
        private_key_pem = private_key_pem.encode("utf-8")
    key = serialization.load_pem_private_key(private_key_pem, password=None)

    issued = int((now or datetime.datetime.now(datetime.UTC)).timestamp())
    header = {"typ": "JWT", "alg": "RS256", "kid": application_id}
    payload = {
        "iss": JWT_ISSUER,
        "aud": JWT_AUDIENCE,
        "iat": issued,
        "exp": issued + lifetime,
    }

    def part(obj):
        return _b64url(json.dumps(obj, separators=(",", ":")).encode("utf-8"))

    signing_input = part(header) + b"." + part(payload)
    signature = key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return (signing_input + b"." + _b64url(signature)).decode("ascii")


class EnableBankingClient:
    def __init__(
        self,
        application_id,
        private_key_pem,
        base_url=API_ORIGIN,
        transport=None,
        timeout=30.0,
    ):
        if not application_id:
            raise EnableBankingAuthError("ENABLE_BANKING_APPLICATION_ID puuttuu.")
        if not private_key_pem:
            raise EnableBankingAuthError("Yksityisavainta ei annettu.")

        self.application_id = application_id
        self._private_key_pem = private_key_pem
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"), timeout=timeout, transport=transport
        )

    # -- konteksti ---------------------------------------------------------

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self._client.close()

    # -- sisäinen ----------------------------------------------------------

    def _headers(self):
        token = make_jwt(self._private_key_pem, self.application_id)
        return {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    def _request(self, method, path, **kwargs):
        try:
            r = self._client.request(method, path, headers=self._headers(), **kwargs)
        except httpx.HTTPError as e:
            raise EnableBankingError(f"Yhteysvirhe {path}: {e}") from e

        if r.status_code == 403 and "not active" in r.text.lower():
            raise ApplicationNotActive(
                f"Sovellus {self.application_id} ei ole aktiivinen, joten "
                f"{path} vastaa 403:lla. Avain ja tunnus ovat kunnossa: uusi "
                "sovellus aktivoituu vasta kun oma tili on kytketty siihen "
                "kerran Enable Bankingin Control Panelissa "
                '("Activate by linking accounts").'
            )
        if r.status_code in (401, 403):
            raise EnableBankingAuthError(
                f"Enable Banking hylkäsi tunnistautumisen ({r.status_code}) "
                f"polussa {path}. Tarkista applicationId ja että julkinen avain "
                f"on rekisteröity Control Panelissa. Vastaus: {r.text[:200]}"
            )
        if r.status_code == 422 and "session" in r.text.lower():
            raise SessionExpired(
                f"Istunto ei ole voimassa polussa {path}. PSD2-suostumus on "
                f"määräaikainen; käyttäjän on tunnistauduttava uudelleen. "
                f"Vastaus: {r.text[:200]}"
            )
        if r.status_code >= 400:
            raise EnableBankingError(
                f"Enable Banking palautti {r.status_code} polussa {path}: {r.text[:300]}"
            )
        try:
            return r.json()
        except ValueError as e:
            raise EnableBankingError(f"Kelvoton JSON polussa {path}: {e}") from e

    # -- sovellus ja pankit ------------------------------------------------

    def get_application(self):
        """Sovelluksen tiedot, mm. sallitut redirect_urlit."""
        return self._request("GET", "/application")

    def get_aspsps(self, country=None):
        """Tuetut pankit. country rajaa maahan, esim. "FI"."""
        payload = self._request("GET", "/aspsps")
        aspsps = (payload or {}).get("aspsps") or []
        if country:
            aspsps = [a for a in aspsps if (a.get("country") or "").upper() == country.upper()]
        return aspsps

    def find_aspsp(self, name_contains, country="FI"):
        """Ensimmäinen pankki, jonka nimessä on annettu merkkijono.

        Wise voi esiintyä listalla eri nimellä kuin "Wise", ja
        yritysasiakkuus voi olla oma tietueensa, joten haku on osittainen
        eikä tarkka.
        """
        needle = (name_contains or "").lower()
        for aspsp in self.get_aspsps(country):
            if needle in (aspsp.get("name") or "").lower():
                return aspsp
        return None

    # -- valtuutus ---------------------------------------------------------

    def start_authorization(self, aspsp_name, aspsp_country, redirect_url,
                            valid_days=90, psu_type="business", state=None):
        """Aloittaa valtuutuksen ja palauttaa URLin, joka avataan selaimessa.

        psu_type on oletuksena "business", koska kyse on yritystilistä.
        Väärä arvo johtaa siihen, että pankki näyttää väärät tilit tai ei
        mitään.
        """
        now = datetime.datetime.now(datetime.UTC)
        body = {
            "access": {"valid_until": (now + datetime.timedelta(days=valid_days)).isoformat()},
            "aspsp": {"name": aspsp_name, "country": aspsp_country},
            "state": state or "kirjanpito",
            "redirect_url": redirect_url,
            "psu_type": psu_type,
        }
        return self._request("POST", "/auth", json=body)

    def create_session(self, auth_code):
        """Vaihtaa selaimesta saadun koodin istunnoksi ja tileiksi."""
        return self._request("POST", "/sessions", json={"code": auth_code})

    def get_session(self, session_id):
        return self._request("GET", f"/sessions/{session_id}")

    # -- tilit ja tapahtumat -----------------------------------------------

    def get_balances(self, account_uid):
        return self._request("GET", f"/accounts/{account_uid}/balances")

    def get_transactions(self, account_uid, date_from=None, date_to=None,
                         max_pages=50):
        """Kaikki tapahtumat jaksolta, sivutus purettuna.

        Sivutus on continuation_key-avaimella. Sivumäärä on rajattu, jottei
        rikkinäinen avain jää pyörimään loputtomiin.
        """
        query = {}
        if date_from:
            query["date_from"] = date_from.isoformat() if hasattr(date_from, "isoformat") else date_from
        if date_to:
            query["date_to"] = date_to.isoformat() if hasattr(date_to, "isoformat") else date_to

        collected = []
        for _ in range(max_pages):
            payload = self._request(
                "GET", f"/accounts/{account_uid}/transactions", params=query
            )
            collected.extend((payload or {}).get("transactions") or [])
            continuation = (payload or {}).get("continuation_key")
            if not continuation:
                break
            query["continuation_key"] = continuation
        return collected
