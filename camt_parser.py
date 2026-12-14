"""ISO 20022 -tiliotteet: camt.053 (BankToCustomerStatement) ja camt.052
(BankToCustomerAccountReport).

Holvin itsepalvelun "sähköinen tiliote" on camt.052, pankkien päivätiliote
yleensä camt.053. Tässä luetuilla kentillä molemmat noudattavat samaa
rakennetta ja eroavat vain säiliöltään (BkToCstmrStmt/Stmt vs.
BkToCstmrAcctRpt/Rpt), joten sama jäsennys palvelee kumpaakin. Elementit
haetaan paikallisella nimellä nimiavaruudesta välittämättä, jolloin
skeemaversiot 001.02 ja uudemmat käyvät ilman haarautumista.

Jäsennin ei päätä tilejä eikä ALV-käsittelyä: se muuttaa muodon kanoniseksi
tapahtumariviksi. Vain kirjatut (BOOK) tapahtumat palautetaan; muut lasketaan
kenttään skipped_unbooked, jotta väliaikainen raportti ei kirjaa varauksia.

Turvallisuus kuten finvoice_parser.py:ssä: DOCTYPE hylätään (ElementTree ei
nouda ulkoisia entiteettejä, mutta laajentaa sisäiset) ja koko on rajattu.

Mallina aggountantin crates/import/src/camt.rs (MIT).
"""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

MAX_XML_BYTES = 20 * 1024 * 1024
_DOCTYPE = re.compile(rb"<!DOCTYPE", re.IGNORECASE)
_NO_REF = {"NOTPROVIDED", "NONREF", "NA"}


class CamtError(ValueError):
    """Tiliote ei ole luettava camt.052/053-sanoma."""


@dataclass(frozen=True)
class CamtEntry:
    booking_date: date
    value_date: date
    amount: Decimal  # etumerkillinen: tilille tuleva +, lähtevä -
    currency: str
    bank_ref: str | None
    counterparty: str | None
    counterparty_iban: str | None
    message: str | None
    reference: str | None  # viitenumero (RmtInf/Strd/CdtrRefInf/Ref)
    end_to_end_id: str | None
    transaction_code: str | None  # Domn/Fmly/SubFmly, esim. PMNT/ICDT/ESCT
    reversal: bool
    return_reason: str | None
    charges: Decimal | None
    instructed_amount: tuple[Decimal, str] | None
    fingerprint: str


@dataclass(frozen=True)
class CamtStatement:
    kind: str  # "camt.052" tai "camt.053"
    account_iban: str | None
    currency: str | None
    opening_balance: Decimal | None
    closing_balance: Decimal | None
    entries: list[CamtEntry]
    skipped_unbooked: int


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _child(node, name):
    if node is None:
        return None
    return next((c for c in node if _local(c.tag) == name), None)


def _children(node, name):
    return [] if node is None else [c for c in node if _local(c.tag) == name]


def _path(node, *names):
    for name in names:
        node = _child(node, name)
    return node


def _descendant(node, name):
    if node is None:
        return None
    return next((n for n in node.iter() if n is not node and _local(n.tag) == name), None)


def _text(node) -> str | None:
    if node is None or node.text is None:
        return None
    value = " ".join(node.text.split())
    return value or None


def _amount(node, what) -> tuple[Decimal, str]:
    if node is None:
        raise CamtError(f"{what}: summa puuttuu.")
    try:
        value = Decimal((node.text or "").strip())
    except InvalidOperation:
        raise CamtError(f"{what}: kelvoton summa {node.text!r}.") from None
    if not value.is_finite() or value < 0:
        raise CamtError(f"{what}: kelvoton summa {node.text!r}.")
    currency = (node.get("Ccy") or "").strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise CamtError(f"{what}: valuutta puuttuu.")
    return value, currency


def _sign(node, what) -> int:
    indicator = _text(_child(node, "CdtDbtInd"))
    if indicator == "CRDT":
        return 1
    if indicator == "DBIT":
        return -1
    raise CamtError(f"{what}: tuntematon CdtDbtInd {indicator!r}.")


def _date(wrapper, what) -> date | None:
    if wrapper is None:
        return None
    raw = _text(_child(wrapper, "Dt"))
    try:
        if raw:
            return date.fromisoformat(raw)
        raw = _text(_child(wrapper, "DtTm"))
        if raw:
            return datetime.fromisoformat(raw).date()
    except ValueError:
        raise CamtError(f"{what}: kelvoton päivämäärä {raw!r}.") from None
    return None


def _usable(value):
    return value if value and value.upper() not in _NO_REF else None


def _balance(block, codes):
    for bal in _children(block, "Bal"):
        tp = _path(bal, "Tp", "CdOrPrtry")
        code = _text(_child(tp, "Cd")) or _text(_child(tp, "Prtry"))
        if code in codes:
            value, _ = _amount(_child(bal, "Amt"), f"saldo {code}")
            return value * _sign(bal, f"saldo {code}")
    return None


def _fingerprint(iban, entry_fields) -> str:
    h = hashlib.sha256()
    for name, value in [("iban", iban), *entry_fields]:
        h.update(f"{name}={'' if value is None else value}\x1f".encode())
    return h.hexdigest()


def _entry(ntry, iban, account_currency) -> CamtEntry:
    magnitude, currency = _amount(_child(ntry, "Amt"), "tapahtuma")
    if account_currency and currency != account_currency:
        raise CamtError(f"Tapahtuman valuutta {currency} ei ole tilin valuutta {account_currency}.")
    sign = _sign(ntry, "tapahtuma")
    amount = magnitude * sign

    booking = _date(_child(ntry, "BookgDt"), "kirjauspäivä")
    if booking is None:
        raise CamtError("Kirjatulta tapahtumalta puuttuu kirjauspäivä (BookgDt).")
    value = _date(_child(ntry, "ValDt"), "arvopäivä") or booking

    txs = [t for nd in _children(ntry, "NtryDtls") for t in _children(nd, "TxDtls")]
    tx = txs[0] if txs else None
    refs = _child(tx, "Refs")
    bank_ref = (
        _usable(_text(_child(ntry, "AcctSvcrRef")))
        or _usable(_text(_child(refs, "AcctSvcrRef")))
        or _usable(_text(_child(refs, "EndToEndId")))
    )
    end_to_end = _usable(_text(_child(refs, "EndToEndId")))

    reversal = (_text(_child(ntry, "RvslInd")) or "").lower() == "true"
    rtr = _child(tx, "RtrInf")
    return_reason = _text(_path(rtr, "Rsn", "Cd")) or _text(_path(rtr, "Rsn", "Prtry"))

    # Peruutuksessa ja palautuksessa raha kulkee alkuperäiseen nähden toiseen
    # suuntaan, mutta vastapuoli on yhä alkuperäisen maksun vastapuoli.
    outgoing = (sign < 0) != (reversal or rtr is not None)
    party, account = ("Cdtr", "CdtrAcct") if outgoing else ("Dbtr", "DbtrAcct")

    def _one(values):
        # Koontikirjauksessa (useita TxDtls) vastapuoli vain, jos se on kaikille sama.
        distinct = set(values)
        return distinct.pop() if len(distinct) == 1 else None

    parties = [_child(t, "RltdPties") for t in txs] or [None]
    counterparty = _one(_text(_descendant(_child(p, party), "Nm")) for p in parties)
    counterparty_iban = _one(_text(_path(p, account, "Id", "IBAN")) for p in parties)

    rmts = [_child(t, "RmtInf") for t in txs]
    message = " / ".join(
        m for m in (" ".join(t for t in (_text(u) for u in _children(r, "Ustrd")) if t) for r in rmts) if m
    ) or None
    reference = next(
        (r for rmt in rmts for r in (_text(_path(s, "CdtrRefInf", "Ref")) for s in _children(rmt, "Strd")) if r),
        None,
    )
    if message is None:
        message = _text(_child(ntry, "AddtlNtryInf"))

    code_node = _child(ntry, "BkTxCd")
    if code_node is None:
        code_node = _child(tx, "BkTxCd")
    domain = _path(code_node, "Domn")
    family = _child(domain, "Fmly")
    code_parts = [_text(_child(domain, "Cd")), _text(_child(family, "Cd")), _text(_child(family, "SubFmlyCd"))]
    transaction_code = "/".join(code_parts) if all(code_parts) else None

    charges = None
    for owner in (ntry, tx):
        total = _path(owner, "Chrgs", "TtlChrgsAndTaxAmt")
        if total is not None:
            charges, _ = _amount(total, "kulut")
            break

    instructed = None
    instd = _path(tx, "AmtDtls", "InstdAmt", "Amt")
    if instd is not None:
        instructed = _amount(instd, "alkuperäinen summa")

    fingerprint = _fingerprint(iban, [
        ("ref", bank_ref),
        ("booked", booking.isoformat()),
        ("amount", f"{amount:.2f}"),
        ("ccy", currency),
        ("party", counterparty),
        ("msg", message),
        ("viite", reference),
        ("e2e", end_to_end),
    ])
    return CamtEntry(
        booking_date=booking,
        value_date=value,
        amount=amount,
        currency=currency,
        bank_ref=bank_ref,
        counterparty=counterparty,
        counterparty_iban=counterparty_iban,
        message=message,
        reference=reference,
        end_to_end_id=end_to_end,
        transaction_code=transaction_code,
        reversal=reversal,
        return_reason=return_reason,
        charges=charges,
        instructed_amount=instructed,
        fingerprint=fingerprint,
    )


def _is_booked(ntry) -> bool:
    status = _child(ntry, "Sts")
    if status is None:
        return True
    return (_text(_child(status, "Cd")) or _text(status)) == "BOOK"


def parse_camt(source) -> CamtStatement:
    """Jäsentää camt.052- tai camt.053-sanoman (str tai bytes)."""
    data = source.encode("utf-8") if isinstance(source, str) else bytes(source)
    if len(data) > MAX_XML_BYTES:
        raise CamtError(f"Tiliote on {len(data)} tavua, raja on {MAX_XML_BYTES}.")
    if _DOCTYPE.search(data):
        raise CamtError("Tiliote sisältää DOCTYPE-määrittelyn; sanomaa ei jäsennetä.")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise CamtError(f"Tiliote ei ole kelvollista XML:ää: {exc}") from exc

    stmt, rpt = _child(root, "BkToCstmrStmt"), _child(root, "BkToCstmrAcctRpt")
    if (stmt is None) == (rpt is None):
        raise CamtError("Sanoma ei ole camt.053 (BkToCstmrStmt) eikä camt.052 (BkToCstmrAcctRpt).")
    container, block_name, kind = (stmt, "Stmt", "camt.053") if stmt is not None else (rpt, "Rpt", "camt.052")
    blocks = _children(container, block_name)
    if not blocks:
        raise CamtError(f"Sanomassa ei ole {block_name}-osaa.")

    first_acct = _child(blocks[0], "Acct")
    iban = _text(_path(first_acct, "Id", "IBAN"))
    currency = (_text(_child(first_acct, "Ccy")) or "").upper() or None
    for block in blocks[1:]:
        if _text(_path(block, "Acct", "Id", "IBAN")) != iban:
            raise CamtError("Sanoma sisältää usean tilin tapahtumia; jaa tiliotteet tileittäin.")

    entries, skipped = [], 0
    for block in blocks:
        for ntry in _children(block, "Ntry"):
            if not _is_booked(ntry):
                skipped += 1
                continue
            entries.append(_entry(ntry, iban, currency))

    # Täysin samanlaiset tapahtumat (esim. kaksi samaa korttiostoa ilman
    # pankkiviitettä) erotetaan järjestysnumerolla, jottei dedup pudota aitoa riviä.
    seen = Counter()
    for i, e in enumerate(entries):
        n = seen[e.fingerprint]
        seen[e.fingerprint] += 1
        if n:
            entries[i] = replace(e, fingerprint=_fingerprint(iban, [("base", e.fingerprint), ("n", n)]))

    return CamtStatement(
        kind=kind,
        account_iban=iban,
        currency=currency,
        opening_balance=_balance(blocks[0], ("OPBD", "PRCD")),
        closing_balance=_balance(blocks[-1], ("CLBD",)),
        entries=entries,
        skipped_unbooked=skipped,
    )
