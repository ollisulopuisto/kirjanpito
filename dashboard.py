"""Etusivun lasku- ja yleisnäkymän koontilogiikka (valitun tilikauden aineisto)."""

import json
import os
import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from finvoice_parser import parse_finvoice
from tax_report import NON_DEDUCTIBLE_ACCOUNTS, corporate_tax_rate

# Käsin maksetuiksi merkityt laskut tilikauden hakemistossa:
# {"osto": {"<tiedosto>": "vvvv-kk-pp"}, "myynti": {...}}. Pankkimatching ei
# näe kaikkia maksuja (muu tili, osamaksu, kuittaus), joten laskun voi kuitata.
PAID_MARKS_FILE = "maksetut_laskut.json"
PAID_KINDS = ("osto", "myynti")

_GENERIC_TOKENS = frozenset({"oy", "oyj", "ab", "ry", "ltd", "inc", "the", "suomen", "finnish"})
_WORD_RE = re.compile(r"[a-zäöå0-9]+")


def _sibling_year_dir(year_dir: str, delta: int) -> str | None:
    """Viereisen tilikauden hakemisto (esim. 2025 -> 2026), jos se on olemassa."""
    norm = os.path.normpath(year_dir)
    base = os.path.basename(norm)
    if not base.isdigit():
        return None
    sibling = os.path.join(os.path.dirname(norm), str(int(base) + delta))
    return sibling if os.path.isdir(sibling) else None


def load_paid_marks(year_dir: str) -> dict[str, dict[str, str]]:
    """Käsin maksetuiksi merkityt laskut; väärän muotoinen tiedosto -> TypeError."""
    path = os.path.join(year_dir, PAID_MARKS_FILE)
    if not os.path.exists(path):
        return {k: {} for k in PAID_KINDS}
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise TypeError(f"{PAID_MARKS_FILE}: odotettiin JSON-objektia")
    marks = {}
    for kind in PAID_KINDS:
        section = data.get(kind) or {}
        if not isinstance(section, dict):
            raise TypeError(f"{PAID_MARKS_FILE}: '{kind}' ei ole objekti")
        marks[kind] = {str(k): str(v) for k, v in section.items()}
    return marks


def set_paid_mark(
    year_dir: str, kind: str, filename: str, paid: bool = True, today: date | None = None
) -> None:
    """Merkitsee laskun maksetuksi (tai poistaa merkinnän) atomisesti."""
    if kind not in PAID_KINDS:
        raise ValueError(f"Tuntematon laskutyyppi: {kind!r}")
    from paths import atomic_write

    marks = load_paid_marks(year_dir)
    if paid:
        marks[kind][filename] = (today or date.today()).isoformat()
    else:
        marks[kind].pop(filename, None)
    atomic_write(
        os.path.join(year_dir, PAID_MARKS_FILE),
        json.dumps(marks, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
    )


SCHEDULED_FILE = "ajastetut_laskut.json"
# Pankkipäiviä ajastetun päivän jälkeen, ennen kuin puuttuva maksu hälyttää.
SCHEDULED_GRACE_DAYS = 3


def load_scheduled(year_dir: str) -> dict[str, date]:
    """Ajastetuiksi merkityt ostolaskut: {tiedosto: maksupäivä}.

    Ajastus ei ole maksu. Lasku pysyy maksamattomana, kunnes pankin
    tapahtuma osuu siihen; merkintä vain kertoo, että maksu on jo
    ajastettu pankkiin, ja hälyttää jos sitä ei näy tilillä ajallaan.
    """
    path = os.path.join(year_dir, SCHEDULED_FILE)
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    section = data.get("osto") if isinstance(data, dict) else None
    if not isinstance(section, dict):
        raise TypeError(f"{SCHEDULED_FILE}: 'osto' ei ole objekti")
    out = {}
    for name, entry in section.items():
        raw = entry.get("date") if isinstance(entry, dict) else entry
        try:
            out[str(name)] = date.fromisoformat(str(raw)[:10])
        except ValueError:
            continue
    return out


def set_scheduled(year_dir: str, filename: str, when: date | None, today: date | None = None) -> None:
    """Merkitsee ostolaskun ajastetuksi päivälle when, tai poistaa merkinnän (None)."""
    from paths import atomic_write

    path = os.path.join(year_dir, SCHEDULED_FILE)
    data = {"osto": {}}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict) and isinstance(loaded.get("osto"), dict):
            data = loaded
    if when is None:
        data["osto"].pop(filename, None)
    else:
        data["osto"][filename] = {
            "date": when.isoformat(),
            "marked": (today or date.today()).isoformat(),
        }
    atomic_write(path, json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n")


def _apply_schedule(items: list[dict], ref_day: date) -> None:
    """Lisää maksamattomiin ajastustieto ja tila AJASTETTU / EI NÄY TILILLÄ."""
    cache: dict[str, dict[str, date]] = {}
    for item in items:
        src = item.get("source_dir") or ""
        if src not in cache:
            try:
                cache[src] = load_scheduled(src) if src else {}
            except (OSError, ValueError, TypeError):
                cache[src] = {}
        when = cache[src].get(item.get("file", ""))
        item["scheduled"] = when
        if when is None:
            continue
        if ref_day > when + timedelta(days=SCHEDULED_GRACE_DAYS):
            item["status"] = "EI NÄY TILILLÄ"
        else:
            item["status"] = "AJASTETTU"


def load_adjacent_bank_txs(year_dir: str) -> list:
    """Edellisen ja seuraavan tilikauden Wise-tapahtumat laskujen sovitukseen.

    Joulukuun lasku maksetaan usein tammikuussa, ja edellisen vuoden laskut
    näytetään uuden vuoden Etusivulla, joten pelkät valitun vuoden tapahtumat
    eivät riitä. Valuuttatapahtumia ei muunneta (amount_eur None), joten ne
    eivät osu EUR-laskuihin, kuten _base_tx_ok jo edellyttää.
    """
    import re

    from parsers import parse_wise
    from paths import find_statements

    txs = []
    for delta in (-1, 1):
        sibling = _sibling_year_dir(year_dir, delta)
        if not sibling:
            continue
        for path in sorted(find_statements(sibling).values()):
            match = re.search(r"statement_(\d+)_", os.path.basename(path))
            try:
                with open(path, encoding="utf-8") as f:
                    parsed = parse_wise(f, account_id=match.group(1) if match else None)
            except (OSError, ValueError, KeyError):
                # Viereisen vuoden rikkinäinen tiliote ei saa kaataa Etusivua.
                continue
            for tx in parsed:
                tx.amount_eur = tx.amount if tx.currency == "EUR" else None
            txs.extend(parsed)
    return txs


def _invoice_dirs(year_dir: str, include_previous_year: bool) -> list[str]:
    prev = _sibling_year_dir(year_dir, -1) if include_previous_year else None
    return [prev, year_dir] if prev else [year_dir]


def _invoice_status(due: date | None, today: date, amount_missing: bool = False) -> str:
    if amount_missing:
        return "SUMMA PUUTTUU"
    if due is None:
        return "AVOIN"
    if due < today:
        return "MYÖHÄSSÄ"
    if (due - today).days <= 7:
        return "ERÄÄNTYY PIAN"
    return "AVOIN"


def _norm_ref(ref: str | None) -> str:
    return "".join(ch for ch in (ref or "").upper() if ch.isalnum())


def _ref_variants(norm_ref: str) -> set[str]:
    """Viite ja RF-viitteen kotimainen ydin (RF781003394 -> 1003394).

    Kitsas muodostaa RF-viitteen kotimaisesta viitteestä, ja osa maksajista
    maksaa pelkällä ytimellä (Herrasmieshakkerit 2026: "1003394/9000...").
    """
    variants = {norm_ref} if norm_ref else set()
    if norm_ref.startswith("RF") and norm_ref[4:].isdigit():
        variants.add(norm_ref[4:])
    return variants


def _partner_words(text: str | None) -> set[str]:
    return {
        tok for tok in _WORD_RE.findall((text or "").lower())
        if len(tok) >= 3 and tok not in _GENERIC_TOKENS
    }


def _tx_eur_amount(tx) -> Decimal | None:
    amt_eur = getattr(tx, "amount_eur", None)
    if amt_eur is not None:
        return amt_eur
    if getattr(tx, "currency", "EUR") == "EUR":
        return getattr(tx, "amount", Decimal(0))
    return None


def _base_tx_ok(tx, amount: Decimal, inv_date: date | None, incoming: bool) -> bool:
    tx_eur = _tx_eur_amount(tx)
    if tx_eur is None:
        return False
    if incoming and tx_eur <= 0:
        return False
    if not incoming and tx_eur >= 0:
        return False
    tx_date = getattr(tx, "date", None)
    if inv_date is not None and tx_date is not None and tx_date < inv_date:
        return False
    return abs(abs(tx_eur) - amount) <= Decimal("0.02")


def _closest_tx_idx(matching: list[int], txs: list, inv_date: date | None) -> int:
    def _key(t_idx: int):
        tx_d = getattr(txs[t_idx], "date", None)
        diff = (tx_d - inv_date).days if (tx_d is not None and inv_date is not None) else 999999
        return (diff, tx_d or date.max, t_idx)

    return min(matching, key=_key)


def _tx_match_buckets(txs: list, incoming: bool) -> dict[int, list[tuple]]:
    """Esikäsitellään tapahtumat kerran: EUR-määrä, senttiavain ja normalisoidut
    osumakentät (viite, kuvaus, nimesanasto). Ämpäri senttien mukaan, koska
    _base_tx_ok hyväksyy vain ±0,02 EUR eron - laskuria vastaavat tapahtumat
    löytyvät aina ämpäreistä c-2..c+2, joten täysi listan läpikäynti joka
    laskulle on tarpeeton O(I x T).
    """
    buckets: dict[int, list[tuple]] = {}
    for t_idx, tx in enumerate(txs):
        tx_eur = _tx_eur_amount(tx)
        if tx_eur is None:
            continue
        if incoming and tx_eur <= 0:
            continue
        if not incoming and tx_eur >= 0:
            continue
        cents = int(abs(tx_eur) * 100)
        words = _partner_words(
            f"{getattr(tx, 'payee_name', '') or ''} "
            f"{getattr(tx, 'merchant', '') or ''} "
            f"{getattr(tx, 'description', '') or ''}"
        )
        buckets.setdefault(cents, []).append(
            (t_idx, _norm_ref(getattr(tx, "reference", "")), _norm_ref(getattr(tx, "description", "")), words)
        )
    return buckets


def _filter_unpaid(candidates: list[dict], txs: list, incoming: bool) -> list[dict]:
    """Kaksi läpikäyntiä (Wise-tapahtumat): ensin viiteosumat, sitten nimiosumat.

    Laskut käsitellään päivämääräjärjestyksessä ja valitaan lähin sopiva tapahtuma,
    jottei tulos riipu tapahtumalistan järjestyksestä. Nimiosuma vaatii >=2 yhteistä
    sanaa tai vähintään yhden >=5 merkin sanan (lyhyet yksisanaiset nimet vaativat
    viitteen).
    """
    used_tx: set[int] = set()
    matched_idx: set[int] = set()
    buckets = _tx_match_buckets(txs, incoming)
    ordered = sorted(
        range(len(candidates)),
        key=lambda idx: (candidates[idx].get("invoice_date_obj") or date.min, idx),
    )

    # Pass 1: exact reference match
    for i in ordered:
        item = candidates[i]
        if item.get("amount_missing") or item.get("currency", "EUR") != "EUR":
            continue
        norm_ref = _norm_ref(item.get("reference"))
        if not norm_ref:
            continue
        variants = _ref_variants(norm_ref)
        matches = []
        center = int(item["amount"] * 100)
        for cents in range(center - 2, center + 3):
            for t_idx, tx_ref, tx_desc, _ in buckets.get(cents, ()):
                if t_idx in used_tx or not _base_tx_ok(txs[t_idx], item["amount"], item.get("invoice_date_obj"), incoming):
                    continue
                if tx_ref in variants or any(len(v) >= 5 and v in tx_desc for v in variants):
                    matches.append(t_idx)
        if matches:
            used_tx.add(_closest_tx_idx(matches, txs, item.get("invoice_date_obj")))
            matched_idx.add(i)

    # Pass 2: word-boundary partner name match on remaining candidates & txs
    for i in ordered:
        item = candidates[i]
        if i in matched_idx or item.get("amount_missing") or item.get("currency", "EUR") != "EUR":
            continue
        p_words = _partner_words(item.get("partner_key"))
        if not p_words:
            continue
        matches = []
        center = int(item["amount"] * 100)
        for cents in range(center - 2, center + 3):
            for t_idx, _, _, tx_words in buckets.get(cents, ()):
                if t_idx in used_tx or not _base_tx_ok(txs[t_idx], item["amount"], item.get("invoice_date_obj"), incoming):
                    continue
                common = p_words & tx_words
                if len(common) >= 2 or any(len(w) >= 5 for w in common):
                    matches.append(t_idx)
        if matches:
            used_tx.add(_closest_tx_idx(matches, txs, item.get("invoice_date_obj")))
            matched_idx.add(i)

    # Pass 3: sama viite, eri summa. Laskuttaja voi oikaista laskua
    # jälkikäteen ilman hyvityslaskua (Varma: 610,15 € laskutettu, 257,66 €
    # maksettu viitteellä eräpäivänä), jolloin summa ei koskaan täsmää.
    # Vaatii tarkan viitteen ja maksun laskupäivän ja eräpäivä + 7 vrk
    # välillä, eikä tapahtuma saa olla jo toisen laskun käyttämä.
    for i in ordered:
        item = candidates[i]
        if i in matched_idx or item.get("currency", "EUR") != "EUR":
            continue
        norm_ref = _norm_ref(item.get("reference"))
        inv_d, due_d = item.get("invoice_date_obj"), item.get("due_date")
        if not norm_ref or not inv_d or not due_d:
            continue
        latest = due_d + timedelta(days=7)
        matches = [
            t_idx
            for bucket in buckets.values()
            for t_idx, tx_ref, _, _ in bucket
            if t_idx not in used_tx
            and tx_ref == norm_ref
            and getattr(txs[t_idx], "date", None) is not None
            and inv_d <= txs[t_idx].date <= latest
        ]
        if matches:
            used_tx.add(_closest_tx_idx(matches, txs, inv_d))
            matched_idx.add(i)

    return [item for i, item in enumerate(candidates) if i not in matched_idx]


def find_unpaid_purchase_invoices(
    year_dir: str,
    wise_txs: list,
    today: date | None = None,
    include_previous_year: bool = True,
) -> list[dict]:
    """Maksamattomat verkkolaskut eräpäivän mukaan lajiteltuna.

    Mukana valittu tilikausi ja oletuksena edellinen, jottei joulukuun
    maksamaton lasku katoa näkyvistä vuoden vaihtuessa. Käsin maksetuiksi
    merkityt (PAID_MARKS_FILE) ohitetaan.
    """
    ref_day = today or date.today()
    candidates = []
    for inv_year_dir in _invoice_dirs(year_dir, include_previous_year):
        candidates.extend(c for c in _purchase_candidates(inv_year_dir, ref_day) if not c.get("duplicate_of"))

    items = _filter_unpaid(candidates, wise_txs, incoming=False)
    for item in items:
        item.pop("partner_key", None)
        item.pop("invoice_date_obj", None)
    _apply_schedule(items, ref_day)
    items.sort(key=lambda x: (x["due_date"] or date.max, x["supplier"]))
    return items


def _purchase_candidates(year_dir: str, ref_day: date, keep_marked: bool = False) -> list[dict]:
    v_dir = os.path.join(year_dir, "tositteet", "verkkolaskut")
    if not os.path.isdir(v_dir):
        return []
    paid = load_paid_marks(year_dir)["osto"]

    candidates = []
    credits = []
    for name in sorted(os.listdir(v_dir)):
        if not name.lower().endswith(".xml"):
            continue
        try:
            with open(os.path.join(v_dir, name), "rb") as f:
                inv = parse_finvoice(f.read())
        except (OSError, ValueError):
            continue

        if inv.total_amount < 0:
            # Hyvityslasku ei ole maksettava, mutta se kumoaa laskun, johon
            # sen viite osoittaa (If: lasku 81019440049 ja hyvitys samalla
            # viitteellä näkyivät muuten maksamattomana koko vuoden).
            credits.append(
                {
                    "reference": _norm_ref(inv.reference_number),
                    "amount": -inv.total_amount,
                    "partner": inv.supplier_name or "",
                }
            )
            continue

        amt_missing = inv.total_amount == 0
        currency = (inv.currency or "EUR").upper()
        candidates.append(
            {
                "supplier": inv.supplier_name or "",
                "partner_key": inv.supplier_name or "",
                "invoice_number": inv.invoice_number or "",
                "invoice_date": inv.invoice_date,
                "invoice_date_obj": inv.invoice_date,
                "due_date": inv.due_date,
                "amount": inv.total_amount,
                "amount_missing": amt_missing,
                "currency": currency,
                "iban": inv.iban or "",
                "bic": inv.bic or "",
                "reference": inv.reference_number or "",
                "status": _invoice_status(inv.due_date, ref_day, amount_missing=amt_missing),
                "kind": "osto",
                "source_dir": year_dir,
                "file": name,
            }
        )
    candidates = _mark_reminder_copies([c for c in candidates if not _cancel_by_credit(c, credits)])
    # Käsin maksetuksi merkitty lasku kuittaa myös sen huomautuslaskut.
    paid_keys = {c.get("duplicate_of") or c["file"] for c in candidates if c["file"] in paid}
    for c in candidates:
        c["marked_paid"] = (c.get("duplicate_of") or c["file"]) in paid_keys
    if keep_marked:
        return candidates
    return [c for c in candidates if (c.get("duplicate_of") or c["file"]) not in paid_keys]


def _mark_reminder_copies(candidates: list[dict]) -> list[dict]:
    """Saman toimittajan sama laskunumero on yksi lasku, vaikka XML:iä olisi useampi.

    Huomautuslasku (Maventa INV08) tulee alkuperäisen laskunumerolla ja
    viitteellä. Yksi maksu kuittaa vain toisen, joten toinen näkyi
    maksamattomana. Maksettavaksi jää uusin eräpäivä (huomautuksen summa voi
    sisältää kulut); muut saavat duplicate_of-kentän eivätkä ole maksettavia.
    """
    groups: dict[tuple[str, str], list[dict]] = {}
    for c in candidates:
        number = (c.get("invoice_number") or "").strip()
        if number:
            groups.setdefault((_norm_partner(c.get("supplier")), number), []).append(c)
    for group in groups.values():
        if len(group) < 2:
            continue
        group.sort(key=lambda c: (c.get("due_date") or date.min, c["file"]))
        keep = group[-1]
        for c in group[:-1]:
            c["duplicate_of"] = keep["file"]
    return candidates


def _norm_partner(name) -> str:
    return " ".join(str(name or "").lower().split())


def _cancel_by_credit(item: dict, credits: list[dict]) -> bool:
    """Kumoaa laskun hyvityslaskulla, jolla on sama viite ja summa.

    Kumottu hyvitys poistetaan listasta, jottei sama hyvitys kumoa kahta
    samansuuruista laskua samalla viitteellä (Varman kaltaiset toistuvat
    laskut käyttävät yhtä asiakasviitettä).
    """
    ref = _norm_ref(item.get("reference"))
    for credit in credits:
        if ref and credit["reference"] == ref and abs(credit["amount"] - item["amount"]) <= Decimal("0.02"):
            credits.remove(credit)
            return True
    return False


def find_unpaid_sales_invoices(
    year_dir: str,
    wise_txs: list,
    today: date | None = None,
    include_previous_year: bool = True,
) -> list[dict]:
    """Maksamattomat myyntilaskut eräpäivän mukaan lajiteltuna.

    Kuten find_unpaid_purchase_invoices: valittu ja edellinen tilikausi,
    käsin maksetuiksi merkityt ohitetaan.
    """
    ref_day = today or date.today()
    candidates = []
    for inv_year_dir in _invoice_dirs(year_dir, include_previous_year):
        candidates.extend(_sales_candidates(inv_year_dir, ref_day))

    items = _filter_unpaid(candidates, wise_txs, incoming=True)
    for item in items:
        item.pop("partner_key", None)
        item.pop("invoice_date_obj", None)
    items.sort(key=lambda x: (x["due_date"] or date.max, x["buyer"]))
    return items


def _sales_candidates(year_dir: str, ref_day: date) -> list[dict]:
    s_dir = os.path.join(year_dir, "tositteet", "myyntilaskut")
    if not os.path.isdir(s_dir):
        return []
    paid = load_paid_marks(year_dir)["myynti"]

    candidates = []
    for name in sorted(os.listdir(s_dir)):
        if not name.lower().endswith(".json") or name in paid:
            continue
        try:
            with open(os.path.join(s_dir, name), encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue

        amt_missing = False
        try:
            total = Decimal(str(data.get("total", "")).replace(",", "."))
            if total < 0:
                continue  # Hyvityslasku
            if total == 0:
                amt_missing = True
        except InvalidOperation:
            total = Decimal(0)
            amt_missing = True

        inv_date = None
        if data.get("invoice_date"):
            try:
                inv_date = datetime.strptime(str(data["invoice_date"])[:10], "%Y-%m-%d").date()
            except ValueError:
                pass

        due = None
        if data.get("due_date"):
            try:
                due = datetime.strptime(str(data["due_date"])[:10], "%Y-%m-%d").date()
            except ValueError:
                pass

        buyer = data.get("buyer") or ""
        candidates.append(
            {
                "buyer": buyer,
                "partner_key": buyer,
                "invoice_number": str(data.get("invoice_number") or ""),
                "invoice_date": str(data.get("invoice_date") or ""),
                "invoice_date_obj": inv_date,
                "due_date": due,
                "amount": total,
                "amount_missing": amt_missing,
                "currency": str(data.get("currency") or "EUR").upper(),
                "reference": data.get("reference_number") or "",
                "status": _invoice_status(due, ref_day, amount_missing=amt_missing),
                "kind": "myynti",
                "source_dir": year_dir,
                "file": name,
            }
        )
    return candidates


def build_home_overview(
    ledger_balance_1910: Decimal,
    unpaid_purchases: list[dict],
    unpaid_sales: list[dict],
) -> dict:
    """Koostaa etusivun tunnusluvut (euromäärät vain EUR-laskuista)."""
    return {
        "ledger_balance_1910": ledger_balance_1910,
        "unpaid_purchase_count": sum(1 for x in unpaid_purchases if not x.get("scheduled")),
        "unpaid_purchase_total": sum(
            (
                x["amount"]
                for x in unpaid_purchases
                if not x.get("amount_missing") and (x.get("currency") or "EUR") == "EUR"
                and not x.get("scheduled")
            ),
            Decimal(0),
        ),
        "scheduled_purchase_count": sum(1 for x in unpaid_purchases if x.get("scheduled")),
        "scheduled_purchase_total": sum(
            (x["amount"] for x in unpaid_purchases if x.get("scheduled") and not x.get("amount_missing")),
            Decimal(0),
        ),
        "scheduled_missing_count": sum(1 for x in unpaid_purchases if x.get("status") == "EI NÄY TILILLÄ"),
        "overdue_purchase_count": sum(
            1 for x in unpaid_purchases if x.get("status") == "MYÖHÄSSÄ"
        ),
        "missing_amount_count": sum(
            1 for x in unpaid_purchases + unpaid_sales if x.get("amount_missing")
        ),
        "other_currency_count": sum(
            1
            for x in unpaid_purchases + unpaid_sales
            if not x.get("amount_missing") and (x.get("currency") or "EUR") != "EUR"
        ),
        "unpaid_sales_count": len(unpaid_sales),
        "unpaid_sales_total": sum(
            (
                x["amount"]
                for x in unpaid_sales
                if not x.get("amount_missing") and (x.get("currency") or "EUR") == "EUR"
            ),
            Decimal(0),
        ),
        "overdue_sales_count": sum(
            1 for x in unpaid_sales if x.get("status") == "MYÖHÄSSÄ"
        ),
    }


# Verovelan tilit. Etumerkki: velka positiivisena (kredit - debet).
VAT_LIABILITY_ACCOUNTS = (2922, 2939, 2977)
VAT_RECEIVABLE_ACCOUNTS = (1762, 1763, 1764)
TAX_ACCOUNT = 2920  # Oma-aloitteisten verojen verotili: ALV-maksut veloitetaan tänne
OTHER_TAX_LIABILITIES = (2937, 2938, 2968, 2981)
PAYROLL_TAX_LIABILITIES = (2921, 2923)  # ennakonpidätys- ja sairausvakuutusmaksuvelka
TAX_RECEIVABLES = (1761,)


def tax_position(entries: list, year=2026) -> dict:
    """Verovelat pääkirjasta: ALV, verotili, muut verot ja tuloveroarvio.

    Kirjanpidossa ALV-kausia ei siirretä velaksi 2920:lle, vaan 2939 ja
    1763 kertyvät koko vuoden ja OmaVeroon maksetut erät veloitetaan 2920:lle.
    Maksettavaa on siksi näiden summa, ei yksittäisen tilin saldo.
    """
    balances: dict[int, Decimal] = {}
    profit = Decimal(0)
    non_deductible = Decimal(0)
    income_tax_booked = False
    for e in entries or []:
        num = int(getattr(e, "account_number", 0) or 0)
        net = Decimal(getattr(e, "credit", 0) or 0) - Decimal(getattr(e, "debit", 0) or 0)
        balances[num] = balances.get(num, Decimal(0)) + net
        if 3000 <= num < 9900:
            profit += net
            if str(num) in NON_DEDUCTIBLE_ACCOUNTS:
                non_deductible -= net
        elif num >= 9900:
            income_tax_booked = True

    def total(accounts) -> Decimal:
        return sum((balances.get(a, Decimal(0)) for a in accounts), Decimal(0))

    vat = total(VAT_LIABILITY_ACCOUNTS) + total(VAT_RECEIVABLE_ACCOUNTS)
    paid = balances.get(TAX_ACCOUNT, Decimal(0))
    other = total(OTHER_TAX_LIABILITIES) + total(TAX_RECEIVABLES)
    payroll = total(PAYROLL_TAX_LIABILITIES)
    estimate = Decimal(0)
    taxable = profit + non_deductible
    if not income_tax_booked and taxable > 0:
        estimate = (taxable * corporate_tax_rate(year)).quantize(Decimal("0.01"))
    return {
        "vat": vat,
        "tax_account": paid,
        "other": other,
        "payroll": payroll,
        "payable": vat + paid + other + payroll,
        "profit": profit,
        "taxable": taxable,
        "income_tax_estimate": estimate,
    }


def list_purchase_invoices(year_dir: str, wise_txs: list, today: date | None = None) -> list[dict]:
    """Kaikki tilikauden verkkolaskut maksutietoineen ja tiloineen, uusin ensin.

    Tila: AVOIN / MYÖHÄSSÄ (maksamaton), MAKSETTU (Wise-tapahtuma löytyi),
    KUITATTU (käsin merkitty), HYVITETTY (hyvityslasku kumoaa), HYVITYS.
    """
    ref_day = today or date.today()
    v_dir = os.path.join(year_dir, "tositteet", "verkkolaskut")
    if not os.path.isdir(v_dir):
        return []
    marks = load_paid_marks(year_dir)["osto"]
    unpaid_items = find_unpaid_purchase_invoices(year_dir, wise_txs, today=ref_day, include_previous_year=False)
    unpaid = {i["file"]: i["status"] for i in unpaid_items}
    scheduled = {i["file"]: i.get("scheduled") for i in unpaid_items}
    candidates = _purchase_candidates(year_dir, ref_day, keep_marked=True)
    open_or_paid = {c["file"] for c in candidates}
    marks = set(marks) | {c["file"] for c in candidates if c["marked_paid"]}
    copy_of = {c["file"]: c["duplicate_of"] for c in candidates if c.get("duplicate_of")}

    items = []
    for name in sorted(os.listdir(v_dir)):
        if not name.lower().endswith(".xml"):
            continue
        try:
            with open(os.path.join(v_dir, name), "rb") as f:
                inv = parse_finvoice(f.read())
        except (OSError, ValueError):
            continue
        if inv.total_amount < 0:
            status = "HYVITYS"
        elif name in marks:
            status = "KUITATTU"
        elif name in unpaid or copy_of.get(name) in unpaid:
            status = unpaid.get(name) or unpaid[copy_of[name]]
        elif name in open_or_paid:
            status = "MAKSETTU"
        else:
            status = "HYVITETTY"
        item = _purchase_item(year_dir, name, inv, status)
        item["scheduled"] = scheduled.get(name)
        items.append(item)
    items.sort(key=lambda x: (x["invoice_date"] or date.min, x["file"]), reverse=True)
    return items


def _purchase_item(year_dir: str, name: str, inv, status: str) -> dict:
    v_dir = os.path.join(year_dir, "tositteet", "verkkolaskut")
    stem = os.path.splitext(name)[0]
    pdf = os.path.join(v_dir, stem + ".pdf")
    if not os.path.exists(pdf):
        number_pdf = os.path.join(v_dir, f"{inv.invoice_number or ''}.pdf")
        pdf = number_pdf if inv.invoice_number and os.path.exists(number_pdf) else ""
    return {
        "status": status,
        "supplier": inv.supplier_name or "",
        "business_id": inv.supplier_y_tunnus or "",
        "invoice_number": inv.invoice_number or "",
        "invoice_date": inv.invoice_date,
        "due_date": inv.due_date,
        "amount": inv.total_amount,
        "net_amount": inv.net_amount,
        "vat_amount": inv.vat_amount,
        "vat_rate": inv.vat_rate,
        "currency": (inv.currency or "EUR").upper(),
        "iban": inv.iban or "",
        "bic": inv.bic or "",
        "reference": inv.reference_number or "",
        "file": name,
        "path": os.path.join(v_dir, name),
        "pdf": pdf,
        "source_dir": year_dir,
        "kind": "osto",
    }


def purchase_invoice_detail(source_dir: str, name: str, status: str = "") -> dict | None:
    """Yhden verkkolaskun tiedot (Etusivun rivistä), tai None jos ei luettavissa."""
    path = os.path.join(source_dir, "tositteet", "verkkolaskut", name)
    try:
        with open(path, "rb") as f:
            inv = parse_finvoice(f.read())
    except (OSError, ValueError):
        return None
    return _purchase_item(source_dir, name, inv, status)
