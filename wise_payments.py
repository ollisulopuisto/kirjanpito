"""Ostolaskujen maksaminen Wise-saldosta (integraation Step 3).

TURVALLISUUS: pay_invoice() on oletuksena kuivaharjoittelu. Raha liikkuu vasta
kun kutsuja antaa NIMENOMAISESTI sekä dry_run=False ETTÄ confirm=True. TUI:n
pitää lisäksi kysyä käyttäjältä vahvistus ennen kuin se asettaa confirm=True.

Maksuketju:
  1. POST /v1/accounts                                   saajan IBAN-tili
  2. POST /v3/profiles/{profileId}/quotes                hinta-arvio
  3. POST /v1/transfers                                  siirto + viitenumero
  4. POST /v3/profiles/{profileId}/transfers/{id}/payments   {"type": "BALANCE"}

Vaihe 4 voi vaatia vahvan tunnistautumisen (SCA): Wise vastaa 403 ja antaa
x-2fa-approval-otsakkeessa haasteen, joka allekirjoitetaan RSA-yksityisavaimella
ja lähetetään uudestaan x-signature-otsakkeessa.
"""

import base64
import os
import uuid
from decimal import Decimal

import httpx

from wise_client import WiseAuthError, WiseClient, WiseError


class PaymentNotConfirmed(WiseError):
    """Maksua yritettiin ilman nimenomaista vahvistusta."""


class FundingNotAvailable(WiseError):
    """Wise ei salli siirron maksamista rajapinnan kautta tällä tilillä.

    Wisen oma ohje (payouts for SMBs) sanoo, että henkilökohtaisella
    API-tunnuksella voi luoda saajan, hinta-arvion ja siirron, mutta
    "funding individual transfers and batch groups via API is not supported
    for most countries at this time" - poikkeuksina Yhdysvallat, Kanada,
    Australia, Uusi-Seelanti, Singapore ja Malesia. Suomi ei ole listalla.

    Siirto on tällöin luotu ja kelvollinen; se odottaa maksamista Wisen
    omassa käyttöliittymässä. Maksamaton siirto peruuntuu itsestään noin
    neljässätoista päivässä, joten unohtunut luonnos vanhenee eikä jää
    roikkumaan velkana.

    Erillään ScaSignatureRequiredista, koska korjaus on eri: allekirjoitus
    ei auta, vaan maksu on hyväksyttävä käsin.
    """


class ScaSignatureRequired(WiseError):
    """Wise vaati SCA-allekirjoituksen, mutta avainta ei ole määritetty."""


def _looks_like_funding_refusal(error):
    """Onko virhe alueellinen kielto vai jokin muu.

    Wise ei dokumentoi tälle omaa virhekoodia, joten tunnistus perustuu
    tilakoodiin ja vastauksen sanamuotoon. Epävarmassa tapauksessa
    palautetaan False, jolloin virhe nousee sellaisenaan eikä sitä
    selitetä väärin.
    """
    status = getattr(error, "status_code", None)
    if status not in (400, 401, 403, 404, 405, 422):
        return False
    body = (getattr(error, "body", "") or str(error)).lower()
    needles = (
        "not supported",
        "not available",
        "not permitted",
        "not allowed",
        "unsupported",
        "psd2",
        "funding",
    )
    return any(n in body for n in needles)


def derive_transaction_id(invoice):
    """Laskusta johdettu idempotenssiavain.

    Wise ohittaa saman customerTransactionId:n toisella kerralla, joten
    kesken katkennut maksu voidaan uusia ilman että se maksetaan kahdesti.
    Tämä toimii vain jos avain on sama joka yrityksellä: satunnainen uuid4
    antaisi joka kutsulla eri avaimen, jolloin uusinta loisi toisen siirron
    juuri siinä tilanteessa, jota vastaan avaimen on tarkoitus suojata.

    Sama lasku tuottaa saman avaimen ajokerrasta ja koneesta riippumatta.
    """
    seed = "|".join(
        [
            (invoice.invoice_number or "").strip(),
            (invoice.iban or "").replace(" ", "").strip(),
            f"{Decimal(str(invoice.total_amount)):.2f}",
            (invoice.currency or "EUR").upper(),
        ]
    )
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "urn:kirjanpito:wise-payment:" + seed))


def make_signer(private_key_path):
    """Palauttaa funktion, joka allekirjoittaa SCA-haasteen.

    cryptography tuodaan vasta täällä, jotta muut integraatiot toimivat
    ilman sitä; avain tarvitaan vain saldosta maksettaessa.
    """
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
    except ImportError as e:  # pragma: no cover - riippuu ympäristöstä
        raise ScaSignatureRequired(
            "SCA-allekirjoitus vaatii cryptography-paketin: uv sync tai "
            "pip install cryptography."
        ) from e

    # Polku voi tulla .env-tiedostosta kotihakemistolyhenteenä.
    private_key_path = os.path.abspath(os.path.expanduser(private_key_path))
    with open(private_key_path, "rb") as f:
        key = serialization.load_pem_private_key(f.read(), password=None)

    def sign(challenge):
        signature = key.sign(
            challenge.encode("utf-8"),
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
        return base64.b64encode(signature).decode("ascii")

    return sign


class WisePaymentClient(WiseClient):
    def __init__(self, *args, signer=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.signer = signer

    # -- sisäinen ----------------------------------------------------------

    def _post(self, path, payload, headers=None):
        # Maksupolulla ei ole uudelleenyritystä: 5xx voi tarkoittaa että pyyntö
        # meni perille mutta vastaus katosi, jolloin uusinta maksaisi kahdesti.
        try:
            r = self._client.post(path, json=payload, headers=headers or {})
        except httpx.HTTPError as e:
            raise WiseError(f"Yhteysvirhe {path}: {e}") from e

        if r.status_code in (401, 403):
            challenge = r.headers.get("x-2fa-approval")
            if challenge:
                return ("SCA", challenge)
            raise WiseAuthError(
                f"Wise hylkäsi tunnistautumisen ({r.status_code}) polussa {path}."
            )
        if r.status_code >= 400:
            err = WiseError(
                f"Wise palautti {r.status_code} polussa {path}: {r.text[:200]}"
            )
            err.status_code = r.status_code
            err.body = r.text[:500]
            raise err
        try:
            return r.json()
        except ValueError as e:
            raise WiseError(f"Kelvoton JSON polussa {path}: {e}") from e

    def _post_signed(self, path, payload, what):
        """POST, joka osaa vastata Wisen SCA-haasteeseen.

        Aiemmin vain fund_transfer allekirjoitti haasteen, joten muut vaiheet
        kaatuivat vaikka avain oli määritetty.
        """
        result = self._post(path, payload)
        if not isinstance(result, tuple):
            return result

        _, challenge = result
        if not self.signer:
            raise ScaSignatureRequired(
                f"{what} vaati vahvan tunnistautumisen. Aseta "
                "WISE_PRIVATE_KEY_PATH .env-tiedostoon ja rekisteröi julkinen "
                "avain Wise-hallinnassa."
            )

        signature = self.signer(challenge)
        result = self._post(
            path,
            payload,
            headers={"x-2fa-approval": challenge, "x-signature": signature},
        )
        if isinstance(result, tuple):
            raise ScaSignatureRequired(
                f"Wise hylkäsi SCA-allekirjoituksen ({what}). Tarkista että "
                "julkinen avain on rekisteröity ja vastaa yksityisavainta."
            )
        return result

    # -- maksuketjun vaiheet ----------------------------------------------

    def create_recipient(self, account_holder_name, iban, currency="EUR"):
        pid = self._require_profile()
        result = self._post_signed(
            "/v1/accounts",
            {
                "currency": currency,
                "type": "iban",
                "profile": pid,
                "accountHolderName": account_holder_name,
                "details": {"iban": iban},
            },
            "Saajan luonti",
        )
        return result.get("id")

    def create_quote(self, target_amount, source_currency="EUR", target_currency="EUR"):
        pid = self._require_profile()
        return self._post_signed(
            f"/v3/profiles/{pid}/quotes",
            {
                "sourceCurrency": source_currency,
                "targetCurrency": target_currency,
                "targetAmount": float(Decimal(str(target_amount))),
                # Ilman tätä Wise hinnoittelee pankkisiirtona tehtävän
                # katteen (0,95 €); saldosta maksettu EUR-siirto on maksuton.
                "preferredPayIn": "BALANCE",
            },
            "Hinta-arvio",
        )

    def create_transfer(
        self, target_account, quote_id, reference, customer_transaction_id=None
    ):
        # customerTransactionId on Wisen idempotenssiavain: sama arvo estää
        # saman maksun syntymisen kahdesti, jos kutsu uusitaan. Satunnainen
        # uuid4 kelpaa vain kertaluonteiseen kutsuun - pay_invoice() johtaa
        # avaimen laskusta, jotta uusinta osuu samaan siirtoon.
        result = self._post_signed(
            "/v1/transfers",
            {
                "targetAccount": target_account,
                "quoteUuid": quote_id,
                "customerTransactionId": customer_transaction_id or str(uuid.uuid4()),
                "details": {"reference": reference or ""},
            },
            "Siirron luonti",
        )
        return result.get("id")

    def fund_transfer(self, transfer_id):
        """Veloittaa siirron Wise-saldosta. Tämä siirtää oikeaa rahaa.

        Jos Wise kieltäytyy siksi, ettei maksaminen rajapinnan kautta ole
        tällä tilillä käytettävissä, nostetaan FundingNotAvailable eikä
        yleistä WiseErroria: siirto on olemassa ja kelvollinen, ja korjaus
        on hyväksyä se Wisessä käsin - ei yrittää uudelleen.
        """
        pid = self._require_profile()
        path = f"/v3/profiles/{pid}/transfers/{transfer_id}/payments"
        try:
            return self._post_signed(path, {"type": "BALANCE"}, "Saldosta maksaminen")
        except WiseError as e:
            if _looks_like_funding_refusal(e):
                raise FundingNotAvailable(
                    f"Wise ei salli siirron {transfer_id} maksamista rajapinnan "
                    f"kautta tällä tilillä. Siirto on luotu ja odottaa hyväksyntää "
                    f"Wisen käyttöliittymässä. Wisen vastaus: {getattr(e, 'body', '') or e}"
                ) from e
            raise

    # -- korkean tason maksu ----------------------------------------------

    def pay_invoice(self, invoice, dry_run=True, confirm=False,
                    customer_transaction_id=None, fund=False):
        """Valmistelee ostolaskun maksun. Oletuksena vain kuivaharjoittelu.

        Raha liikkuu vain jos dry_run=False JA confirm=True.

        fund kertoo, mitä tehdään viimeiselle vaiheelle:

          False   ei yritetä maksaa; luodaan siirto hyväksyttäväksi. Tämä
                  on oletus, koska maksaminen rajapinnan kautta ei ole
                  tällä tilillä käytettävissä - yritys hylättäisiin
                  varmasti, ja hylätty allekirjoitus lokissa näyttäisi
                  vialta vaikka kyse on rajauksesta.
          "auto"  yritetään maksaa; jos Wise ei salli sitä, palautetaan
                  siirto hyväksyntää odottavana
          True    yritetään maksaa ja nostetaan poikkeus jos ei onnistu

        Odottava siirto näkyy Wisen sovelluksessa tehtävänä ("Waiting for
        you to pay"), jossa sen voi hyväksyä. Hyväksyntä on siis Wisen
        vahvistama vaihe eikä pelkkä oma sopimuksemme, ja maksamaton siirto
        peruuntuu itsestään noin neljässätoista päivässä.
        """
        name = (invoice.supplier_name or "").strip()
        iban = (invoice.iban or "").replace(" ", "").strip()
        # str():n kautta, jottei rahamäärä kulje floatin binääriesityksen
        # läpi: Decimal(3.51) on 3.5099999..., Decimal("3.51") on 3.51.
        amount = None if invoice.total_amount is None else Decimal(str(invoice.total_amount))
        currency = (invoice.currency or "EUR").upper()

        # Tarkistukset ennen yhtäkään verkkokutsua.
        if not iban:
            raise WiseError(
                f"Laskulta {invoice.invoice_number or '?'} puuttuu IBAN; ei voi maksaa."
            )
        if not name:
            raise WiseError("Saajan nimi puuttuu; Wise vaatii accountHolderName-kentän.")
        if amount is None or amount <= Decimal("0.00"):
            raise WiseError(f"Maksusumma on {amount}; ei makseta.")
        if currency != "EUR":
            raise WiseError(
                f"Saldosta maksaminen on toteutettu vain EUR-laskuille, oli {currency}."
            )

        plan = {
            "invoice_number": invoice.invoice_number,
            "recipient_name": name,
            "iban": iban,
            "reference": invoice.reference_number,
            "amount": amount,
            "currency": currency,
            "dry_run": bool(dry_run),
            "funded": False,
            # True kun siirto on luotu mutta odottaa hyväksyntää Wisessä.
            "awaiting_approval": False,
            "recipient_id": None,
            "quote_id": None,
            "transfer_id": None,
            # Johdetaan laskusta, jotta uusintayritys osuu samaan siirtoon
            # eikä maksa toista kertaa.
            "customer_transaction_id": customer_transaction_id
            or derive_transaction_id(invoice),
        }

        if dry_run:
            return plan

        if not confirm:
            raise PaymentNotConfirmed(
                f"Maksua {amount} {currency} saajalle {name} ei vahvistettu. "
                "Kutsu pay_invoice(..., dry_run=False, confirm=True) vasta kun "
                "käyttäjä on hyväksynyt maksun."
            )

        try:
            plan["recipient_id"] = self.create_recipient(name, iban, currency)
            quote = self.create_quote(amount, currency, currency)
            plan["quote_id"] = quote.get("id")
            plan["transfer_id"] = self.create_transfer(
                plan["recipient_id"],
                plan["quote_id"],
                invoice.reference_number,
                customer_transaction_id=plan["customer_transaction_id"],
            )
            if fund is False:
                plan["awaiting_approval"] = True
                return plan
            try:
                plan["payment"] = self.fund_transfer(plan["transfer_id"])
            except FundingNotAvailable:
                if fund != "auto":
                    raise
                # Siirto on luotu ja kelvollinen; se odottaa hyväksyntää
                # Wisen sovelluksessa. Tämä ei ole virhe vaan se, miten
                # maksu etenee tällä tilillä.
                plan["awaiting_approval"] = True
                return plan
        except WiseError as e:
            # Ketju voi katketa vasta kun saaja, hinta-arvio ja siirto ovat jo
            # syntyneet Wiseen. Ilman tätä kutsuja menettäisi transfer_id:n
            # eikä voisi jatkaa tai perua roikkumaan jäänyttä siirtoa.
            e.plan = plan
            raise

        plan["funded"] = True
        return plan


REVIEW_URL = "https://wise.com/transactions/activities/by-resource/TRANSFER/{id}"


def create_draft(supplier, iban, amount, reference, invoice_number="", currency="EUR"):
    """Maksuluonnos Wiseen hyväksyttäväksi: saaja, summa ja viite valmiina, ei makseta.

    Luonnos näkyy Wisen etusivulla tehtävänä "Waiting for you to pay"
    (todettu 7.12.2026 siirrolla 2542303187: viite säilyi, saldosta maksu
    maksuton). Sama lasku antaa saman idempotenssiavaimen, joten toinen
    painallus ei luo toista siirtoa. Palauttaa pay_invoice()-suunnitelman ja
    review_url:n.
    """
    from types import SimpleNamespace

    from config import get_secret, load_dotenv

    load_dotenv()
    invoice = SimpleNamespace(
        supplier_name=supplier, iban=iban, total_amount=amount, currency=currency,
        reference_number=reference or "", invoice_number=invoice_number or "",
    )
    with WisePaymentClient(
        token=get_secret("WISE_API_TOKEN"),
        profile_id=get_secret("WISE_PROFILE_ID", required=False) or None,
    ) as client:
        if not client.profile_id:
            client.profile_id = client.get_business_profile_id()
        plan = client.pay_invoice(invoice, dry_run=False, confirm=True, fund=False)
    plan["review_url"] = REVIEW_URL.format(id=plan["transfer_id"])
    return plan


def _name_tokens(text):
    return {t for t in str(text or "").lower().replace("-", " ").split() if t}


def create_owner_draft(amount, reference, customer_transaction_id, owner_name):
    """Maksuluonnos osakkaan omalle tilille Wisen tallennettuun saajaan.

    Saaja haetaan nimellä Wisen saajista (esim. palkanmaksussa käytetty
    "Matti Esimerkki"), jottei sovellus käsittele osakkaan IBANia lainkaan.
    Kelpaa saaja, jonka kaikki nimen osat löytyvät osakkaan nimestä.
    """
    from config import get_secret, load_dotenv

    load_dotenv()
    owner = _name_tokens(owner_name)
    with WisePaymentClient(
        token=get_secret("WISE_API_TOKEN"),
        profile_id=get_secret("WISE_PROFILE_ID", required=False) or None,
    ) as client:
        if not client.profile_id:
            client.profile_id = client.get_business_profile_id()
        accounts = client._get("/v2/accounts", params={"profile": client.profile_id, "currency": "EUR"})
        items = accounts.get("content", []) if isinstance(accounts, dict) else (accounts or [])
        match = [
            a for a in items
            if a.get("active", True)
            and _name_tokens((a.get("name") or {}).get("fullName") or a.get("accountHolderName"))
            and _name_tokens((a.get("name") or {}).get("fullName") or a.get("accountHolderName")) <= owner
        ]
        if not match:
            raise WiseError(
                f"Wisestä ei löytynyt saajaa nimellä {owner_name}. Lähetä itsellesi kerran "
                "rahaa Wisessä, niin saaja tallentuu."
            )
        quote = client.create_quote(amount)
        transfer_id = client.create_transfer(match[0]["id"], quote["id"], reference, customer_transaction_id)
    return {
        "transfer_id": transfer_id,
        "amount": Decimal(str(amount)),
        "currency": "EUR",
        "reference": reference,
        "customer_transaction_id": customer_transaction_id,
        "review_url": REVIEW_URL.format(id=transfer_id),
    }
