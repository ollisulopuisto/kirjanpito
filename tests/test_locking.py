import os
import shutil
from unittest.mock import patch

import pytest

from rebuild_accounting import main as rebuild_main


def test_rebuild_honors_lock_file(tmp_path):
    # Setup dummy directory structure
    root_dir = tmp_path / "root"
    year_dir = root_dir / "2025"
    os.makedirs(root_dir, exist_ok=True)
    os.makedirs(year_dir, exist_ok=True)
    
    # Copy tilikartta.csv from root
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    shutil.copy(os.path.join(project_root, "tilikartta.csv"), os.path.join(root_dir, "tilikartta.csv"))
    
    # Copy rebuild_config.json if it exists
    config_path = os.path.join(project_root, "rebuild_config.json")
    if os.path.exists(config_path):
        shutil.copy(config_path, os.path.join(root_dir, "rebuild_config.json"))
        
    # Create a simple dummy päiväkirja.csv for year 2025
    # Must have correct format and headers
    with open(os.path.join(year_dir, "päiväkirja.csv"), "w", encoding="utf-8") as f:
        f.write("Pvm;Tosite;Tili;Selite;Debet €;Kredit €\n")
        f.write("01.01.2025;T100/25;2871 Ostovelat;Dummy;100,00;0,00\n")
        f.write("01.01.2025;T100/25;8510 Matkapuhelinkulut;Dummy;0,00;100,00\n")
        
    # Mock root_dir in rebuild_accounting to point to our temp root_dir
    with patch("rebuild_accounting.root_dir", str(root_dir)):
        # 1. Run without finalize
        rebuild_main(year="2025", finalize=False)
        
        # Verify that 'locked' file was NOT created
        lock_file = os.path.join(year_dir, "locked")
        assert not os.path.exists(lock_file)
        
        # 2. Run with finalize
        rebuild_main(year="2025", finalize=True)
        
        # Verify that 'locked' file WAS created
        assert os.path.exists(lock_file)
        
        # Remove the generated cleaned daybook so we can tell whether a locked
        # year is rebuilt at all.
        cleaned_daybook = os.path.join(year_dir, "päiväkirja_cleaned.csv")
        if os.path.exists(cleaned_daybook):
            os.remove(cleaned_daybook)

        # 3. A locked year must REFUSE to rebuild. Its statements and tax return
        #    have already been filed, so regenerating them would replace filed
        #    figures with unfiled ones.
        with pytest.raises(SystemExit):
            rebuild_main(year="2025", finalize=False)
        assert not os.path.exists(cleaned_daybook)

        # 4. --force is the deliberate override, and a locked year still
        #    finalizes (renumbers vouchers) when forced.
        rebuild_main(year="2025", finalize=False, force=True)

        # Verify that daybook was generated
        assert os.path.exists(cleaned_daybook)

        # Read the daybook to verify the voucher was renumbered sequentially (e.g. 1/25) instead of raw T100/25
        with open(cleaned_daybook, "r", encoding="utf-8") as f:
            content = f.read()
        assert "1/25" in content
        assert "T100/25" not in content
