import pytest

import bank_accounts


def test_defaults_are_the_four_wise_accounts():
    accounts = bank_accounts.load({})
    assert [(a.ledger, a.role) for a in accounts] == [
        ("1910", "checking"), ("1911", "savings"), ("1912", "savings"), ("1984", "fx"),
    ]
    assert accounts[0].ledger_label == "1910 Pankkitili 1"


def test_configured_accounts_replace_defaults_and_validate():
    accounts = bank_accounts.load({"bank_accounts": [
        {"ledger": "1920", "name": "Pankkitili 2", "statement_id": "79977000012349", "bank": "Holvi"},
    ]})
    assert accounts[0].role == "checking" and accounts[0].bank == "holvi"
    assert accounts[0].voucher_prefix == "P1920-"
    with pytest.raises(ValueError, match="rooli"):
        bank_accounts.load({"bank_accounts": [{"ledger": "1920", "statement_id": "1", "role": "x"}]})
    with pytest.raises(ValueError, match="kahdesti"):
        bank_accounts.load({"bank_accounts": [
            {"ledger": "1920", "statement_id": "1"}, {"ledger": "1920", "statement_id": "2"}]})


def test_statement_key_from_iban():
    assert bank_accounts.statement_key("FI95 7997 7000 0123 49") == "79977000012349"


def test_own_transfers_pair_across_banks_only():
    from rebuild_accounting import pair_own_transfers

    registry = bank_accounts.load({"bank_accounts": [
        {"ledger": "1910", "statement_id": "1", "bank": "wise"},
        {"ledger": "1920", "statement_id": "2", "bank": "holvi"},
    ]})
    txs = {
        "1910": [
            {"TransferWise ID": "T-1", "Date": "23-11-2026", "Amount": "584.00",
             "Description": "Received money from Esimerkki Oy with reference Spotify payout"},
            {"TransferWise ID": "T-2", "Date": "24-11-2026", "Amount": "-10.00",
             "Description": "Sent money to Someone Else"},
        ],
        "1920": [
            {"TransferWise ID": "h1", "Date": "23-11-2026", "Amount": "-584.00",
             "Description": "Sent money to Esimerkki oy"},
            {"TransferWise ID": "h2", "Date": "24-11-2026", "Amount": "10.00",
             "Description": "Received money from Someone Else"},
        ],
    }
    paired = pair_own_transfers(txs, registry, ["Esimerkki Oy"], [])
    assert paired == {("1910", "T-1"), ("1920", "h1")}
