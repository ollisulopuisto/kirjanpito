"""camt_parser: ISO 20022 camt.053 / camt.052 -tiliotteet (synteettinen aineisto)."""

from datetime import date
from decimal import Decimal

import pytest

import camt_parser as camt

ENTRIES = """
      <Bal>
        <Tp><CdOrPrtry><Cd>OPBD</Cd></CdOrPrtry></Tp>
        <Amt Ccy="EUR">1000.00</Amt><CdtDbtInd>CRDT</CdtDbtInd>
        <Dt><Dt>2026-03-01</Dt></Dt>
      </Bal>
      <Bal>
        <Tp><CdOrPrtry><Cd>CLBD</Cd></CdOrPrtry></Tp>
        <Amt Ccy="EUR">3355.75</Amt><CdtDbtInd>CRDT</CdtDbtInd>
        <Dt><Dt>2026-03-31</Dt></Dt>
      </Bal>
      <Ntry>
        <Amt Ccy="EUR">124.00</Amt><CdtDbtInd>DBIT</CdtDbtInd>
        <RvslInd>false</RvslInd><Sts>BOOK</Sts>
        <BookgDt><Dt>2026-03-14</Dt></BookgDt><ValDt><Dt>2026-03-15</Dt></ValDt>
        <AcctSvcrRef>HLV-2026-0314-001</AcctSvcrRef>
        <BkTxCd><Domn><Cd>PMNT</Cd><Fmly><Cd>ICDT</Cd><SubFmlyCd>ESCT</SubFmlyCd></Fmly></Domn></BkTxCd>
        <NtryDtls><TxDtls>
          <Refs><EndToEndId>INV-2026-0087</EndToEndId></Refs>
          <AmtDtls><InstdAmt><Amt Ccy="USD">135.00</Amt></InstdAmt></AmtDtls>
          <RltdPties>
            <Dbtr><Nm>Esimerkki Oy</Nm></Dbtr>
            <Cdtr><Nm>Hetzner Online GmbH</Nm></Cdtr>
            <CdtrAcct><Id><IBAN>DE89370400440532013000</IBAN></Id></CdtrAcct>
          </RltdPties>
          <RmtInf><Ustrd>Palvelinvuokra</Ustrd><Ustrd>maaliskuu 2026</Ustrd></RmtInf>
        </TxDtls></NtryDtls>
        <Chrgs><TtlChrgsAndTaxAmt Ccy="EUR">0.25</TtlChrgsAndTaxAmt></Chrgs>
      </Ntry>
      <Ntry>
        <Amt Ccy="EUR">2480.00</Amt><CdtDbtInd>CRDT</CdtDbtInd>
        <Sts><Cd>BOOK</Cd></Sts>
        <BookgDt><DtTm>2026-03-20T10:15:00+02:00</DtTm></BookgDt>
        <NtryDtls><TxDtls>
          <Refs><AcctSvcrRef>HLV-2026-0320-002</AcctSvcrRef></Refs>
          <RltdPties><Dbtr><Nm>Asiakas Oy</Nm></Dbtr>
            <DbtrAcct><Id><IBAN>FI4950009420028730</IBAN></Id></DbtrAcct></RltdPties>
          <RmtInf><Strd><CdtrRefInf><Ref>RF18539007547034</Ref></CdtrRefInf></Strd></RmtInf>
        </TxDtls></NtryDtls>
      </Ntry>
      <Ntry>
        <Amt Ccy="EUR">0.25</Amt><CdtDbtInd>CRDT</CdtDbtInd>
        <RvslInd>true</RvslInd><Sts>BOOK</Sts>
        <BookgDt><Dt>2026-03-21</Dt></BookgDt>
        <AcctSvcrRef>HLV-2026-0321-003</AcctSvcrRef>
        <NtryDtls><TxDtls>
          <RtrInf><Rsn><Cd>AC04</Cd></Rsn></RtrInf>
        </TxDtls></NtryDtls>
      </Ntry>
      <Ntry>
        <Amt Ccy="EUR">50.00</Amt><CdtDbtInd>DBIT</CdtDbtInd>
        <Sts>PDNG</Sts>
        <BookgDt><Dt>2026-03-31</Dt></BookgDt>
        <AcctSvcrRef>HLV-PENDING</AcctSvcrRef>
      </Ntry>
"""

ACCOUNT = """
      <Acct><Id><IBAN>FI2112345600000785</IBAN></Id><Ccy>EUR</Ccy></Acct>
"""


def doc(kind="052"):
    container, block = ("BkToCstmrAcctRpt", "Rpt") if kind == "052" else ("BkToCstmrStmt", "Stmt")
    return (
        f'<?xml version="1.0" encoding="utf-8"?>'
        f'<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.{kind}.001.02">'
        f"<{container}><GrpHdr><MsgId>X</MsgId></GrpHdr>"
        f"<{block}><Id>2026-03</Id>{ACCOUNT}{ENTRIES}</{block}>"
        f"</{container}></Document>"
    )


def test_camt052_entries_and_balances():
    st = camt.parse_camt(doc("052"))

    assert st.kind == "camt.052"
    assert st.account_iban == "FI2112345600000785"
    assert st.currency == "EUR"
    assert st.opening_balance == Decimal("1000.00")
    assert st.closing_balance == Decimal("3355.75")
    # Vain kirjatut (BOOK) tapahtumat; PDNG ohitetaan mutta lasketaan.
    assert len(st.entries) == 3
    assert st.skipped_unbooked == 1

    out, inc, rev = st.entries
    assert out.amount == Decimal("-124.00")
    assert out.booking_date == date(2026, 3, 14)
    assert out.value_date == date(2026, 3, 15)
    assert out.bank_ref == "HLV-2026-0314-001"
    assert out.counterparty == "Hetzner Online GmbH"
    assert out.counterparty_iban == "DE89370400440532013000"
    assert out.message == "Palvelinvuokra maaliskuu 2026"
    assert out.end_to_end_id == "INV-2026-0087"
    assert out.transaction_code == "PMNT/ICDT/ESCT"
    assert out.instructed_amount == (Decimal("135.00"), "USD")
    assert out.charges == Decimal("0.25")
    assert out.reversal is False

    assert inc.amount == Decimal("2480.00")
    assert inc.booking_date == date(2026, 3, 20)
    assert inc.value_date == date(2026, 3, 20)  # puuttuva ValDt = kirjauspäivä
    assert inc.bank_ref == "HLV-2026-0320-002"  # TxDtls/Refs/AcctSvcrRef
    assert inc.counterparty == "Asiakas Oy"
    assert inc.counterparty_iban == "FI4950009420028730"
    assert inc.reference == "RF18539007547034"

    assert rev.reversal is True
    assert rev.return_reason == "AC04"


def test_camt053_reads_identically_to_camt052():
    a, b = camt.parse_camt(doc("052")), camt.parse_camt(doc("053"))
    assert b.kind == "camt.053"
    assert [e.fingerprint for e in a.entries] == [e.fingerprint for e in b.entries]
    assert a.entries == b.entries


def test_fingerprint_is_stable_and_unique():
    st = camt.parse_camt(doc().encode("utf-8"))
    fps = [e.fingerprint for e in st.entries]
    assert len(set(fps)) == len(fps)
    assert fps == [e.fingerprint for e in camt.parse_camt(doc()).entries]
    assert all(len(f) == 64 for f in fps)


@pytest.mark.parametrize("bad", [
    '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><Document/>',
    "<Document><Other/></Document>",
    "<not xml",
    doc().replace('<Amt Ccy="EUR">124.00</Amt>', '<Amt Ccy="EUR">abc</Amt>'),
    doc().replace("<CdtDbtInd>DBIT</CdtDbtInd>\n        <RvslInd>false", "<CdtDbtInd>XX</CdtDbtInd>\n        <RvslInd>false"),
    doc().replace("<BookgDt><Dt>2026-03-14</Dt></BookgDt>", ""),
])
def test_rejects_unsafe_or_malformed_input(bad):
    with pytest.raises(camt.CamtError):
        camt.parse_camt(bad)


def test_rejects_oversized_input(monkeypatch):
    monkeypatch.setattr(camt, "MAX_XML_BYTES", 100)
    with pytest.raises(camt.CamtError):
        camt.parse_camt(doc())


def test_rejects_currency_mismatch_with_account():
    with pytest.raises(camt.CamtError):
        camt.parse_camt(doc().replace('<Amt Ccy="EUR">2480.00</Amt>', '<Amt Ccy="SEK">2480.00</Amt>'))


def test_identical_entries_get_distinct_fingerprints():
    twin = """
      <Ntry>
        <Amt Ccy="EUR">5.00</Amt><CdtDbtInd>DBIT</CdtDbtInd><Sts>BOOK</Sts>
        <BookgDt><Dt>2026-03-22</Dt></BookgDt>
        <NtryDtls><TxDtls><RltdPties><Cdtr><Nm>Kahvila</Nm></Cdtr></RltdPties></TxDtls></NtryDtls>
      </Ntry>"""
    st = camt.parse_camt(doc().replace("</Rpt>", twin * 2 + "</Rpt>"))
    a, b = st.entries[-2:]
    assert a.fingerprint != b.fingerprint
    # Järjestysnumero on tiedoston sisäinen, joten sama tiedosto tuottaa samat tunnisteet.
    assert [e.fingerprint for e in camt.parse_camt(doc().replace("</Rpt>", twin * 2 + "</Rpt>")).entries][-2:] == [
        a.fingerprint, b.fingerprint]


def test_returned_outgoing_payment_keeps_original_payee():
    ret = """
      <Ntry>
        <Amt Ccy="EUR">124.00</Amt><CdtDbtInd>CRDT</CdtDbtInd><Sts>BOOK</Sts>
        <BookgDt><Dt>2026-03-23</Dt></BookgDt>
        <NtryDtls><TxDtls>
          <RltdPties><Dbtr><Nm>Esimerkki Oy</Nm></Dbtr><Cdtr><Nm>Hetzner Online GmbH</Nm></Cdtr>
            <CdtrAcct><Id><IBAN>DE89370400440532013000</IBAN></Id></CdtrAcct></RltdPties>
          <RtrInf><Rsn><Cd>AC04</Cd></Rsn></RtrInf>
        </TxDtls></NtryDtls>
      </Ntry>"""
    e = camt.parse_camt(doc().replace("</Rpt>", ret + "</Rpt>")).entries[-1]
    assert e.amount == Decimal("124.00")
    assert e.counterparty == "Hetzner Online GmbH"
    assert e.counterparty_iban == "DE89370400440532013000"


def test_batch_entry_joins_messages_and_drops_mixed_counterparty():
    batch = """
      <Ntry>
        <Amt Ccy="EUR">300.00</Amt><CdtDbtInd>CRDT</CdtDbtInd><Sts>BOOK</Sts>
        <BookgDt><Dt>2026-03-24</Dt></BookgDt>
        <NtryDtls>
          <TxDtls><RltdPties><Dbtr><Nm>A Oy</Nm></Dbtr></RltdPties><RmtInf><Ustrd>lasku 1</Ustrd></RmtInf></TxDtls>
          <TxDtls><RltdPties><Dbtr><Nm>B Oy</Nm></Dbtr></RltdPties><RmtInf><Ustrd>lasku 2</Ustrd></RmtInf></TxDtls>
        </NtryDtls>
      </Ntry>"""
    e = camt.parse_camt(doc().replace("</Rpt>", batch + "</Rpt>")).entries[-1]
    assert e.message == "lasku 1 / lasku 2"
    assert e.counterparty is None
