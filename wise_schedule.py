"""Wise-maksuluonnos eräpäivää edeltävänä arkipäivänä.

Wisen API ei osaa ajastaa siirtoa: API:lla luotu siirto maksetaan heti, kun
se hyväksytään Wisessä, eikä sen päivää voi muuttaa. Siksi sovellus pitää
ajastuksen itse ja luo luonnoksen vasta eräpäivää edeltävänä arkipäivänä
(käynnistyksessä tai w-haussa). Ajastus tallennetaan samaan
ajastetut_laskut.json-tiedostoon kuin pankkiin ajastetut laskut, joten
lasku näkyy AJASTETTU-tilassa ja kassaennusteessa eräpäivänään.

Merkintä: {"date": eräpäivä, "wise_on": luontipäivä, "wise_transfer": id}.
"""

from __future__ import annotations

import json
import os
from datetime import date, timedelta

from dashboard import SCHEDULED_FILE


def draft_day(due: date, today: date) -> date:
    """Eräpäivää edeltävä arkipäivä, kuitenkin aikaisintaan tänään."""
    day = due - timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return max(day, today)


def _load(year_dir: str) -> dict:
    path = os.path.join(year_dir, SCHEDULED_FILE)
    if not os.path.exists(path):
        return {"osto": {}}
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict) or not isinstance(data.get("osto"), dict):
        return {"osto": {}}
    return data


def _save(year_dir: str, data: dict) -> None:
    from paths import atomic_write

    atomic_write(
        os.path.join(year_dir, SCHEDULED_FILE),
        json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
    )


def schedule(year_dir: str, filename: str, due: date, wise_on: date, today: date | None = None) -> None:
    """Lasku ajastetuksi eräpäivälle; Wise-luonnos luodaan päivänä wise_on."""
    data = _load(year_dir)
    data["osto"][filename] = {
        "date": due.isoformat(),
        "marked": (today or date.today()).isoformat(),
        "wise_on": wise_on.isoformat(),
    }
    _save(year_dir, data)


def pending(year_dir: str) -> dict[str, date]:
    """Ajastukset, joiden Wise-luonnosta ei ole vielä luotu: {tiedosto: luontipäivä}."""
    try:
        section = _load(year_dir)["osto"]
    except (OSError, ValueError):
        return {}
    out = {}
    for name, entry in section.items():
        if not isinstance(entry, dict) or not entry.get("wise_on") or entry.get("wise_transfer"):
            continue
        try:
            out[str(name)] = date.fromisoformat(str(entry["wise_on"])[:10])
        except ValueError:
            continue
    return out


def mark_created(year_dir: str, filename: str, transfer_id) -> None:
    data = _load(year_dir)
    entry = data["osto"].get(filename)
    if not isinstance(entry, dict):
        return
    entry["wise_transfer"] = transfer_id
    _save(year_dir, data)


def due_items(items: list[dict], today: date) -> list[dict]:
    """Maksamattomat laskut, joiden ajastettu Wise-luonnos pitää luoda nyt."""
    cache: dict[str, dict[str, date]] = {}
    out = []
    for item in items:
        src = item.get("source_dir") or ""
        if not src:
            continue
        if src not in cache:
            cache[src] = pending(src)
        when = cache[src].get(item.get("file", ""))
        if when is not None and when <= today:
            out.append(item)
    return out


def _payable(item: dict) -> bool:
    return bool(item.get("iban")) and (item.get("currency") or "EUR") == "EUR" and (item.get("amount") or 0) > 0


def create_due(items: list[dict], today: date, create=None, remember=None) -> list[dict]:
    """Luo Wise-luonnokset laskuille, joiden ajastettu päivä on tullut.

    Palauttaa tulokset: {"item", "transfer_id"} tai {"item", "error"}; "late",
    jos eräpäivä on jo mennyt. Sama lasku antaa Wisessä saman
    idempotenssiavaimen, joten rinnakkainen ajo (sovellus ja taustaohjelma)
    ei luo kahta siirtoa.
    """
    if create is None:
        from wise_payments import create_draft as create
    if remember is None:
        from wise_drafts import remember
    from config import MissingCredential
    from wise_client import WiseError

    results = []
    for it in due_items(items, today):
        if it.get("wise_draft"):
            # Luonnos on jo Wisessä (tehty käsin): ajastus on hoidettu.
            mark_created(it["source_dir"], it["file"], it["wise_draft"].get("id"))
            continue
        if not _payable(it):
            continue
        due = it.get("due_date")
        late = due is not None and due < today
        try:
            plan = create(
                it.get("supplier", ""), it.get("iban", ""), it.get("amount"),
                it.get("reference", ""), it.get("invoice_number", ""),
            )
        except (WiseError, MissingCredential, OSError, ValueError) as e:
            results.append({"item": it, "error": str(e), "late": late})
            continue
        try:
            mark_created(it["source_dir"], it["file"], plan["transfer_id"])
            remember(plan, it.get("supplier", ""))
        except OSError:
            pass
        results.append({"item": it, "transfer_id": plan["transfer_id"], "late": late})
    return results


def message(result: dict) -> str:
    it = result["item"]
    due = it.get("due_date")
    head = f"{it.get('supplier', '')} {it.get('amount')} €" + (f" (eräpäivä {due:%d.%m.})" if due else "")
    if result.get("error"):
        return f"Ajastettu Wise-luonnos epäonnistui: {head}: {result['error']}"
    if result.get("late"):
        return f"Eräpäivä meni jo! Wise-luonnos {head}. Hyväksy Wisessä heti."
    return f"Wise-luonnos {head}. Hyväksy Wisessä: maksetaan heti hyväksyttäessä."


def unpaid_items(root: str, today: date) -> list[dict]:
    """Maksamattomat ostolaskut ilman käyttöliittymää (taustaohjelmalle)."""
    import wise_drafts
    from dashboard import find_unpaid_purchase_invoices, load_adjacent_bank_txs
    from main import _load_local_data

    years = sorted((d for d in os.listdir(root) if d.isdigit() and len(d) == 4), reverse=True)
    year = str(today.year) if str(today.year) in years else (years[0] if years else None)
    if year is None:
        return []
    year_dir = os.path.join(root, year)
    _, bank, _ = _load_local_data(year_dir)
    items = find_unpaid_purchase_invoices(year_dir, list(bank) + load_adjacent_bank_txs(year_dir), today=today)
    index = wise_drafts.by_transaction_id(wise_drafts.load().get("drafts"))
    for item in items:
        draft = wise_drafts.draft_for_invoice(item, index) if index else None
        if draft:
            item["wise_draft"] = draft
    return items


def _notify(text: str, title: str = "Kirjanpito") -> None:
    """Työpöytäilmoitus: macOS:ssä osascript, Linuxissa notify-send."""
    import shutil
    import subprocess
    import sys

    if sys.platform == "darwin":
        script = f"display notification {json.dumps(text)} with title {json.dumps(title)} sound name \"default\""
        cmd = ["osascript", "-e", script]
    elif shutil.which("notify-send"):
        cmd = ["notify-send", title, text]
    else:
        print(f"{title}: {text}")
        return
    try:
        subprocess.run(cmd, check=False, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass


def main() -> int:
    """Taustaohjelma (launchd tai cron): luo erääntyvät Wise-luonnokset ja ilmoittaa."""
    import datetime as dt

    from paths import project_root

    today = date.today()
    root = project_root()
    try:
        import wise_drafts

        wise_drafts.fetch_and_save()  # käsin tehdyt luonnokset tiedoksi ennen luontia
    except Exception as e:  # noqa: BLE001 - haku on vain varmistus
        print(f"{dt.datetime.now():%Y-%m-%d %H:%M} Wise-luonnosten haku: {e}")
    items = unpaid_items(root, today)
    results = create_due(items, today)
    for r in results:
        text = message(r)
        print(f"{dt.datetime.now():%Y-%m-%d %H:%M} {text}")
        _notify(text, "Kirjanpito: Wise" if not r.get("error") else "Kirjanpito: virhe")
    if not results:
        print(f"{dt.datetime.now():%Y-%m-%d %H:%M} ei luotavia luonnoksia")
    return 1 if any(r.get("error") for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
