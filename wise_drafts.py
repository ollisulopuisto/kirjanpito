"""Wisen avoimet maksuluonnokset: luotu rajapinnasta, ei vielä maksettu.

Henkilökohtainen tunnus ei saa maksaa siirtoa EU:ssa, joten sovellus luo
siirron (wise_payments.create_draft) ja käyttäjä maksaa sen Wisessä. Tämä
moduuli hakee luonnokset, joiden tila on incoming_payment_waiting, ja
tallettaa ne, jotta Etusivu näyttää ne heti eikä odota verkkoa.

Luonnos yhdistetään ostolaskuun customerTransactionId:llä, jonka
wise_payments.derive_transaction_id johtaa laskusta. Sama lasku antaa aina
saman avaimen, joten yhdistäminen ei tarvitse omaa kirjanpitoa.

Wise peruu maksamattoman siirron itsestään; sovelluksessa oletetaan 14 päivää
(Wisen ohjeiden mukaan "noin"), joten päivämäärä on arvio.
"""

from __future__ import annotations

import datetime as dt
import json
import os
from decimal import Decimal

from wise_client import WiseError

WAITING = "incoming_payment_waiting"
EXPIRY_DAYS = 14
FETCH_AFTER_SECONDS = 6 * 3600


def _path() -> str:
    config_home = os.environ.get("XDG_CONFIG_HOME") or "~/.config"
    return os.path.join(os.path.expanduser(config_home), "kirjanpito", "wise_luonnokset.json")


def _created(value) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00").replace(" ", "T"))
    except ValueError:
        return None


def from_transfer(t: dict, recipient: str = "") -> dict:
    details = t.get("details") or {}
    return {
        "id": t.get("id"),
        "created": str(t.get("created") or ""),
        "recipient": recipient,
        "amount": str(t.get("targetValue") if t.get("targetValue") is not None else ""),
        "currency": t.get("targetCurrency") or "EUR",
        "reference": details.get("reference") or t.get("reference") or "",
        "customer_transaction_id": t.get("customerTransactionId") or "",
    }


def fetch(client) -> list[dict]:
    """Avoimet luonnokset rajapinnasta (GET /v1/transfers, ei vaadi SCA:ta)."""
    pid = client._require_profile()
    transfers = client._get(
        "/v1/transfers", params={"profile": pid, "status": WAITING, "limit": 100, "offset": 0}
    ) or []
    names: dict = {}
    out = []
    for t in transfers:
        if t.get("status") != WAITING:
            continue
        account = t.get("targetAccount")
        if account and account not in names:
            try:
                acc = client._get(f"/v1/accounts/{account}") or {}
            except WiseError:  # nimi on vain näyttöä varten
                acc = {}
            names[account] = acc.get("accountHolderName") or (acc.get("name") or {}).get("fullName") or ""
        out.append(from_transfer(t, names.get(account, "")))
    out.sort(key=lambda d: d["created"], reverse=True)
    return out


def fetch_and_save() -> dict:
    from config import get_secret, load_dotenv
    from wise_client import WiseClient

    load_dotenv()
    with WiseClient(
        token=get_secret("WISE_API_TOKEN"),
        profile_id=get_secret("WISE_PROFILE_ID", required=False) or None,
    ) as client:
        if not client.profile_id:
            client.profile_id = client.get_business_profile_id()
        drafts = fetch(client)
    state = {"fetched": dt.datetime.now().isoformat(timespec="seconds"), "drafts": drafts}
    save(state)
    return state


def save(state: dict, path: str | None = None) -> None:
    from paths import atomic_write

    path = path or _path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    atomic_write(path, json.dumps(state, ensure_ascii=False, indent=2))


def load(path: str | None = None) -> dict:
    try:
        with open(path or _path(), encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        return {"fetched": None, "drafts": []}
    return state if isinstance(state, dict) else {"fetched": None, "drafts": []}


def remember(plan: dict, recipient: str, path: str | None = None) -> None:
    """Juuri luotu luonnos talteen heti, ennen seuraavaa hakua."""
    state = load(path)
    drafts = [d for d in state.get("drafts") or [] if d.get("id") != plan.get("transfer_id")]
    drafts.insert(0, {
        "id": plan.get("transfer_id"),
        "created": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "recipient": recipient,
        "amount": str(plan.get("amount") or ""),
        "currency": plan.get("currency") or "EUR",
        "reference": plan.get("reference") or "",
        "customer_transaction_id": plan.get("customer_transaction_id") or "",
    })
    state["drafts"] = drafts
    save(state, path)


def age_seconds(state: dict, now: dt.datetime | None = None) -> float | None:
    fetched = _created(state.get("fetched")) if state.get("fetched") else None
    if fetched is None:
        return None
    now = now or dt.datetime.now(fetched.tzinfo)
    return (now - fetched).total_seconds()


def expires_on(draft: dict) -> dt.date | None:
    created = _created(draft.get("created"))
    return (created + dt.timedelta(days=EXPIRY_DAYS)).date() if created else None


def review_url(draft: dict) -> str:
    from wise_payments import REVIEW_URL

    return REVIEW_URL.format(id=draft["id"])


def by_transaction_id(drafts) -> dict[str, dict]:
    return {d["customer_transaction_id"]: d for d in drafts or [] if d.get("customer_transaction_id")}


def draft_for_invoice(item: dict, index: dict[str, dict]) -> dict | None:
    """Ostolaskun (dashboard-item) avoin luonnos, jos sellainen on."""
    from types import SimpleNamespace

    from wise_payments import derive_transaction_id

    if not index or not item.get("iban") or item.get("amount") is None:
        return None
    invoice = SimpleNamespace(
        invoice_number=item.get("invoice_number") or "", iban=item.get("iban") or "",
        total_amount=Decimal(str(item["amount"])), currency=item.get("currency") or "EUR",
    )
    return index.get(derive_transaction_id(invoice))
