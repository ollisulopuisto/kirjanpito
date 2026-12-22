import logging
import os
import time

logger = logging.getLogger(__name__)


def scan_incoming(
    incoming_dir: str, state: dict[str, tuple[float, int]]
) -> tuple[list[str], dict[str, tuple[float, int]]]:
    """
    Scans the incoming_dir for files.
    Compares the current list and file attributes (mtime, size) against the previous state.
    Returns:
        A list of new/modified file basenames, and the updated state.
    """
    if not os.path.exists(incoming_dir):
        return [], {}

    current_state = {}
    new_or_modified = []

    for filename in os.listdir(incoming_dir):
        filepath = os.path.join(incoming_dir, filename)
        if not os.path.isfile(filepath):
            continue
        try:
            stat = os.stat(filepath)
            mtime = stat.st_mtime
            size = stat.st_size
            current_state[filename] = (mtime, size)

            # Check if new or modified
            if filename not in state:
                new_or_modified.append(filename)
            else:
                prev_mtime, prev_size = state[filename]
                if abs(mtime - prev_mtime) > 0.01 or size != prev_size:
                    new_or_modified.append(filename)
        except OSError:
            # File might be in transition/locked, skip for now
            continue

    return new_or_modified, current_state


def trigger_rebuild(year: str) -> None:
    print(f"Triggering accounting rebuild for {year}...")
    try:
        from rebuild_accounting import main as rebuild_main

        rebuild_main(year=year, finalize=False)
        print("Rebuild completed successfully.")
    except Exception:
        logger.exception("Accounting rebuild failed for year %s", year)


def main() -> None:
    import argparse
    from datetime import datetime
    
    current_year = str(datetime.now().year)
    parser = argparse.ArgumentParser(description="Watchdog for accounting receipts")
    parser.add_argument("--year", default=current_year, help=f"Accounting year to rebuild (default: {current_year})")
    args = parser.parse_args()
    
    from paths import project_root

    root_dir = project_root()
    incoming_dir = os.path.join(root_dir, "incoming")
    os.makedirs(incoming_dir, exist_ok=True)

    print(f"Starting watchdog on incoming folder: {incoming_dir} for year {args.year}")
    print("Press Ctrl+C to stop.")

    # Initialize state
    _, state = scan_incoming(incoming_dir, {})

    try:
        while True:
            time.sleep(2.0)
            new_files, state = scan_incoming(incoming_dir, state)
            if new_files:
                print(f"New or modified files detected: {', '.join(new_files)}")
                trigger_rebuild(args.year)
    except KeyboardInterrupt:
        print("\nStopping watchdog.")


if __name__ == "__main__":
    main()
