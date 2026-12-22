import bisect
import re
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

import file_cache
import pdf_text_cache
from models import Paakirjavienti, Pankkitapahtuma, Tasevienti

# Selitteestä tunnistettavat toimittajat, joiden nimen pitää löytyä myös
# kuitin PDF-tekstistä ennen kuin tosite katsotaan tositteelliseksi.
# Aiemmin tämä oli kahdeksan rivin if/elif-ketju: tunnisteen lisääminen vaati
# koodimuutoksen, vaikka kyse on pelkästä luettelosta.
_PDF_VENDOR_KEYWORDS = (
    "dna",
    "hetzner",
    "moi",
    "kitsas",
    "google",
)


def _pdf_vendor_keywords():
    """Oletustunnisteet ja rebuild_config.json:n "kuittien_toimittajat"."""
    import json

    from paths import rebuild_config_path

    try:
        with open(rebuild_config_path(), encoding="utf-8") as f:
            extra = json.load(f).get("kuittien_toimittajat", [])
    except (OSError, ValueError, AttributeError):
        extra = []
    return _PDF_VENDOR_KEYWORDS + tuple(str(k).lower() for k in extra if str(k).strip())


def _is_opening_voucher(voucher_id) -> bool:
    """Avaavan saldon tosite (rebuild: AS1/<vv>)."""
    return str(voucher_id or "").upper().startswith("AS")


class Tasmauttaja:
    def __init__(
        self,
        paakirja: list[Paakirjavienti],
        pankkitapahtumat: list[Pankkitapahtuma],
        tase: list[Tasevienti],
    ):
        self.paakirja = paakirja
        self.pankkitapahtumat = pankkitapahtumat
        self.tase = tase
        try:
            import bank_accounts
            from paths import project_root

            registry = bank_accounts.load_from_file(project_root())
        except (OSError, ValueError):
            import bank_accounts

            registry = bank_accounts.load(None)
        self.registry = registry
        self.statement_to_ledger = {a.statement_id: int(a.ledger) for a in registry}
        # Pääkäyttötili (oletuksena 1910): saldot ja vastatilisäännöt koskevat sitä.
        main = bank_accounts.primary(registry)
        self.pankkitili = int(main.ledger)
        self.pankkitili_statement = main.statement_id
        self.pankkitilit = bank_accounts.ledger_numbers(registry)
        self.valuuttatilit = bank_accounts.ledger_numbers(registry, "fx")

        self.pankki_paakirja = [e for e in paakirja if e.account_number == self.pankkitili]

        # Ryhmittele pääkirja tilinumeron mukaan
        self.paakirja_by_acc = defaultdict(list)
        for e in paakirja:
            self.paakirja_by_acc[e.account_number].append(e)

        # Optimization: sort ledger entries chronologically per account and cache dates
        # to allow O(log M) binary search window lookups instead of O(M) scans per transaction.
        self.paakirja_dates_by_acc = {}
        for acc_num, entries in self.paakirja_by_acc.items():
            entries.sort(key=lambda x: x.date)
            self.paakirja_dates_by_acc[acc_num] = [x.date for x in entries]

        # Esilaske tosite-kartta vastatilien tarkistusta varten
        self.vouchers = defaultdict(list)
        for e in paakirja:
            self.vouchers[e.voucher_id].append(e)

    def etsi_tasmaamattomat_pankkitapahtumat(self) -> list[tuple[Pankkitapahtuma, str]]:
        """
        Palauttaa listan (pankkitapahtuma, selite).
        Säännöt: Fuzzy date (5 pv), Tolerance (0.05e / 0.1%), Wise cashback/interest.
        """
        tasmaamattomat = []
        TOLERANCE_ABS = Decimal("0.05")
        TOLERANCE_PCT = Decimal("0.001")
        CURRENCY_TOLERANCE = Decimal(
            "5.00"
        )  # Kurssieroille ja kuluille, hieman nostettu

        for pt in self.pankkitapahtumat:
            selite = pt.description.lower()

            # Ohitetaan Wisen sisäiset tilisiirrot (esim. Moved 300 EUR to EUR)
            if selite.startswith("moved ") and (
                "to eur" in selite or "from eur" in selite
            ):
                continue

            # Toistuvien pikkusummien tunnistus (Rule 6)
            if any(x in selite for x in ["cashback", "interest", "hyvitys", "korko"]) and abs(pt.amount) < 5:
                continue

            # Käytä muunnettua EUR-summaa jos se on olemassa
            summa = pt.amount_eur if pt.amount_eur is not None else pt.amount
            abs_summa = abs(summa)
            on_meno = summa < 0

            # Tiliotteen tunnus -> kirjanpitotili (bank_accounts.py)
            acc_num = self.statement_to_ledger.get(pt.account_id, self.pankkitili)

            # 1. Etsi ehdokkaat lähipäiviltä (Optimization: bisect window slicing avoids O(M) scan)
            acc_entries = self.paakirja_by_acc.get(acc_num, [])
            acc_dates = self.paakirja_dates_by_acc.get(acc_num, [])
            if acc_dates:
                left = bisect.bisect_left(acc_dates, pt.date - timedelta(days=7))
                right = bisect.bisect_right(acc_dates, pt.date + timedelta(days=7))
                ehdokkaat = acc_entries[left:right]
            else:
                ehdokkaat = []

            loytyi = False
            syy = ""

            # 1a. Priorisoi suorat osumat suoritus-tositteilla (T, MT)
            for pv in ehdokkaat:
                pv_summa = pv.credit if on_meno else pv.debit
                ero = abs(pv_summa - abs_summa)
                tasmaa_summa = ero <= TOLERANCE_ABS or (
                    abs_summa > 0 and ero / abs_summa <= TOLERANCE_PCT
                )

                if tasmaa_summa:
                    v_type = pv.voucher_id.upper()
                    if any(x in v_type for x in ["T", "MT"]):
                        loytyi = True
                        break

            if loytyi:
                continue

            # 1b. Ryhmäsumma tositteen mukaan (Sanoma-tapaus)
            vouchers_near_date = defaultdict(list)
            for pv in ehdokkaat:
                vouchers_near_date[pv.voucher_id].append(pv)

            for vid, v_pvs in vouchers_near_date.items():
                v_summa = sum((v.credit if on_meno else v.debit) for v in v_pvs)
                if abs(v_summa - abs_summa) <= TOLERANCE_ABS:
                    v_type = vid.upper()
                    if any(x in v_type for x in ["ML", "OL"]):
                        syy = "Löytyi laskuna (ML/OL) suoraan pankkitililtä - SIIRRÄ TILILLE 1701/2871"
                    loytyi = True
                    break

            if loytyi:
                if syy:
                    tasmaamattomat.append((pt, syy))
                continue

            if not loytyi:
                from itertools import combinations

                for n in [2, 3]:
                    if len(ehdokkaat) < n:
                        continue
                    for combo in combinations(ehdokkaat, n):
                        v_summa = sum((v.credit if on_meno else v.debit) for v in combo)
                        if abs(v_summa - abs_summa) <= TOLERANCE_ABS:
                            vids = ", ".join({v.voucher_id for v in combo})
                            v_types = [v.voucher_id.upper() for v in combo]
                            if any(
                                any(x in vt for x in ["ML", "OL"]) for vt in v_types
                            ):
                                syy = f"Paloiteltu osuma ({n} vientiä, {vids}) - osa kirjattu ML/OL"
                            loytyi = True
                            break
                    if loytyi:
                        break

            if loytyi:
                if syy:
                    tasmaamattomat.append((pt, syy))
                continue

            # 1d. "Lähes osuma" valuuttatapahtumille tai kuluille
            # Jos olemme tässä, emme ole löytäneet tarkkaa summaa.
            # Mutta jos tiliotteella on EUR-muunnos, se saattaa heittää hieman pääkirjasta.
            for pv in ehdokkaat:
                pv_summa = pv.credit if on_meno else pv.debit
                ero = abs(pv_summa - abs_summa)
                if ero <= CURRENCY_TOLERANCE:
                    syy = f"Mahdollinen valuutta/kurssiero (ero {ero:.2f}€, {pt.currency})"
                    loytyi = True
                    break

            if loytyi:
                if syy:
                    tasmaamattomat.append((pt, syy))
                continue

            # 1e. Tarkista onko kirjattu "väärällä" tositteella (ML/OL) yksittäisenä
            if not loytyi:
                for pv in ehdokkaat:
                    pv_summa = pv.credit if on_meno else pv.debit
                    if abs(pv_summa - abs_summa) <= TOLERANCE_ABS:
                        v_type = pv.voucher_id.upper()
                        if any(x in v_type for x in ["ML", "OL"]):
                            syy = "Kirjattu laskuna (ML/OL) suoraan pankkitilille - SIIRRÄ TILILLE 1701/2871"
                            loytyi = True
                            break

            if syy:
                tasmaamattomat.append((pt, syy))
            elif not loytyi:
                tasmaamattomat.append((pt, "Ei vastaavuutta (fuzzy date + tolerance)"))

        return tasmaamattomat

    def etsi_potentiaaliset_tuplat(
        self,
    ) -> list[tuple[Paakirjavienti, Paakirjavienti, str]]:
        """
        Etsii tapaukset, joissa sama tapahtuma on kirjattu useasti.
        Nyt tunnistaa Double Entryn: ML/OL ja MT/T samalla summalla pankkitilillä.
        """
        viennit = self.pankki_paakirja

        # Optimization: Group entries by non-zero debit or credit amount to reduce
        # pairwise duplicate search from O(N^2) to O(N + sum(k^2)) where k << N.
        by_amt = defaultdict(list)
        for i, v in enumerate(viennit):
            if v.debit != 0:
                by_amt[(True, v.debit)].append((i, v))
            if v.credit != 0:
                by_amt[(False, v.credit)].append((i, v))

        indexed = []
        for group in by_amt.values():
            if len(group) < 2:
                continue
            n = len(group)
            for idx1 in range(n):
                i, v1 = group[idx1]
                for idx2 in range(idx1 + 1, n):
                    j, v2 = group[idx2]
                    if abs((v1.date - v2.date).days) <= 15:
                        s1 = v1.voucher_id.upper()
                        s2 = v2.voucher_id.upper()

                        on_lasku1 = any(x in s1 for x in ["ML", "OL"])
                        on_suoritus1 = any(x in s1 for x in ["MT", "T"])
                        on_lasku2 = any(x in s2 for x in ["ML", "OL"])
                        on_suoritus2 = any(x in s2 for x in ["MT", "T"])

                        syy = "Potentiaalinen tupla"
                        if (on_lasku1 and on_suoritus2) or (on_lasku2 and on_suoritus1):
                            syy = f"DOUBLE ENTRY: Lasku ja suoritus molemmat pankkitilillä ({self.pankkitili}). Siirrä lasku tilille 1701/2871."
                        elif on_suoritus1 and on_suoritus2:
                            syy = "Tupla-suoritus pankkitilillä"
                        elif on_lasku1 and on_lasku2:
                            syy = "Tupla-lasku pankkitilillä"

                        indexed.append((i, j, v1, v2, syy))

        indexed.sort(key=lambda x: (x[0], x[1]))
        return [(x[2], x[3], x[4]) for x in indexed]

    def etsi_tositenumero_aukot(self) -> list[tuple[str, str, str]]:
        """
        Etsii aukkoja tositenumeroinnissa (Rule 3).
        Palauttaa listan (alku, loppu, tyyppi).
        """
        prefixes = defaultdict(lambda: defaultdict(list))
        for vid in self.vouchers:
            match = re.match(r"^([A-Z]*)([0-9]+)/([0-9]+)$", vid)
            if match:
                pre = match.group(1)
                num = int(match.group(2))
                year = match.group(3)
                prefixes[pre][year].append(num)
            else:
                match_no_yr = re.match(r"^([A-Z]*)([0-9]+)/?$", vid)
                if match_no_yr:
                    pre = match_no_yr.group(1)
                    num = int(match_no_yr.group(2))
                    prefixes[pre]["25"].append(num)

        aukot = []
        for pre, years in prefixes.items():
            for year, nums in years.items():
                nums.sort()
                for i in range(len(nums) - 1):
                    if nums[i + 1] > nums[i] + 1:
                        if pre == "OL":
                            tyyppi = "Ostolasku"
                        elif pre == "ML":
                            tyyppi = "Myyntilasku"
                        elif pre == "T" or pre == "MT":
                            tyyppi = "Pankkitapahtuma"
                        elif pre == "KL":
                            tyyppi = "Kululasku"
                        elif pre == "":
                            tyyppi = "Muistotosite"
                        else:
                            tyyppi = pre

                        suffix = f"/{year}" if year else "/"
                        aukot.append(
                            (
                                f"{pre}{nums[i]}{suffix}",
                                f"{pre}{nums[i + 1]}{suffix}",
                                tyyppi,
                            )
                        )
        return aukot

    def tarkista_vastatilit(self) -> list[tuple[Paakirjavienti, int, str]]:
        """
        Hälyttää jos pääkäyttötilin vastatilinä on suoraan kulu tai tulo (Rule 4).
        Sääntö: VAIN jos tosite on 'MT' tai 'T'.
        Jos vastatili on 1701 (Saamiset) tai 2801 (Velat) -> OK.
        Jos vastatili on 3xxx tai 4xxx-9xxx -> VAROITUS.
        """
        virheet = []
        import json
        import os

        # Omat pankkitilit ovat aina sallittuja vastatilejä (sisäiset siirrot).
        sallitut_vastatilit = {1701, 2801, 1705, 2901, 2939, 1777, 2189}
        from paths import rebuild_config_path

        config_path = rebuild_config_path()
        if os.path.exists(config_path):
            with open(config_path, "r", encoding="utf-8") as f:
                config = json.load(f)
            if not isinstance(config, dict):
                raise TypeError("Vastatiliasetusten pitää olla JSON-objekti.")
            if "sallitut_vastatilit" in config:
                accounts = config["sallitut_vastatilit"]
                if not isinstance(accounts, list) or any(type(account) is not int for account in accounts):
                    raise TypeError("Sallittujen vastatilien pitää olla kokonaislukulista.")
                sallitut_vastatilit = set(accounts)
        sallitut_vastatilit |= self.pankkitilit

        lisatyt = set()

        for pv in self.pankki_paakirja:
            v_type = pv.voucher_id.upper()
            if not (v_type.startswith(("T", "MT"))):
                continue

            voucher_entries = self.vouchers[pv.voucher_id]
            total_entries = len(voucher_entries)

            for ve in voucher_entries:
                if ve.account_number == self.pankkitili:
                    continue

                if ve.date == pv.date:
                    desc_match = False
                    if total_entries <= 3:
                        desc_match = True
                    else:
                        pv_desc = pv.description.strip().lower()
                        ve_desc = ve.description.strip().lower()
                        if pv_desc == ve_desc or (
                            pv_desc
                            and ve_desc
                            and (pv_desc in ve_desc or ve_desc in pv_desc)
                        ) or not pv_desc or not ve_desc:
                            desc_match = True

                    if desc_match:
                        acc = ve.account_number
                        if 3000 <= acc <= 8999 and acc not in sallitut_vastatilit:
                            avain = (pv.date, pv.voucher_id, acc)
                            if avain not in lisatyt:
                                lisatyt.add(avain)
                                virheet.append((pv, acc, ve.account_name))
        return virheet

    def etsi_sisaiset_siirtoerot(self) -> list[tuple[Paakirjavienti, str]]:
        """
        Varmistaa sisäisten siirtojen symmetrian (Rule 5).
        Käyttää sekä tosite-ID:tä että päivämäärää/summaa täsmäytykseen.
        """
        sisaiset_tilit = self.pankkitilit
        siirrot = [pv for pv in self.paakirja if pv.account_number in sisaiset_tilit]

        # Optimization: index internal transfers by date to avoid an O(N^2) linear
        # scan across the entire fiscal year when checking cross-voucher counterparts (~50x speedup).
        siirrot_by_date = defaultdict(list)
        for pv in siirrot:
            siirrot_by_date[pv.date].append(pv)

        tasapainottomat = []
        for s in siirrot:
            summa = s.debit if s.debit != 0 else -s.credit
            loytyi = False

            # 1. Tarkista saman tositteen muut viennit
            muut_v_viennit = self.vouchers[s.voucher_id]
            sisaiset_v_viennit = [
                v
                for v in muut_v_viennit
                if v != s and v.account_number in sisaiset_tilit
            ]
            if sisaiset_v_viennit:
                # Jos tositteella on muita sisäisiä tilejä, tarkista tase
                v_summa = sum((v.debit - v.credit) for v in sisaiset_v_viennit)
                if abs(v_summa + (s.debit - s.credit)) < Decimal("0.01"):
                    loytyi = True

            # 2. Jos ei löytynyt tositteen sisältä, kokeile päivämäärän ja summan perusteella
            # (Joissain tapauksissa Kitsas voi käyttää eri tositteita eri puolille)
            is_transfer_desc = any(
                x in s.description.lower() for x in ["siirto", "jar", "moved"]
            )
            if not loytyi and is_transfer_desc:
                for muu in siirrot_by_date.get(s.date, ()):
                    if muu == s:
                        continue
                    if muu.account_number != s.account_number:
                        muu_summa = muu.debit if muu.debit != 0 else -muu.credit
                        if abs(muu_summa + summa) < Decimal("0.01"):
                            loytyi = True
                            break

            # 3. Jos ei vieläkään löytynyt, mutta kyseessä on selvä siirto
            if not loytyi and is_transfer_desc:
                tasapainottomat.append(
                    (s, "Symmetrinen vastakirjaus puuttuu (tosite tai pvm/summa)")
                )

        return tasapainottomat

    def tarkista_negatiivinen_saldo(self) -> list[tuple[date, Decimal]]:
        """
        Valvoo negatiivista saldoa pääkäyttötilillä (Rule 7).
        """
        sorted_pankki = sorted(
            self.pankki_paakirja, key=lambda x: (x.date, x.voucher_id)
        )
        negatiiviset = []
        for pv in sorted_pankki:
            if pv.balance < 0:
                negatiiviset.append((pv.date, pv.balance))
        return negatiiviset

    def tarkista_paakirja_vs_tase(self) -> list[tuple[int, str, Decimal, Decimal]]:
        """
        Palauttaa listan (tilinumero, tilin_nimi, paakirja_saldo, tase_saldo) eroavuuksista.
        """
        paakirja_saldot = defaultdict(Decimal)
        tilien_nimet = {}
        for pv in self.paakirja:
            paakirja_saldot[pv.account_number] += pv.debit - pv.credit
            tilien_nimet[pv.account_number] = pv.account_name

        erot = []
        for tv in self.tase:
            if tv.account_number is None:
                continue
            p_saldo = paakirja_saldot.get(tv.account_number, Decimal(0))
            if abs(p_saldo - tv.balance) > Decimal("0.01"):
                erot.append((tv.account_number, tv.account_name, p_saldo, tv.balance))
        return erot

    def avaava_saldo(self) -> Decimal:
        """Pääkäyttötilin avaava saldo pääkirjasta (AS-tositteet)."""
        return sum(
            (pv.debit - pv.credit for pv in self.pankki_paakirja if _is_opening_voucher(pv.voucher_id)),
            Decimal(0),
        )

    def _paatilin_tapahtumat(self) -> list[Pankkitapahtuma]:
        """Pääkäyttötilin tiliotteen tapahtumat (tunnukseton = pääkäyttötili)."""
        return [
            pt for pt in self.pankkitapahtumat
            if pt.account_id == self.pankkitili_statement or pt.account_id is None
        ]

    def tarkista_pankin_juokseva_saldo(self) -> tuple[Decimal, Decimal, bool]:
        """
        Vertaa pääkirjan pankkitilin saldoa tiliotteen summaan.
        """
        pankki_txs = self._paatilin_tapahtumat()
        sorted_pankki = sorted(
            pankki_txs, key=lambda x: (x.date, x.id), reverse=True
        )
        if not sorted_pankki:
            return Decimal(0), Decimal(0), True

        sorted_paakirja = sorted(
            self.pankki_paakirja, key=lambda x: (x.date, x.voucher_id), reverse=True
        )
        paakirja_loppusaldo = (
            sorted_paakirja[0].balance if sorted_paakirja else Decimal(0)
        )
        # Tiliote alkaa tilikauden ensimmäisestä tapahtumasta, pääkirja
        # avaavasta saldosta (AS-tosite). Ilman avaavaa saldoa vertailu
        # näytti erotuksena edellisen kauden loppusaldon (2026: 216,78 €).
        pankki_summa = self.avaava_saldo() + sum(
            (pt.amount_eur if pt.amount_eur is not None else pt.amount)
            for pt in pankki_txs
        )

        return (
            paakirja_loppusaldo,
            pankki_summa,
            abs(paakirja_loppusaldo - pankki_summa) < Decimal("0.01"),
        )

    def tarkista_valuuttatilin_aktiivisuus(self) -> str:
        """
        Varoittaa jos tiliotteella on paljon USD-tapahtumia mutta pääkirjassa vähän.
        """
        usd_tapahtumat = [pt for pt in self.pankkitapahtumat if pt.currency == "USD"]
        usd_paakirja = [pv for pv in self.paakirja if pv.account_number in self.valuuttatilit]

        if len(usd_tapahtumat) > 10 and len(usd_paakirja) < 5:
            return (
                f"HUOMIO: USD-tiliotteella {len(usd_tapahtumat)} tapahtumaa, "
                f"mutta pääkirjan valuuttatileillä vain {len(usd_paakirja)} kirjausta."
            )
        return ""

    def tarkista_juoksevan_saldon_jatkuvuus(self) -> list[tuple[date, Decimal]]:
        """
        Tarkistaa onko pääkirjan ja tiliotteen välillä aukkoja (Rule 8).
        Vertailee saldojen muutoksia.
        """
        # Tämä on monimutkaisempi toteuttaa ilman täydellistä 1:1 mäppäystä,
        # mutta voimme antaa varoituksen jos päiväkohtaiset nettomuutokset heittävät.
        pankki_txs = self._paatilin_tapahtumat()
        pankki_muutokset = defaultdict(Decimal)
        for pt in pankki_txs:
            summa = pt.amount_eur if pt.amount_eur is not None else pt.amount
            pankki_muutokset[pt.date] += summa

        paakirja_muutokset = defaultdict(Decimal)
        for pv in self.pankki_paakirja:
            if _is_opening_voucher(pv.voucher_id):
                continue  # Avaava saldo ei ole tiliotteen tapahtuma.
            paakirja_muutokset[pv.date] += pv.debit - pv.credit

        virheet = []
        kaikki_pvm = sorted(
            set(pankki_muutokset.keys()) | set(paakirja_muutokset.keys())
        )

        for d in kaikki_pvm:
            if abs(pankki_muutokset[d] - paakirja_muutokset[d]) > Decimal("0.10"):
                # Tarkistetaan onko lähipäivinä tasaava muutos (float timing)
                # (Yksinkertaistettu versio)
                virheet.append((d, pankki_muutokset[d] - paakirja_muutokset[d]))

        return virheet

    def etsi_puuttuvat_pdf_tositteet(
        self, year_dir: str
    ) -> list[tuple[str, str, str, str]]:
        """
        Etsii tositteet / vientirivit, joille ei löydy vastaavaa PDF/kuittitiedostoa
        tositteet/ tai kuitit/ -hakemistoista.
        Palauttaa listan tuplia: (tosite_id, pvm_str, summa_str, selite).
        """
        import os
        import re

        tositteet_dir = os.path.join(year_dir, "tositteet")
        kuitit_dir = os.path.join(year_dir, "kuitit")
        vendor_keywords = _pdf_vendor_keywords()

        pdf_files = set()
        if os.path.exists(tositteet_dir):
            pdf_files.update(os.listdir(tositteet_dir))
        if os.path.exists(kuitit_dir):
            pdf_files.update(os.listdir(kuitit_dir))

        pdf_files_lower = {f.lower(): f for f in pdf_files if not f.startswith(".")}

        # PDF-teksti levylle jäävään välimuistiin. Tekstin purkaminen
        # maksoi sekunteja joka päivityksellä, vaikka tositteet eivät
        # muutu kirjaamisen jälkeen lainkaan - sama työ toistui joka
        # käynnistyksellä ja joka tilikauden vaihdolla.
        pdf_texts = {}
        cache = pdf_text_cache.load()
        seen = set()
        changed = False
        for d in [tositteet_dir, kuitit_dir]:
            if not os.path.exists(d):
                continue
            for root_path, _, files_in_dir in os.walk(d):
                for f in files_in_dir:
                    if not f.endswith(".pdf") or f.startswith("."):
                        continue
                    fpath = os.path.join(root_path, f)
                    seen.add(fpath)
                    txt, fresh = pdf_text_cache.text_of(fpath, cache)
                    if txt is None:
                        continue
                    changed = changed or fresh
                    pdf_texts[f.lower()] = txt + " " + f.lower()

        for d in [tositteet_dir, kuitit_dir]:
            if os.path.exists(d):
                before = len(cache)
                file_cache.prune(cache, seen, d)
                changed = changed or len(cache) != before
        if changed:
            pdf_text_cache.save(cache)

        missing = []

        for vid, rows in self.vouchers.items():
            first_row = rows[0]
            match = re.match(r"^([A-Z]*)([0-9]+)/([0-9]+)$", vid)
            matched = False
            if match:
                pre, num_str, yr = match.group(1), match.group(2), match.group(3)
                num = int(num_str)
                possible_names = [
                    f"{pre}{num:03d}_{yr}.pdf",
                    f"{pre}{num:02d}_{yr}.pdf",
                    f"{pre}{num}_{yr}.pdf",
                    f"{pre}{num:03d}_{yr}.png",
                    f"{pre}{num:03d}_{yr}.jpg",
                ]
                for pname in possible_names:
                    if pname.lower() in pdf_files_lower:
                        matched = True
                        break

            if not matched:
                desc = first_row.description or ""
                desc_words = [
                    w
                    for w in re.split(r"[^a-zA-Z0-9äöåÄÖÅ]", desc.lower())
                    if len(w) > 3
                    and w
                    not in (
                        "sent",
                        "money",
                        "paid",
                        "bank",
                        "wise",
                        "lasku",
                        "card",
                        "transaction",
                    )
                ]
                for w in desc_words:
                    if any(w in fname for fname in pdf_files_lower):
                        matched = True
                        break

            if not matched and pdf_texts:
                desc_lower = (first_row.description or "").lower()
                deb_sum = sum((r.debit for r in rows if r.debit), Decimal(0))
                amt_str_comma = f"{deb_sum:.2f}".replace(".", ",")
                amt_str_dot = f"{deb_sum:.2f}"

                for fname_l, ptext in pdf_texts.items():
                    if vid.lower().replace("/", "_") in fname_l:
                        matched = True
                        break

                    vendor = next(
                        (v for v in vendor_keywords if v in desc_lower), ""
                    )

                    if (vendor and vendor in ptext) and (deb_sum > 0 and (amt_str_comma in ptext or amt_str_dot in ptext)):
                        matched = True
                        break

            if not matched:
                pvm_str = str(first_row.date)
                deb_sum = sum((r.debit for r in rows if r.debit), Decimal(0))
                kred_sum = sum((r.credit for r in rows if r.credit), Decimal(0))
                summa = deb_sum if deb_sum > 0 else -kred_sum
                summa_str = f"{summa:.2f}"
                missing.append(
                    (vid, pvm_str, summa_str, first_row.description or "")
                )


        def sort_key(item):
            vid = item[0]
            match = re.match(r"^([A-Z]*)([0-9]+)/?([0-9]*)$", vid)
            if match:
                return (match.group(1), int(match.group(2)))
            return (vid, 0)

        missing.sort(key=sort_key)
        return missing

