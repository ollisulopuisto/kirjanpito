import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rebuild_accounting import find_statement_file


def test_find_statement_file_in_subdirectories(tmp_path):
    year_dir = tmp_path / "2026"
    tiliotteet_dir = year_dir / "tiliotteet" / "ajantasaiset"
    tiliotteet_dir.mkdir(parents=True)

    stmt_file = tiliotteet_dir / "statement_100000002_EUR_2026-01-01_2026-08-03.csv"
    stmt_file.write_text("TransferWise ID,Date,Date Time,Amount,Currency,Description\n")

    found = find_statement_file(str(year_dir), "100000002")
    assert found is not None
    assert os.path.basename(found) == "statement_100000002_EUR_2026-01-01_2026-08-03.csv"
    assert "tiliotteet" in found

def test_find_statement_file_fallback_root(tmp_path):
    year_dir = tmp_path / "2026"
    year_dir.mkdir(parents=True)

    stmt_file = year_dir / "statement_100000002_EUR_2026-01-01_2026-07-20.csv"
    stmt_file.write_text("TransferWise ID,Date,Date Time,Amount,Currency,Description\n")

    found = find_statement_file(str(year_dir), "100000002")
    assert found is not None
    assert os.path.basename(found) == "statement_100000002_EUR_2026-01-01_2026-07-20.csv"
