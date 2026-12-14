"""Local accounting reads must finish off-thread before rate conversion."""
import threading
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

import main


@pytest.mark.asyncio
async def test_local_loader_runs_off_loop_and_preserves_conversion(tmp_path, monkeypatch):
    year = tmp_path / '2025'
    year.mkdir()
    (tmp_path / 'tilikartta.csv').write_text('1910;Pankki\n', encoding='utf-8')
    (year / 'tase.csv').write_text('balance', encoding='utf-8')
    statement = year / 'statement_900_EUR_2025.csv'
    statement.write_text('statement', encoding='utf-8')
    ledger = year / 'pääkirja.csv'
    ledger.write_text('ledger', encoding='utf-8')
    monkeypatch.setattr(main, 'find_statements', lambda directory: {'900': str(statement)})
    monkeypatch.setattr(main, 'root_for_data_dir', lambda directory: str(tmp_path))
    monkeypatch.setattr(main, 'normalize_path', lambda path: path)
    import db
    monkeypatch.setattr(db, 'init_db', lambda path: None)
    monkeypatch.setattr(db, 'get_active_ledger_entries', lambda *args: [])
    loop_thread = threading.get_ident()
    local_threads = []
    accounts = []
    usd = SimpleNamespace(currency='USD', date=date(2025, 1, 1), amount=Decimal(20), amount_eur=None)
    eur = SimpleNamespace(currency='EUR', date=date(2025, 1, 1), amount=Decimal(10), amount_eur=None)

    def parsed_ledger(stream):
        local_threads.append(threading.get_ident())
        return ['ledger']

    def parsed_balance(stream):
        local_threads.append(threading.get_ident())
        return ['balance']

    def parsed_wise(stream, account_id=None):
        local_threads.append(threading.get_ident())
        accounts.append(account_id)
        return [usd, eur]

    class Rates:
        async def fetch_all_rates(self):
            assert len(local_threads) == 3
            assert threading.get_ident() == loop_thread

        def get_rate(self, day, currency):
            return Decimal(2)

    monkeypatch.setattr(main, 'parse_ledger', parsed_ledger)
    monkeypatch.setattr(main, 'parse_balance_sheet', parsed_balance)
    monkeypatch.setattr(main, 'parse_wise', parsed_wise)
    monkeypatch.setattr(main, 'ExchangeRateService', Rates)
    ledger_rows, bank_rows, balance_rows = await main.load_all_data(str(year))
    assert ledger_rows == ['ledger'] and balance_rows == ['balance']
    assert bank_rows == [usd, eur] and accounts == ['900']
    assert usd.amount_eur == Decimal(10) and eur.amount_eur == Decimal(10)
    assert local_threads and all(t != loop_thread for t in local_threads)


@pytest.mark.asyncio
async def test_db_snapshot_load_stays_with_its_thread_and_errors_propagate(tmp_path, monkeypatch):
    year = tmp_path / '2025'
    year.mkdir()
    monkeypatch.setattr(main, 'find_statements', lambda directory: {})
    monkeypatch.setattr(main, 'root_for_data_dir', lambda directory: str(tmp_path))
    import db
    loop_thread = threading.get_ident()
    initialized = []
    def init(path):
        initialized.append(threading.get_ident())
    def broken(*args):
        assert initialized == [threading.get_ident()]
        assert initialized[0] != loop_thread
        raise OSError('snapshot unavailable')
    monkeypatch.setattr(db, 'init_db', init)
    monkeypatch.setattr(db, 'get_active_ledger_entries', broken)
    with pytest.raises(OSError, match='snapshot unavailable'):
        await main.load_all_data(str(year))
