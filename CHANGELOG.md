# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Calendar Versioning](https://calver.org/).

## [Unreleased]

### Added
- **Palkanmaksu TUI:ssa (`h`):** lomakkeesta tehdään laskelma verokortin mukaan, ja vahvistuksen jälkeen lähtee palkkatietoilmoitus, kirjataan tosite ja tehdään Wise-luonnos. Palkan voi antaa bruttona, nettona tai yhtiön kokonaiskuluna, ja laskelma näyttää vaikutuksen tilikauden tulokseen ja yhteisöveroon (18 % vuodesta 2027). Osakaslainan voi kuitata nettopalkasta. Vuoden 2027 sairausvakuutusmaksu 1,87 %.
- **Erillisilmoitus automaattisesti (`payroll_schedule.py`):** palkkakuukauden erillisilmoitus lähtee tulorekisteriin seuraavan kuun 3. päivästä alkaen. Epäselväksi jäänyttä lähetystä ei toisteta.
- **Siirtyvät ostot (`x`):** tilauksesta velaksi kirjatun oston maksut kuittaavat velan myös seuraavalla tilikaudella ja useassa erässä, eivätkä kirjaudu uudeksi kuluksi. Myöhemmin saapuvan laskun kirjaaminen vaatii vahvistuksen.
- **ALV-kantojen tarkistus:** epäselvien tositteiden tarkistuslista sekä paikallinen, lähdelaskusta tarkistetun veroerittelyn käyttö raportilla ilman muutosta päiväkirjaan tai veron yhteissummaan.
- **Etusivu: laskun kuittaus maksetuksi:** osto- ja myyntilaskutaulukoissa on painike *Merkitse maksetuksi*, joka kirjaa laskun tilikauden `maksetut_laskut.json`:iin (pankkimatching ei näe esim. osamaksuja tai muulta tililtä maksettuja). Edellisen tilikauden maksamattomat laskut näkyvät nyt uuden vuoden Etusivulla, ja laskut sovitetaan myös viereisten tilikausien Wise-tiliotteisiin (vuodenvaihteen yli maksetut).
- **Kustannuspaikan merkitseminen TUI:ssa (`k`):** tositteelle voi asettaa kustannuspaikan Tositteet- ja Tilit-välilehdillä; valintalistassa on asetuksista, korjauksista ja päiväkirjasta tunnetut nimet, ja tyhjä arvo poistaa kohdistuksen. Arvo tallentuu `rebuild_overrides.json`:iin avaimella `Kustannuspaikka` (rivikohtainen arvo voittaa tositetason). Tositteen tietotaulukossa on uusi sarake `Kustannuspaikka`.
- **Päiväkirja-CSV:n valinnainen `Kustannuspaikka`-sarake:** `päiväkirja_cleaned.csv`:n otsikko on nyt `Pvm;Tosite;Tili;Selite;Debet €;Kredit €;Kustannuspaikka;Kirjanpito Escaped`. Lähdetiedosto `päiväkirja.csv` voi sisältää saman sarakkeen (ei pakollinen); sen arvo voittaa asetusten säännöt. Kaikki lukijat lukevat sarakkeet nimellä. `invoice_booking.append_voucher` kirjoittaa nyt tiedoston oman otsikon mukaisessa järjestyksessä (aiemmin kiinteä sarakelista olisi siirtänyt arvot väärille sarakkeille), ja `migrate_legacy_csv` tunnistaa `.bak`-kopion sarakenimillä.
- **Maventa environment helper (`maventa_client.py`):** Added `client_from_env()` to build a `MaventaClient` from `.env` / environment variables (`MAVENTA_CLIENT_ID`, `MAVENTA_CLIENT_SECRET`, `MAVENTA_VENDOR_API_KEY`, `MAVENTA_BASE_URL`).
- **TUI outgoing e-invoicing (`app.py`):**
  - Added the **Lähetä verkkolaskuna** (`#btn-sales-send-maventa`) action in the **Myyntilaskut** tab.
  - Added `send_sales_invoice_file()` and background worker `_send_sales_invoice_worker()` to send saved Finvoice 3.0 XML files via Maventa, prevent duplicate sends of already-sent invoices, and record Maventa delivery metadata (`via`, `maventa_id`, `status`, `sent_at`) in the invoice JSON sidecar.
  - Updated `refresh_sales_invoices()` to display `Lähetetty (Maventa)` for Maventa-sent invoices.
- **TUI incoming e-invoicing (`app.py`):**
  - Added the **Hae verkkolaskut (Maventa)** (`#btn-fetch-maventa`) action in the **Saapuneet kuitit** tab.
  - Added `fetch_maventa_invoices_for_root()` and background worker `_fetch_maventa_worker()` using `retention.archive_incoming()` to store incoming Finvoice XMLs, visual PDFs, and sidecars in `<tilikausi>/tositteet/verkkolaskut/`.
  - Extended `scan_receipt_folder()` and `refresh_receipts()` to include `<tilikausi>/tositteet/verkkolaskut/` (preferring `.xml` parsed with `finvoice_parser.parse_finvoice()` and skipping duplicate sibling `.pdf` files).
  - Updated `open_receipt()` and `BookReceiptModal.action_book()` to parse `.xml` e-invoices and archive the sibling `.pdf` (or `.xml` if no PDF exists) with its proper file extension.
- **Tests (`tests/test_maventa_tui.py`):** Added unit tests covering `client_from_env()`, sending/duplicate-send guards, incoming Maventa archiving, and e-invoice XML scanning.
- **Maventa-lähetyksen varmistukset:** lähetystä (POST `/v1/invoices`) ei yritetä uudelleen yhteysvirheen tai 5xx-vastauksen jälkeen, koska Maventa on voinut jo ottaa laskun vastaan; virheilmoitus kehottaa tarkistamaan tilan Maventasta. Saman laskun rinnakkainen lähetys estetään, lähetetty lasku merkitään vaikka vastaus olisi odottamaton, ja epäonnistunut merkintä ilmoitetaan Maventan tunnisteen kera. "Merkitse lähetetyksi" ei enää korvaa Maventan toimitustietoja. `MAVENTA_BASE_URL` vaatii https-osoitteen.
- **Atomiset kirjoitukset (`paths.atomic_write`):** myyntilaskun lähetysmerkintä sekä saapuneen verkkolaskun XML, PDF ja kuvailutiedosto kirjoitetaan väliaikaistiedoston ja `os.replace`n kautta. Kaatuminen kesken ei jätä puolikasta JSONia eikä puolikasta tositetta, jonka myöhempi nouto tulkitsisi jo arkistoiduksi.
- **Kaatumisen kesto muualla:** päiväkirjaan lisätty tosite kirjoitetaan koko päiväkirjan atomisena uudelleenkirjoituksena, joten katkennut kirjaus ei jätä täsmäämätöntä puolikasta tositetta, jota duplikaattitarkistus ei päästäisi korjaamaan; merkkisarakkeen lisäys ei voi katkaista päiväkirjaa. Wise-tiliote kirjoitetaan atomisesti, ja vanha tiliote korvataan kirjoittamalla sen paikalle ja nimeämällä uudelleen, joten samalle saldolle ei jää kahta tiedostoa. Myyntilaskun PDF, XML ja kuvailutiedosto kirjoitetaan atomisesti, ja kesken jääneen tallennuksen jäänteet siirretään sivuun (`.keskeytynyt-<aika>`) sen sijaan että ne estäisivät laskunumeron pysyvästi. Enable Banking -istunto tallennetaan atomisesti oikeuksin 0600. Rikkinäistä kuittien ohituslistaa ei enää kirjoiteta tyhjänä päälle.
- **Maventa-nouto oikeaa rajapintaa vasten (todennettu tuotannossa):** laskun sisältö haetaan `GET /v1/invoices/{id}?return_format=FINVOICE30` -kutsulla eikä `files`-listasta, jossa ovat vain liitteet ja joka on useimmiten tyhjä. Laskun kuva haetaan `return_format=ORIGINAL_OR_GENERATED_IMAGE`:lla. Listaus käy läpi kaikki sivut (100 laskua sivulla, `x-total-pages`), joten vanhimmat laskut eivät enää jää noutamatta. Jo arkistoitua laskua ei noudeta uudelleen, koska Maventa laskuttaa sisällön noudosta. Finvoice jäsennetään tavuina, jolloin ISO-8859-15-merkistö säilyy (ääkköset eivät enää muutu korvausmerkeiksi). `invoice_from_metadata` ottaa loppusumman verollisesta `sum_tax`-kentästä; `sum` on veroton.
- **Verkkolaskujen liitteet arkistoon:** laskun `files`-listan liitteet (esim. erittely-CSV) noudetaan ja tallennetaan hakemistoon `verkkolaskut/liitteet/<laskun nimi>/` tarkistussummineen, joten `verify_stored` valvoo myös niitä ja `archive.py` ottaa ne tilikausiarkistoon. Lähettäjän antama tiedostonimi siistitään (ei hakemistopolkuja, ei piilotiedostoja), ja samannimiset liitteet eivät korvaa toisiaan. Epäonnistunut liitteen nouto näytetään ja kirjataan kuvailutietoon, ja lasku noudetaan seuraavalla kerralla uudelleen; samoin ennen tätä muutosta arkistoidut laskut täydennetään liitteillä. Kuittilista ei näytä liitteitä erillisinä kuitteina.
- **Verkkolaskujen haun varmistukset:** levy-, `.env`- ja vastausmuotovirheet näytetään ilmoituksena eivätkä kaada käyttöliittymää; päällekkäistä hakua ei käynnistetä; metatieto, joka ei ole olio, kirjataan laskukohtaiseksi virheeksi.
- Testit aiemmin testaamattomille moduuleille: `tests/test_diagnostics.py` (16 testiä: summien jäsennys, pääkirjan luku, kaikkien yhdeksän tarkistuksen tulosteet), `tests/test_sales_invoice_registry.py` (12 testiä: rekisterin lataus, tallennus, duplikaattitarkistukset), `tests/test_import_kitsas.py` (5 testiä: kopiointi, vuoden poiminta, peruutus, virheet) ja `tests/test_check_dups.py` (6 testiä: ryhmittely, summat, aikaikkuna).

### Fixed
- **Vähennyskelvottomat kulut 6B-laskelmassa ja tuloveroarviossa:** veronkorotukset, myöhästymismaksut ja verojen viivästysseuraamukset (8770–8800, 8867, 8870, 9540) eivät enää pienennä verotettavaa tuloa.
- **Jälleenrakennus TUI:sta erillisellä datakansiolla:** `rebuild_accounting.py` haetaan koodikansiosta eikä `KIRJANPITO_ROOT`-kansiosta.
- **Tuloslaskelman CSV/PDF, erät 9000-:** RAHOITUSTUOTOT JA -KULUT -otsikko näytti aina 0,00, tuloverot listattiin rahoituserien alle ja viimeinen rivi oli nimetty "ennen veroja", vaikka verot oli vähennetty. Nyt rakenne on PMA:n kaavan mukainen: rahoituserät nettona (kulut negatiivisina), *Voitto (-tappio) ennen tilinpäätössiirtoja ja veroja*, tilinpäätössiirrot, tuloverot ja *TILIKAUDEN VOITTO (-TAPPIO)*.
- Queued report printing retains its requested fiscal year and does not refresh the current view from failed or old-year output.
- Budget comparison shows an explicit read error instead of reporting differences against sample numbers when settings are unreadable; explicit empty budgets retain zero amounts.
- Budget editor refuses unreadable settings instead of displaying replacement sample amounts; an explicitly empty budget stays empty.
- Optional LLM extraction no longer hides internal code failures as partial invoice success; expected API, response-validation and file failures retain the deterministic parse. Credential checks only tolerate unreadable environment files.
- `archive.py`: tilikausiarkiston tiedostonimeen liitetään aina yrityksen nimen alkuperäisen arvon 8 merkin SHA-256-tiiviste (`tilikausiarkisto_<nimi>-<tiiviste>_<vuosi>.zip`), joten `A+B Oy` ja `A B Oy` eivät enää kirjoita toistensa päälle. Vuoden nimeen tiiviste tulee vain, jos arvossa on muutakin kuin kirjaimia ja numeroita. Saman yrityksen vanha, tiivisteetön arkisto siirretään uudelleenajossa nimelle `.zip.korvattu` (ei poisteta); toisen yrityksen tai lukukelvoton paketti jätetään koskematta. Polkupakoa koskeva regressiotesti luo nyt välihakemiston, jotta se todella kaatuu ennen #63:n korjausta.
- `check_dups.py` ei enää ajaudu tuotaessa (`import`), vaan logiikka on funktioissa `load_vouchers` / `find_near_duplicates` / `main`. Päiväkirjan polun voi antaa argumenttina; tuloste ja 14 vuorokauden sääntö ennallaan.
- `tests/test_conftest_guard.py`: oikean aineiston vahdin testi ohitetaan puhtaassa checkoutissa (esim. CI), jossa aineistoa ei ole lainkaan. Aineiston sisältävällä koneella testi vaatii edelleen vahdin olevan valveilla.
- `pyproject.toml`: `asyncio_default_fixture_loop_scope = "function"` lukitsee pytest-asyncion kalastuslaajuuden ja poistaa joka ajolla toistuvan deprecation-varoituksen.
- `tests/test_secret_storage.py`: kaksi testiä oletti checkout-hakemiston nimeksi "kirjanpito" ja kaatuivat kaikkialla muualla (esim. CI tai toinen työkopio). Vertaus tehdään nyt todelliseen `project_root()`:iin; testien tarkoitus (projektijuori viimeisenä .env-haussa) säilyy.

### Added
- `sales_invoice.py`: myyntilaskun teko JSON-kuvauksesta. Juokseva laskunumero luetaan tallennetuista laskuista, viitenumero johdetaan numerosta 7-3-1-tarkisteella, ja lasku tallentuu hakemistoon `<tilikausi>/tositteet/myyntilaskut/` PDF:nä, Finvoice 3.0 -XML:nä ja kuvailutiedostona (SHA-256 tallennushetkellä). Sijainti on `tositteet/`-puussa, joten `archive.py` paketoi lähetetyt laskut tilikausiarkistoon ilman erillistä sääntöä.
- `sales_invoice_pdf.py`: myyntilaskun tulostus PDF:ksi arvonlisäverolain 209 e §:n vaatimin merkinnöin (veron peruste ja vero verokannoittain, myyjän Y-tunnus, juokseva numero) sekä maksutiedot IBAN- ja viitenumeroineen.
- `csv_safety.py`: CSV-solujen suojaus taulukkolaskennan kaavatulkinnalta.
- `config.private_key_warnings()` ja `config.storage_warnings()`: Wisen SCA-yksityisavaimen säilytys tarkastetaan samoin kuin `.env`-tiedoston, eli pilvisynkronoinnin ja tiedosto-oikeuksien osalta.

### Security
- `archive.py`: tilikausiarkiston tiedostonimeen tulevat yrityksen nimi ja tilikausivuosi puhdistetaan polkunerottimista ja muista erikoismerkeistä (`_sanitize_filename_component`), jottei konfiguraation arvo voi kirjoittaa ZIP-arkistoa tilikausihakemiston ulkopuolelle.
- Päiväkirjaan, pääkirjaan ja raportteihin kirjoitettava selite suojataan kaavainjektiolta: laskun lähettäjän valitsema nimi, joka alkaa merkillä `=`, `+`, `-` tai `@`, tulkittiin Excelissä ja LibreOfficessa kaavaksi. Rahamäärät tunnistetaan luvuiksi eikä niitä muuteta.
- `finvoice_parser.parse_finvoice()` hylkää DOCTYPE-määrittelyn ja yli 10 Mt:n sanoman. ElementTree ei nouda ulkoisia entiteettejä, mutta laajentaa sisäiset, joten lähettäjä pystyi varaamaan jäsentimen muistin.
- Maventan tunnistautumisvirhe ei enää toista vastauksen runkoa, joka voi kaiuttaa lähetetyt tunnuskentät lokiin.
- `.env.example` ohjaa Wisen yksityisavaimen synkronoinnin ulkopuolelle; `make_signer()` laajentaa polun kotihakemistolyhenteestä.
- `incoming/`-hakemiston aineisto (Verohallinnon tiliotteet) poistettu versionhallinnasta ja suljettu `.gitignoressa`. Vanhat versiot ovat yhä git-historiassa.
- `csv_safety.py`: kaavamerkkeihin lisätty putki (`|`), joka on DDE-komentojen erotinmerkki. `escape_cell` suojaa nyt myös |-alkuiset solut ja `unescape_cell` purkaa suojauksen symmetrisesti.

## [v26.06.13.31] - 2026-06-13

### Fixed
- Fixed a `shutil.SameFileError` crash in `import_kitsas.py` when importing files that are already mapped as symlinks or located in nested workspace locations.
- Improved automatic candidate path detection in `import_kitsas.py` to check both root-level and year-nested export locations (e.g. `2025/kitsas-export/...`).

## [v26.06.13.30] - 2026-06-13

### Added
- Added `import_kitsas.py` command-line helper tool to easily copy/import physical receipts and attachments from a local Kitsas export folder to the workspace year directory.
- Updated `README.md` documentation with instructions on how to use `import_kitsas.py`.

## [v26.06.12.29] - 2026-06-12

### Added
- Added recursive scanning and packaging of physical attachment files inside `liitteet` subdirectory during compliance ZIP archive creation.

## [v26.06.12.28] - 2026-06-12

### Added
- Added recursive scanning and packaging of physical receipt files inside `tositteet` subdirectory during compliance ZIP archive creation.

## [v26.06.12.27] - 2026-06-12

### Added
- Added `archive.py` to compile legally compliant sähköinen tilikirja / arkistopaketti packages.
- Added "Luo arkisto (a)" button and hotkey `a` to the TUI to generate the compliance archive.
- Added unit tests for archive creation in `tests/test_archive.py`.

## [v26.06.12.26] - 2026-06-12

### Changed
- Removed references to Kitsas software in README.md and tilinpaatos_pohja.txt.

### Added
- Documented automatic calculations for equity changes (oman pääoman muutokset) and distributable equity (jakokelpoinen pääoma).

## [v26.06.12.25] - 2026-06-12

### Changed
- Updated README.md and progress.md documentation to reflect the final unified app state and recent features.

## [v26.06.12.24] - 2026-06-12

### Added
- Added automatic company size classification (Mikroyritys, Pienyritys, Suuryritys) estimation based on Finnish legal limits.
- Added dynamic TUI suggestion label in `EditCompanyInfoModal` that updates the recommended class in real-time as personnel count changes.
- Added a "Käytä ehdotusta" button to instantly apply the recommended class in the select dropdown.
- Added automatic configuration initialization on first application start to estimate and write `company_class` and initial tags to `rebuild_config.json`.
- Added unit tests for classification suggestions in `tests/test_budget.py`.

## [v26.06.12.23] - 2026-06-12

### Added
- Implemented TUI company profile editor (button, hotkey `c`, modal dialog `EditCompanyInfoModal` for editing company name, business ID, yhtiömuoto, and kotipaikka).
- Added support for complex Kitsas-style PMA financial statement template syntax:
  - Conditional blocks `?muoto=oy` / `?muoto=tmi`.
  - Section/Comment tags `#TAGNAME` filtering.
  - Multi-variable brackets (e.g. `{{e2251..226 e2371}}`).
  - Prefix support for start balance (`s`/`S`), changes (`d`/`D`), and end balance/totals (`e`/`E`/`t`/`T`) across current and previous years.
  - Substituted HTML lists, table rows, and signature cells with neatly aligned layouts in plain-text and PDF outputs.
- Overwrote `tilinpaatos_pohja.txt` with the expanded PMA statement template.
- Added unit tests for the TUI company info editor in `tests/test_budget.py`.

## [v26.06.12.22] - 2026-06-12

### Added
- Added manual print action to generate all PDF/CSV reports directly from the TUI.
- Added a "Tulosta PDF-raportit (p)" button to the "Yhteenveto" tab and mapped it to the `p` hotkey.
- Added styled success/error toast notifications in the TUI when PDF generation succeeds or fails.
- Added unit tests for the print action in `tests/test_budget.py`.

## [v26.06.12.21] - 2026-06-12

### Added
- Implemented styled PDF report exports (Profit & Loss and Balance Sheet) natively using ReportLab.
- Added automatic PDF generation during the rebuild process to year directories (`tuloslaskelma.pdf` and `tase.pdf`).
- Added customizable metadata properties (`company_name`, `business_id`) to `rebuild_config.json`.
- Added unit tests for PDF exports in `tests/test_report_export.py`.

## [v26.06.12.20] - 2026-06-12

### Fixed
- Fixed CSS parsing error in `EditBudgetModal` (`align` property syntax) that caused the app to crash when clicking the edit button.

## [v26.06.12.19] - 2026-06-12

### Added
- Implemented TUI budget editing: added `EditBudgetModal` screen, "Muokkaa budjettia" button, and `e` keybinding support on the "Budjetti" tab.
- Added automatic config updates to `rebuild_config.json` upon budget edits, followed by an immediate data rebuild.
- Added unit and integration tests verifying budget editing saves and rebuild updates.

## [v26.06.12.18] - 2026-06-12

### Changed
- Ignored SQLite database files (`*.db`) in `.gitignore` to prevent committing local databases containing private financial records.

## [v26.06.12.17] - 2026-06-12

### Changed
- Aligned "Budjetti" and "Poistetut" tab positions in the TUI window layout in [app.py](app.py) to match the order of F1-F11 function keys.

## [v26.06.12.15] - 2026-06-12

### Added
- Implemented monthly budget comparison logic in [budget.py](budget.py).
- Added unit tests in [tests/test_budget.py](tests/test_budget.py) verifying monthly actuals vs budget comparison and CSV export under TDD.
- Added default `budget` section in `rebuild_config.json` and fallback default budget in `rebuild_accounting.py`.
- Updated [rebuild_accounting.py](rebuild_accounting.py) to calculate and output `budjettivertailu_cleaned.csv` if a budget exists.
- Added a new "Budjetti" tab/pane in [app.py](app.py) showing the budget comparison with color-coded variance and percentage variance.
- Added keybindings (`F11` / `Alt+F11`) to switch to the "Budjetti" tab.

## [v26.06.12.9] - 2026-06-12

### Added
- Implemented financial statement generator (`financial_statement.py`) supporting placeholder replacement for metadata (company_name, business_id, year) and account range balances.
- Added comprehensive unit tests in `tests/test_financial_statement.py` covering metadata substitution, balance signs for all account types (asset, liability/equity, revenue, expense), and formatting configurations.

## [v26.06.12.13] - 2026-06-12

### Added
- Added [reports.py](reports.py) containing the `export_reports` function to format and write the Profit & Loss (Tuloslaskelma) and Balance Sheet (Tase) reports to CSV.
- Created [tests/test_report_export.py](tests/test_report_export.py) containing unit tests for `export_reports` under TDD.
- Implemented SQLite database layer in [db.py](db.py) and unit tests in [tests/test_db.py](tests/test_db.py) to support SQLite tables for vouchers and journal_entries, active entries queries, soft deletes, restores, and dynamic ledger calculations.
- Added watchdog directory monitor in [watchdog_watch.py](watchdog_watch.py) with tests in [tests/test_watchdog.py](tests/test_watchdog.py) to monitor the `incoming/` directory and trigger rebuilds.
- Integrated Facet Search filters (by account number, text keyword, date range, or amount) into the 'Tositteet' tab in [app.py](app.py).
- Implemented a monthly Profit & Loss comparison report (monthly columns) using a Rich Table in the 'Tuloslaskelma' tab in [app.py](app.py).
- Added a "Poistetut" tab in [app.py](app.py) to display soft-deleted vouchers with restore capability.

### Changed
- Integrated `export_reports` into [rebuild_accounting.py](rebuild_accounting.py) to write `tuloslaskelma_cleaned.csv` and `tase_cleaned.csv` alongside `päiväkirja_cleaned.csv`.
- Updated [rebuild_accounting.py](rebuild_accounting.py) to automatically create the year directory if it does not exist.
- Modified [rebuild_accounting.py](rebuild_accounting.py) to write daybook entries directly to the SQLite database and prune stale entries.
- Updated [app.py](app.py) and [main.py](main.py) to read ledger/journal records from the SQLite database instead of CSV files (with backwards-compatible CSV fallbacks).
- Added keybindings in [app.py](app.py) for soft-delete (`Delete`) and restore (`u`).

## [v26.06.11.8] - 2026-06-11

### Fixed
- Fixed "Tosite-aukot" (Voucher gaps) detection to correctly extract and display the year suffix (e.g. `/25` for 2025 entries) and prevent different years' numbers from mixing.
- Refined the "Väärät vastatilit" (Wrong counter-accounts) check to associate bank statement entries with counter-account entries within the same voucher (using date and description matching), reducing false positives from 8016 down to 95 highly accurate results.
- Added `v6/` directory to `.gitignore` to prevent committing local financial CSV data to Git.
- Fixed `test_exchange.py` mock responses to properly encode XML data to bytes.

## [v26.03.26.7] - 2026-03-26

### Fixed
- Refined "Väärät vastatilit" (Wrong counter-accounts) check to only apply to 'MT' and 'T' vouchers, reducing false positives for other voucher types (e.g. 'HY').
- Improved bank reconciliation to handle one-to-many splits (Sanoma-tapaus) by grouping ledger entries by voucher ID.
- Added warning for ML/OL (Invoice) vouchers recorded directly on bank account 1910.
- Increased tolerance for currency/USD transactions to handle exchange rate differences and fees.
- Prioritized T/MT (Transfer) vouchers in matching to avoid false positives with misclassified invoices.
- Improved internal transfer symmetry check (Rule 5) to include accounts 1911 (ALV) and 1984 (Currency).
- Use voucher IDs for more reliable matching of internal transfers within the same transaction.
- Added voucher-based grouping to bank statement matching to handle one-to-many splits (e.g. Sanoma).
- Added 1911 and 1984 to allowed counter-accounts for bank account 1910.

### Added
- Automated EUR conversion for USD/Wise transactions by reading "Exchange To Amount" from CSV.
- "Double Entry" detection: Alerts if both an invoice (ML/OL) and a payment (MT/T) are on the bank account.
- "Currency Account Activity" check: Warns if there are many USD transactions but few entries on account 1984.
- "Running Balance Continuity" check: Compares daily net changes between bank and ledger to find hidden gaps.
- Enhanced "1-to-many" matching using combinations of up to 3 ledger entries.

## [v26.03.26.6] - 2026-03-26

### Fixed
- Fixed DataTable scrolling within TabbedContent by explicitly setting `height: 1fr` for the table and its switcher.
- Added scroll support for the summary text.

## [v26.03.26.5] - 2026-03-26

### Fixed
- Fixed DataTable focus and scrolling issue by setting `cursor_type="row"`.

## [v26.03.26.4] - 2026-03-26

### Added
- Rule 1: Fuzzy date matching (5-day window) for bank transactions.
- Rule 2: Tolerance threshold (0.05 € or 0.1%) for exchange rate/fee differences.
- Rule 3: Sequence gap check for voucher numbering (T/OL/ML).
- Rule 4: Account type validation (warning on direct expense/income entries instead of receivables/payables).
- Rule 5: Same-day symmetry requirement for internal transfers (1910 vs 1912).
- Rule 6: Recognition of small recurring items (Cashback/Interest) without requiring matching.
- Rule 7: Negative balance monitoring for the bank account (1910).
- New TUI tabs: "Tosite-aukot", "Väärät vastatilit", and "Negatiivinen saldo".

### Fixed
- Fixed application crash when formatting USD transactions without exchange rates.
- Improved exchange rate fetching to cover full historical data from ECB.

## [v26.03.26.3] - 2026-03-26

### Changed
- Translated all internal terminology and UI to Finnish (Tase, Pääkirja, Pankkitapahtuma, jne.).
- Renamed internal classes and variables for better domain alignment.
- Improved `parse_balance_sheet` robustness to handle varied CSV quoting/spacing.

## [v26.03.26.2] - 2026-03-26

### Added
- Rule 1: Searching for combinations of two ledger entries for one-to-many bank transactions (Sanoma-tapaus).
- Rule 2: Alarm for direct bank account (1910) entries of invoices (ML/OL) vs payments (MT/T) (Helsingin Yliopisto -tapaus).
- Rule 3: Support for "Jar" (moved to/from) terminology for internal transfers (account 1912).
- Status column in the Unmatched Bank table and Reason/Issue columns in Duplicates/Internal Transfers tables.

### Changed
- Refactored `Reconciler` methods in `logic.py` to return descriptive tuples instead of raw models.
- Updated `app.py` UI to display these descriptions/alarms.

## [v26.03.26.1] - 2026-03-26

### Added
- Initial version with reconciliation logic for bank 1910 and Wise statements.
- Balance sheet mismatch detection.
- Internal transfer symmetry check.

