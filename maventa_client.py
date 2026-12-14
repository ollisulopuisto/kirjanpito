"""Maventa AutoX (AX) API -asiakas: saapuvien verkkolaskujen nouto.

Päätepisteet on tarkistettu Maventan dokumentaatiosta. integration_plan.md
kuvasi rajapinnan v2:na polussa /api/v2 - se ei pidä paikkaansa:

  suunnitelma                        todellinen
  POST /oauth/token                  POST /oauth2/token  (multipart/form-data)
  GET  /invoices/incoming            GET  /v1/invoices?direction=RECEIVED
  GET  /invoices/{id}/finvoice       GET  /v1/invoices/{id}/files/{file_id}
  GET  /invoices/{id}/pdf            GET  /v1/invoices/{id}/files/{file_id}
  POST /invoices                     POST /v1/invoices        (Step 5)
"""

import os
import re
import time
from datetime import datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

import httpx

from finvoice_parser import parse_finvoice
from models import IncomingInvoice

PRODUCTION_BASE_URL = "https://ax.maventa.com"
STAGE_BASE_URL = "https://ax-stage.maventa.com"

DEFAULT_SCOPE = "eui"

# Laskulistauksen sivukoko ja yläraja sivuille: raja estää loputtoman
# silmukan, jos palvelin ilmoittaisi sivumäärän väärin.
LIST_PAGE_SIZE = 100
MAX_LIST_PAGES = 1000


class MaventaError(Exception):
    """Maventa-rajapinnan virhe."""


class MaventaAuthError(MaventaError):
    """Tunnukset puuttuvat tai ne hylättiin."""


class MaventaUncertainError(MaventaError):
    """Lähetys katkesi niin, ettei tiedetä ottiko Maventa laskun vastaan."""


def _safe_filename(value, fallback="lasku"):
    value = (value or "").strip() or fallback
    return re.sub(r"[^A-Za-z0-9._-]+", "_", value)[:80]


def sender_name(meta):
    """Toimittajan nimi laskun metatiedoista.

    AutoXChange-skeemassa (Invoices_HttpApi_Entities_InvoiceSenderParty)
    lähettäjä on oma olionsa: sender.name, sender.bid (Y-tunnus), sender.eia
    (verkkolaskuosoite) ja sender.country. Litteää sender_name-kenttää ei ole
    olemassa, joten sitä lukenut koodi sai aina None.
    """
    sender = (meta or {}).get("sender")
    if isinstance(sender, dict):
        return sender.get("name")
    return None


def invoice_from_metadata(meta):
    """Rakentaa IncomingInvoicen pelkistä laskun metatiedoista.

    Verkkolaskun mukana tulee valmiina se, mitä PDF:stä muuten yritettäisiin
    arvata: numero, viite, päivä, eräpäivä, summa ja lähettäjän Y-tunnus.
    """
    meta = meta or {}
    sender = meta.get("sender") if isinstance(meta.get("sender"), dict) else {}

    def _date(value):
        if not isinstance(value, str) or not value:
            return None
        try:
            return datetime.strptime(value[:10], "%Y-%m-%d").date()
        except ValueError:
            return None

    def _dec(value):
        if value is None:
            return None
        try:
            return Decimal(str(value))
        except (InvalidOperation, ValueError):
            return None

    # Nimistä huolimatta sum on veroton ja sum_tax verollinen summa. Oikeassa
    # Elisan laskussa sum = 25,48 ja sum_tax = 31,98 (ALV 25,5 %), ja
    # Maventan käyttöliittymän "Gross amount" näyttää 31,98. Laskun
    # loppusumma on verollinen, joten se otetaan sum_taxista.
    net = _dec(meta.get("sum"))
    gross = _dec(meta.get("sum_tax"))
    # ALV vain kun molemmat tiedetään; ilman sum_taxia se on tuntematon, ei nolla.
    vat = gross - net if gross is not None and net is not None else None
    if gross is None:
        gross = net

    return IncomingInvoice(
        supplier_name=sender.get("name"),
        supplier_y_tunnus=sender.get("bid"),
        invoice_number=meta.get("number"),
        reference_number=meta.get("reference"),
        invoice_date=_date(meta.get("date")),
        due_date=_date(meta.get("date_due")),
        total_amount=gross if gross is not None else Decimal("0.00"),
        vat_amount=vat,
        currency=(meta.get("currency") or "EUR"),
    )


class MaventaClient:
    def __init__(
        self,
        client_id,
        client_secret,
        vendor_api_key,
        base_url=PRODUCTION_BASE_URL,
        scope=DEFAULT_SCOPE,
        transport=None,
        timeout=60.0,
        max_retries=3,
        backoff=0.5,
    ):
        if not (client_id and client_secret and vendor_api_key):
            raise MaventaAuthError(
                "MAVENTA_CLIENT_ID, MAVENTA_CLIENT_SECRET ja MAVENTA_VENDOR_API_KEY "
                "ovat kaikki pakollisia."
            )
        self.client_id = client_id
        self.client_secret = client_secret
        self.vendor_api_key = vendor_api_key
        self.scope = scope
        self.base_url = base_url.rstrip("/")
        self.max_retries = max_retries
        self.backoff = backoff
        self._token = None
        self._token_expires_at = 0.0
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=timeout,
            transport=transport,
        )

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self._client.close()

    # -- autentikointi -----------------------------------------------------

    def get_token(self, force=False):
        """OAuth2 client_credentials. Token pidetään muistissa vanhenemiseen asti."""
        if not force and self._token and time.monotonic() < self._token_expires_at:
            return self._token

        # Maventa odottaa multipart/form-data -kentät, ei JSONia.
        fields = {
            "grant_type": (None, "client_credentials"),
            "client_id": (None, self.client_id),
            "client_secret": (None, self.client_secret),
            "vendor_api_key": (None, self.vendor_api_key),
            "scope": (None, self.scope),
        }
        try:
            r = self._client.post("/oauth2/token", files=fields)
        except httpx.HTTPError as e:
            raise MaventaError(f"Yhteysvirhe tokenia haettaessa: {e}") from e

        if r.status_code in (400, 401, 403):
            # Vastauksen runkoa ei toisteta: token-haussa se voi kaiuttaa
            # lähetetyt kentät, ja virheilmoitus päätyy lokiin.
            raise MaventaAuthError(
                f"Maventa hylkäsi tunnukset ({r.status_code}). Tarkista "
                "MAVENTA_CLIENT_ID / _SECRET / _VENDOR_API_KEY."
            )
        if r.status_code >= 400:
            raise MaventaError(f"Token-haku epäonnistui ({r.status_code}): {r.text[:200]}")

        try:
            payload = r.json()
        except ValueError as e:
            raise MaventaError(f"Token-vastaus ei ollut JSONia: {e}") from e

        token = payload.get("access_token")
        if not token:
            raise MaventaAuthError(f"Vastauksesta puuttui access_token: {payload}")

        # Uusitaan minuutti ennen varsinaista vanhenemista.
        expires_in = payload.get("expires_in") or 3600
        try:
            expires_in = float(expires_in)
        except (TypeError, ValueError):
            expires_in = 3600.0
        self._token = token
        self._token_expires_at = time.monotonic() + max(0.0, expires_in - 60)
        return token

    # -- sisäinen ----------------------------------------------------------

    def _request(self, method, path, idempotent=True, **kwargs):
        """Pyyntö uudelleenyrityksineen.

        idempotent=False (laskun lähetys) ei yritä uudelleen yhteysvirheen tai
        5xx-vastauksen jälkeen: Maventa on voinut jo ottaa laskun vastaan, ja
        uusi yritys lähettäisi asiakkaalle saman laskun toiseen kertaan.
        401/403 ja 429 tarkoittavat, ettei pyyntöä käsitelty, joten ne
        yritetään uudelleen aina.
        """
        last = None
        base_headers = dict(kwargs.pop("headers", {}) or {})
        for attempt in range(self.max_retries):
            headers = dict(base_headers)
            headers["Authorization"] = f"Bearer {self.get_token()}"
            try:
                r = self._client.request(method, path, headers=headers, **kwargs)
            except httpx.HTTPError as e:
                if not idempotent:
                    raise MaventaUncertainError(
                        f"Yhteysvirhe {path}: {e}. Lähetyksen tila on epävarma - "
                        "tarkista Maventasta ennen uutta yritystä."
                    ) from e
                last = MaventaError(f"Yhteysvirhe {path}: {e}")
                self._sleep(attempt)
                continue

            if r.status_code in (401, 403):
                # Token saattoi vanheta kesken; yritetään kerran uudella.
                if attempt == 0:
                    self.get_token(force=True)
                    continue
                raise MaventaAuthError(
                    f"Maventa hylkäsi pyynnön ({r.status_code}) polussa {path}."
                )
            if r.status_code >= 500 and not idempotent:
                raise MaventaUncertainError(
                    f"Maventa palautti {r.status_code} polussa {path}. Lähetyksen "
                    "tila on epävarma - tarkista Maventasta ennen uutta yritystä."
                )
            if r.status_code == 429 or r.status_code >= 500:
                last = MaventaError(f"Maventa palautti {r.status_code} polussa {path}")
                self._sleep(attempt)
                continue
            if r.status_code >= 400:
                raise MaventaError(
                    f"Maventa palautti {r.status_code} polussa {path}: {r.text[:200]}"
                )
            return r

        raise last or MaventaError(f"Maventa-kutsu epäonnistui: {path}")

    def _sleep(self, attempt):
        if self.backoff:
            time.sleep(self.backoff * (2**attempt))

    # -- laskut ------------------------------------------------------------

    def _list_page(self, query):
        r = self._request("GET", "/v1/invoices", params=query)
        try:
            data = r.json()
        except ValueError as e:
            raise MaventaError(f"Laskulistaus ei ollut JSONia: {e}") from e
        if isinstance(data, dict):
            data = data.get("invoices", [])
        if not isinstance(data, list):
            raise MaventaError(
                f"Laskulistaus oli odottamatonta muotoa: {type(data).__name__}"
            )
        try:
            total_pages = int(r.headers.get("x-total-pages", ""))
        except ValueError:
            total_pages = None
        return data, total_pages

    def list_incoming_invoices(self, **params):
        """Kaikki saapuneet laskut, kaikki sivut.

        Vastaus on sivutettu (x-total-pages, x-next-page), uusin ensin.
        Pelkkä ensimmäinen sivu jättäisi vanhimmat laskut hiljaa noutamatta.
        Jos kutsuja antaa page-parametrin, haetaan vain se sivu.
        """
        query = {"direction": "RECEIVED", "per_page": LIST_PAGE_SIZE}
        query.update(params)
        if "page" in params:
            return self._list_page(query)[0]

        invoices = []
        page = 1
        while True:
            query["page"] = page
            data, total_pages = self._list_page(query)
            invoices.extend(data)
            if not data:
                break
            if total_pages is not None:
                if page >= total_pages:
                    break
            elif len(data) < int(query["per_page"]):
                break
            if page >= MAX_LIST_PAGES:
                raise MaventaError(
                    f"Laskulistaus ylitti {MAX_LIST_PAGES} sivua; keskeytetään."
                )
            page += 1
        return invoices

    def get_invoice(self, invoice_id):
        r = self._request("GET", f"/v1/invoices/{invoice_id}")
        try:
            return r.json()
        except ValueError as e:
            raise MaventaError(f"Laskun {invoice_id} tiedot eivät olleet JSONia: {e}") from e

    def download_file(self, invoice_id, file_id):
        return self._request("GET", f"/v1/invoices/{invoice_id}/files/{file_id}").content

    def download_finvoice(self, invoice_id, invoice=None):
        """Laskun sisältö Finvoice 3.0:na.

        Sisältö ei ole files-listassa: siellä ovat vain liitteet (type
        ATTACHMENT), ja useimmilla laskuilla lista on tyhjä. Maventa muuntaa
        laskun pyydettyyn muotoon, vaikka se olisi saapunut TEAPPS30:nä.
        `invoice` hyväksytään yhteensopivuuden vuoksi, mutta sitä ei tarvita.
        """
        r = self._request(
            "GET", f"/v1/invoices/{invoice_id}", params={"return_format": "FINVOICE30"}
        )
        content = r.content
        if not content or not content.lstrip().startswith(b"<"):
            ctype = r.headers.get("content-type", "")
            raise MaventaError(
                f"Laskun {invoice_id} Finvoice-vastaus ei ollut XML:ää ({ctype})."
            )
        return content

    def download_pdf(self, invoice_id, invoice=None):
        """Laskun kuva PDF:nä: lähettäjän oma, tai Maventan muodostama.

        Kuva ei ole files-listassa, vaan se pyydetään return_formatilla
        ORIGINAL_OR_GENERATED_IMAGE. (return_format=PDF ei ole kelvollinen
        arvo: 400 invalid_format.) `invoice` hyväksytään yhteensopivuuden
        vuoksi, mutta sitä ei tarvita.
        """
        r = self._request(
            "GET",
            f"/v1/invoices/{invoice_id}",
            params={"return_format": "ORIGINAL_OR_GENERATED_IMAGE"},
        )
        content = r.content
        if not content.startswith(b"%PDF"):
            ctype = r.headers.get("content-type", "")
            raise MaventaError(f"Laskun {invoice_id} kuva ei ollut PDF:ää ({ctype}).")
        return content

    # -- lähtevät laskut (Step 5) -----------------------------------------

    def send_invoice(self, finvoice_xml, filename="invoice.xml", invoice_format="FINVOICE30"):
        """Lähettää Finvoice 3.0 -myyntilaskun verkkolaskuverkkoon.

        Maventa valitsee reitin (verkkolasku, sähköposti tai tulostuspalvelu)
        vastaanottajan tietojen perusteella.
        """
        if isinstance(finvoice_xml, str):
            finvoice_xml = finvoice_xml.encode("utf-8")
        files = {
            "file": (filename, finvoice_xml, "application/xml"),
            "format": (None, invoice_format),
        }
        r = self._request("POST", "/v1/invoices", idempotent=False, files=files)
        try:
            return r.json()
        except ValueError as e:
            raise MaventaError(f"Lähetysvastaus ei ollut JSONia: {e}") from e

    def get_invoice_status(self, invoice_id):
        """SENT / DELIVERED / REJECTED / ... Maventan tilakoodi."""
        return (self.get_invoice(invoice_id) or {}).get("status")

    def save_incoming_invoices(self, target_dir, skip_existing=True, **params):
        """Noutaa saapuvat laskut ja tallentaa XML:n ja PDF:n `target_dir`iin.

        Palauttaa listan sanakirjoja: invoice (IncomingInvoice), xml_path,
        pdf_path ja raaka metadata. Yksittäisen laskun virhe ei keskeytä muita.
        """
        os.makedirs(target_dir, exist_ok=True)
        results = []

        for meta in self.list_incoming_invoices(**params):
            invoice_id = meta.get("id")
            if not invoice_id:
                continue
            number = _safe_filename(meta.get("number") or invoice_id)
            supplier = _safe_filename(sender_name(meta) or "toimittaja")
            stem = f"{number}_{supplier}"

            xml_path = os.path.join(target_dir, f"{stem}.xml")
            pdf_path = os.path.join(target_dir, f"{stem}.pdf")
            if skip_existing and os.path.exists(xml_path):
                continue

            try:
                xml_bytes = self.download_finvoice(invoice_id, invoice=meta)
                parsed = parse_finvoice(xml_bytes)
            except (MaventaError, ValueError) as e:
                results.append({"id": invoice_id, "error": str(e), "raw": meta})
                continue

            with open(xml_path, "wb") as f:
                f.write(xml_bytes)

            saved_pdf = None
            try:
                pdf_bytes = self.download_pdf(invoice_id, invoice=meta)
                if pdf_bytes:
                    with open(pdf_path, "wb") as f:
                        f.write(pdf_bytes)
                    saved_pdf = pdf_path
            except MaventaError:
                pass  # PDF on vain kuvallinen liite; XML riittää kirjaukseen

            parsed.file_path = xml_path
            results.append(
                {
                    "id": invoice_id,
                    "invoice": parsed,
                    "xml_path": xml_path,
                    "pdf_path": saved_pdf,
                    "raw": meta,
                }
            )

        return results


def client_from_env(**kwargs):
    """Build a MaventaClient from .env / environment credentials."""
    from config import MissingCredential, get_secret, load_dotenv

    try:
        load_dotenv()
    except (OSError, ValueError) as exc:
        raise MaventaAuthError(f".env-tiedostoa ei voitu lukea: {exc}") from exc
    try:
        client_id = get_secret("MAVENTA_CLIENT_ID")
        client_secret = get_secret("MAVENTA_CLIENT_SECRET")
        vendor_api_key = get_secret("MAVENTA_VENDOR_API_KEY")
    except MissingCredential as exc:
        raise MaventaAuthError(str(exc)) from exc

    base_url = get_secret("MAVENTA_BASE_URL", required=False) or PRODUCTION_BASE_URL
    parsed = urlsplit(base_url)
    if parsed.scheme != "https" or not parsed.netloc:
        # Tunnukset kulkevat token-haussa selväkielisinä lomakekenttinä.
        raise MaventaAuthError(
            f"MAVENTA_BASE_URL:n pitää olla https-osoite, ei {base_url!r}."
        )
    return MaventaClient(
        client_id=client_id,
        client_secret=client_secret,
        vendor_api_key=vendor_api_key,
        base_url=base_url,
        **kwargs,
    )

