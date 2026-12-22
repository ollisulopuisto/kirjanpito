#!/usr/bin/env python3
import os
import shutil
import sys


def main():
    print("=== Kitsas-tositteiden ja -liitteiden tuontityökalu ===")

    from paths import project_root

    workspace_root = project_root()

    # Oletuspolut (etsitään useammasta mahdollisesta paikasta)
    # Kitsasin vienti on muotoa kitsas-export/<Yritys>/<tilikauden alku>.
    import glob

    candidate_sources = sorted(
        glob.glob(os.path.join(workspace_root, "kitsas-export", "*", "*"))
        + glob.glob(os.path.join(workspace_root, "[0-9]" * 4, "kitsas-export", "*", "*"))
    ) or [os.path.join(workspace_root, "kitsas-export")]

    # 1. Määritetään lähdehakemisto (argumenttina tai ehdotettuna oletuksena)
    source_dir = None
    if len(sys.argv) > 1:
        source_dir = sys.argv[1]
    else:
        for candidate in candidate_sources:
            if os.path.exists(candidate):
                source_dir = candidate
                break
        if not source_dir:
            source_dir = candidate_sources[0]

    # Jos lähdettä ei löydy suoraan oletuspaikasta, kysytään käyttäjältä
    if not os.path.exists(source_dir):
        print("\nOletusarvoista lähdehakemistoa ei löytynyt polusta:")
        print(f"  {source_dir}")
        user_source = input(
            "\nAnna Kitsas-vientihakemiston polku (esim. /polku/kitsas-export/YritysOy/2025-02-12): "
        ).strip()
        if user_source:
            source_dir = os.path.abspath(user_source)

    if not os.path.exists(source_dir):
        print(
            f"\nVIRHE: Hakemistoa '{source_dir}' ei ole olemassa. Keskeytetään tuonti."
        )
        sys.exit(1)

    # 2. Määritetään kohdehakemisto (vuosi)
    target_year = "2025"
    # Jos lähdekansiossa on vuosi, yritetään poimia se kansion nimestä (esim. "2025-02-12" -> "2025")
    basename = os.path.basename(source_dir)
    if len(basename) >= 4 and basename[:4].isdigit():
        target_year = basename[:4]

    target_dir = os.path.join(workspace_root, target_year)

    print("\nKäytetään seuraavia asetuksia:")
    print(f"  Lähde: {source_dir}")
    print(f"  Kohde: {target_dir} (Tilikausi {target_year})")

    confirm = input("\nHaluatko jatkaa tuontia? (k/e): ").strip().lower()
    if confirm not in ["k", "kyllä", "y", "yes"]:
        print("Tuonti peruttu.")
        sys.exit(0)

    folders_to_copy = ["tositteet", "liitteet"]
    os.makedirs(target_dir, exist_ok=True)

    for folder in folders_to_copy:
        src_folder_path = os.path.join(source_dir, folder)
        dest_folder_path = os.path.join(target_dir, folder)

        if not os.path.exists(src_folder_path):
            print(f"\nHuomautus: Kansiota '{folder}' ei löytynyt lähteestä. Ohitetaan.")
            continue

        os.makedirs(dest_folder_path, exist_ok=True)
        copied_count = 0

        # Käydään läpi kaikki tiedostot alihakemistoineen
        for root, dirs, files in os.walk(src_folder_path):
            rel_path = os.path.relpath(root, src_folder_path)
            current_dest_dir = (
                dest_folder_path
                if rel_path == "."
                else os.path.join(dest_folder_path, rel_path)
            )

            os.makedirs(current_dest_dir, exist_ok=True)

            for file in files:
                # Ohitetaan piilotiedostot (kuten .DS_Store tai ._tiedostot)
                if file.startswith("."):
                    continue

                src_file_path = os.path.join(root, file)
                dest_file_path = os.path.join(current_dest_dir, file)

                try:
                    shutil.copy2(src_file_path, dest_file_path)
                    copied_count += 1
                except shutil.SameFileError:
                    # Sama tiedosto (esim. symlinkin takia) - lasketaan silti kopioiduksi/olemassaolevaksi
                    copied_count += 1

        print(
            f"Tuotu kansio '{folder}': {copied_count} tiedostoa kopioitu/varmistettu kohteeseen."
        )

    print("\n=== Tuonti suoritettu onnistuneesti! ===")
    print("Seuraavaksi voit ajaa uudelleenrakennuksen tai avata TUI-sovelluksen:")
    print("  uv run app.py")


if __name__ == "__main__":
    main()
