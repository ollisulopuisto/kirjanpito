import hashlib
import json
import os
import zipfile


def calculate_sha256(filepath: str) -> str:
    """Calculates the SHA-256 hash of a file."""
    sha256 = hashlib.sha256()
    with open(filepath, "rb") as f:
        while chunk := f.read(8192):
            sha256.update(chunk)
    return sha256.hexdigest()


def _legacy_sanitize(value: str) -> str:
    """Edellisen version (ennen tiivistettä) siistintä: vain vanhojen
    arkistopolkujen tunnistamiseen."""
    cleaned = "".join(
        ch if (ch.isalnum() or ch in "-_") else "_" for ch in str(value)
    )
    return cleaned or "nimeton"


def _master_sanitize(value: str) -> str:
    """Siistin versio, joka ehti masteriin (#65): tiiviste vain, jos arvossa on
    muutakin kuin kirjaimia, numeroita, yhdysviivoja ja välilyöntejä. Vain
    vanhojen arkistopolkujen tunnistamiseen."""
    original = str(value)
    cleaned = _legacy_sanitize(original)
    if any(not (ch.isalnum() or ch in "- ") for ch in original):
        digest = hashlib.sha256(original.encode("utf-8")).hexdigest()[:8]
        cleaned = f"{cleaned}-{digest}"
    return cleaned


def _sanitize_filename_component(value: str, *, always_digest: bool = True) -> str:
    """Palauttaa arvon tiedostonimen osaksi sopivana.

    Yrityksen nimi ja tilikausivuosi tulevat konfiguraatiosta, eivätkä ne
    saa sisältää polkunerottimia tai ..-osia: muuten arkisto voisi
    kirjoittautua year_dir-hakemiston ulkopuolelle. Säilytetään kirjaimet
    (myös ääkköset), numerot, alaviiva ja yhdysviiva; muut merkit
    korvautuvat alaviivalla.

    Siistiminen on häviöllistä ('A+B Oy' ja 'A B Oy' päätyisivät samaan
    nimeen, ja toisen pakkaus typistäisi toisen arkiston). Siksi nimeen
    liitetään aina alkuperäisen arvon vakaa tiiviste, myös tavalliseen nimeen:
    muuten kirjaimellinen nimi 'A B Oy-<tiiviste>' voisi törmätä siistittyyn
    nimeen. Vuodella tiiviste liitetään vain, jos arvossa on muutakin kuin
    kirjaimia ja numeroita.
    """
    original = str(value)
    cleaned = _legacy_sanitize(original)
    if always_digest or not original.isalnum():
        digest = hashlib.sha256(original.encode("utf-8")).hexdigest()[:8]
        cleaned = f"{cleaned}-{digest}"
    return cleaned


def _archive_filename(company_name: str, year: str) -> str:
    return (
        f"tilikausiarkisto_{_sanitize_filename_component(company_name)}"
        f"_{_sanitize_filename_component(year, always_digest=False)}.zip"
    )


def _legacy_archive_paths(year_dir: str, company_name: str, year: str):
    """Aiemmat nimeämiskäytännöt: pelkkä siistitty nimi ja masterin tiivistesääntö."""
    seen = []
    for clean in (_legacy_sanitize, _master_sanitize):
        path = os.path.join(
            year_dir, f"tilikausiarkisto_{clean(company_name)}_{clean(year)}.zip"
        )
        if path not in seen:
            seen.append(path)
    return seen


def _archive_owner_matches(path: str, company_name: str) -> bool:
    """Nimeääkö paketin luettelo tämän yrityksen? Lukukelvoton paketti ei täsmää."""
    try:
        with zipfile.ZipFile(path) as z:
            index = z.read("luettelo_aineistoista.txt").decode("utf-8")
    except (OSError, KeyError, UnicodeError, zipfile.BadZipFile, NotImplementedError):
        return False
    return f"- Yrityksen nimi: {company_name}\n" in index


def _refuse_to_overwrite_foreign_archive(zip_path: str, company_name: str) -> None:
    """ZipFile 'w' typistää olemassa olevan tiedoston. Jos polussa on jo toisen
    yrityksen (tai tuntemattoman) arkisto, sitä ei kirjoiteta yli."""
    if os.path.exists(zip_path) and not _archive_owner_matches(zip_path, company_name):
        raise FileExistsError(
            f"{zip_path} on jo olemassa eikä se ole tämän yrityksen arkisto; "
            "sitä ei kirjoiteta yli. Siirrä tai poista se käsin."
        )


def _unique_aside_path(path: str) -> str:
    target = path + ".korvattu"
    n = 1
    while os.path.exists(target):
        target = f"{path}.korvattu.{n}"
        n += 1
    return target


def _set_aside_legacy_archive(
    year_dir: str, company_name: str, year: str, current_path: str
) -> None:
    """Siirtää saman yrityksen vanhannimiset arkistot sivuun (.korvattu).

    Aiemmilla nimeämissäännöillä syntynyt arkisto, jonka luettelo nimeää tämän
    yrityksen, on uuden arkiston vanhentunut edeltäjä, ja kaksi kelvolliselta
    näyttävää pakettia vierekkäin voisi johtaa vanhan aineiston käyttöön.
    Tiedostoa ei poisteta, eikä aiempaa .korvattu-kopiota kirjoiteta yli. Toisen
    yrityksen tai lukukelvottoman paketin annetaan olla.
    """
    for legacy in _legacy_archive_paths(year_dir, company_name, year):
        if legacy == current_path or not os.path.isfile(legacy):
            continue
        if _archive_owner_matches(legacy, company_name):
            os.replace(legacy, _unique_aside_path(legacy))


def create_compliance_archive(year_dir: str, year: str, root_dir: str) -> str:
    """
    Creates a legally compliant ZIP archive of all accounting books, statement documents,
    banking files, and overrides for the specified financial year.
    Generates 'luettelo_aineistoista.txt' (index of books/materials) and 'checksums.sha256'.
    """
    config_path = os.path.join(root_dir, "rebuild_config.json")
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            config = json.load(f)
    except FileNotFoundError:
        config = {}
    if not isinstance(config, dict):
        raise TypeError("Asetustiedoston pitää olla JSON-objekti.")

    company_name = config.get("company_name", "Esimerkki Yritys Oy")
    business_id = config.get("business_id", "1234567-8")
    kotipaikka = config.get("kotipaikka", "Helsinki")

    # Files to include
    targets = [
        "päiväkirja_cleaned.csv",
        "pääkirja_cleaned.csv",
        "tase_cleaned.csv",
        "tuloslaskelma_cleaned.csv",
        "alv_cleaned.csv",
        "budjettivertailu_cleaned.csv",
        "tilinpaatos.txt",
        "tilinpaatos.pdf",
    ]

    # Additional files (statements, overrides)
    additional_files = []

    # Scan for statement files
    if os.path.exists(year_dir):
        for f in os.listdir(year_dir):
            if (
                f.startswith(("statement_", "tilitapahtumat"))
            ) and f.endswith(".csv"):
                additional_files.append(f)

    # Let's verify files exist and make a manifest
    manifest_entries = []
    zip_filename = _archive_filename(company_name, year)
    zip_path = os.path.join(year_dir, zip_filename)

    # Temporary directory mapping for packing
    temp_files = {}

    # Copy files and calculate hashes
    for filename in targets + additional_files:
        full_path = os.path.join(year_dir, filename)
        if os.path.exists(full_path):
            file_hash = calculate_sha256(full_path)
            manifest_entries.append((filename, file_hash))
            temp_files[filename] = full_path

    # Copy config files that were used to reconstruct
    for cfg_name, cfg_path in [
        ("rebuild_config.json", config_path),
        ("rebuild_overrides.json", os.path.join(root_dir, "rebuild_overrides.json")),
    ]:
        if os.path.exists(cfg_path):
            file_hash = calculate_sha256(cfg_path)
            manifest_entries.append((cfg_name, file_hash))
            temp_files[cfg_name] = cfg_path

    # Recursively add subdirectories if they exist
    for folder_name in ["tositteet", "liitteet", "tiliotteet", "kuitit", "raportit"]:
        folder_path = os.path.join(year_dir, folder_name)
        if os.path.exists(folder_path) and os.path.isdir(folder_path):
            for root_folder, _, files in os.walk(folder_path):
                for file in files:
                    if file.startswith("."):
                        continue
                    full_path = os.path.join(root_folder, file)
                    rel_path = os.path.relpath(full_path, year_dir)
                    file_hash = calculate_sha256(full_path)
                    manifest_entries.append((rel_path, file_hash))
                    temp_files[rel_path] = full_path

    # Generate checksums file content
    checksums_content = ""
    for fname, fhash in manifest_entries:
        checksums_content += f"{fhash}  {fname}\n"

    # Generate luettelo_aineistoista.txt (Mandated by KPL 2:9 §)
    import datetime

    today_str = datetime.date.today().strftime("%d.%m.%Y")

    index_content = f"""========================================================================
LUETTELO KIRJANPIDOISTA JA AINEISTOISTA (KPL 2:9 §)
========================================================================

Yrityksen perustiedot:
- Yrityksen nimi: {company_name}
- Y-tunnus: {business_id}
- Kotipaikka: {kotipaikka}
- Tilikausi: 01.01.{year} - 31.12.{year}
- Arkiston luontipäivä: {today_str}

Tämä arkistopaketti muodostaa kirjanpitolain mukaisen sähköisen
tilikirjan ja tositetallenteen. Kaikkien aineistojen eheys on varmistettu
kryptografisilla SHA-256-tarkistussummilla, jotka löytyvät tästä arkistosta
tiedostosta 'checksums.sha256'.

------------------------------------------------------------------------
KIRJANPITOKIRJAT (Säilytysaika 10 vuotta tilikauden päättymisestä)
------------------------------------------------------------------------
- tilinpaatos.pdf / tilinpaatos.txt
  Lakisääteinen tilinpäätös (tase, tuloslaskelma ja liitetiedot).
- pääkirja_cleaned.csv
  Kirjanpidon pääkirja vienti- ja tilitasolla.
- päiväkirja_cleaned.csv
  Kirjanpidon päiväkirja kronologisessa järjestyksessä.
- tase_cleaned.csv / tuloslaskelma_cleaned.csv
  Kirjanpidon viralliset raportit ja taserakenteet.

------------------------------------------------------------------------
TOSITTEET JA PANKKIAINEISTOT (Säilytysaika 6 vuotta kalenterivuoden lopusta)
------------------------------------------------------------------------
- statement_*.csv / tilitapahtumat*.csv
  Alkuperäiset pankin tiliotteet (Wise) raakamuodossa.
- alv_cleaned.csv
  Tilikauden arvonlisäverolaskelmat ja veroilmoituskaudet.
- budjettivertailu_cleaned.csv
  Tilikauden budjettivertailuraportti.
- rebuild_config.json / rebuild_overrides.json
  Kirjanpidon jälleenrakennuksessa käytetyt säännöt, tiliöinnit ja
  manuaaliset korjausviennit (audit trail).
- tositteet/
  Alkuperäiset tositteet ja kuittitiedostot sähköisessä muodossa (jos siirretty arkistoon).
- tositteet/verkkolaskut/
  Saapuneet verkkolaskut Finvoice-XML:nä ja kuvallisena PDF:nä sekä kunkin
  laskun kuvailutiedosto (.json), jossa on välittäjän alkuperäinen metadata,
  noutohetki ja tiedostojen SHA-256 noutohetkellä. Verkkolaskuoperaattori ei
  ole lain tarkoittama arkisto eikä sitoudu säilyttämään laskuja, joten nämä
  kappaleet ovat alkuperäisiä tositteita, eivät kopioita.
- liitteet/
  Muut tilikauden liitetiedostot ja asiakirjat sähköisessä muodossa (jos siirretty arkistoon).

------------------------------------------------------------------------
KRYPTOGRAFINEN INTEGRITEETTI (SHA-256 CHECKSUMS)
------------------------------------------------------------------------
"""
    for fname, fhash in manifest_entries:
        index_content += f"- {fname}: {fhash}\n"

    index_content += """
------------------------------------------------------------------------
OHJEET SÄILYTYKSEEN JA VARMUUSKOPIOINTIIN
------------------------------------------------------------------------
Lainmukaisen säilytyksen takaamiseksi yrityksen johdon (hallituksen) on:
1. Säilytettävä tämä ZIP-paketti muuttumattomana vähintään lain vaatiman
   ajan (kirjanpitokirjat 10 vuotta, tositteet 6 vuotta).
2. Noudatettava 3-2-1 varmuuskopiointisääntöä:
   - 3 erillistä kopiota aineistosta.
   - 2 eri tallennusmediaa (esim. SSD-paikallislevy ja ulkoinen kiintolevy).
   - 1 varmuuskopio etäällä (esim. suojattu pilvitallennus).
3. Varmistettava, että aineisto on viranomaisen pyynnöstä saatavissa
   selvänä ja luettavana ilman viivettä.
========================================================================
"""

    # Write these generated compliance files to disk/temp and pack into ZIP
    _refuse_to_overwrite_foreign_archive(zip_path, company_name)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zipf:
        # Pack index file
        zipf.writestr("luettelo_aineistoista.txt", index_content)
        # Pack checksums file
        zipf.writestr("checksums.sha256", checksums_content)
        # Pack all target and additional files
        for arc_name, local_path in temp_files.items():
            zipf.write(local_path, arc_name)

    _set_aside_legacy_archive(year_dir, company_name, year, zip_path)

    return zip_path
