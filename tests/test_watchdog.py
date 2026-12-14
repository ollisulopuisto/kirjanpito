import os
import shutil

import pytest

from watchdog_watch import scan_incoming


@pytest.fixture
def temp_incoming():
    # Use a temp directory inside the workspace root to comply with sandbox rules
    root_dir = os.path.dirname(os.path.dirname(__file__))
    incoming_dir = os.path.join(root_dir, ".temp_test_incoming")
    if os.path.exists(incoming_dir):
        shutil.rmtree(incoming_dir)
    os.makedirs(incoming_dir, exist_ok=True)
    yield incoming_dir
    if os.path.exists(incoming_dir):
        shutil.rmtree(incoming_dir)


def test_scan_incoming_detects_new_files(temp_incoming):
    state = {}

    # First scan on empty dir
    new_files, state = scan_incoming(temp_incoming, state)
    assert len(new_files) == 0

    # Create a new file
    file1 = os.path.join(temp_incoming, "test.csv")
    with open(file1, "w") as f:
        f.write("hello")

    # Second scan should detect the file
    new_files, state = scan_incoming(temp_incoming, state)
    assert len(new_files) == 1
    assert "test.csv" in new_files

    # Third scan should not detect anything new
    new_files, state = scan_incoming(temp_incoming, state)
    assert len(new_files) == 0
