"""Toimittajakohtaiset säännöt laskujen lukemiseen.

Laskut ovat rakenteeltaan villejä, mutta saman lähettäjän laskut ovat villejä
aina samalla tavalla: ne tulevat samasta laskutusohjelmasta. Yleiset
heuristiikat kannattaa siksi voida ohittaa toimittajakohtaisesti sen sijaan
että niitä viritettäisiin kaikille sopiviksi ja rikottaisiin muut.

Profiili valitaan Y-tunnuksen perusteella, koska se on laskun vakain
merkkijono - yrityksen nimi, logo ja asettelu vaihtuvat, Y-tunnus ei.
Avainsanat ovat varamekanismi silloin kun Y-tunnusta ei ole näkyvissä.

Profiilissa voi olla:

  match.ytunnus    Y-tunnus, jonka esiintyminen sivulla valitsee profiilin
  match.keywords   vaihtoehtoiset tunnistesanat
  set              kentät, jotka tiedetään varmasti (nimi, menotili)
  labels           lisäotsikot kentittäin, yleisten otsikoiden lisäksi
  regex            kentittäinen lauseke, joka luetaan koko tekstistä

Aiemmin nämä olivat kolmena kovakoodattuna if-haarana pdf_parser.py:ssä
(Maventa, Elisa, Hetzner). Ne ovat nyt tässä tiedostona, jotta uuden
toimittajan lisääminen ei vaadi koodimuutosta.
"""

import os
import re

DEFAULT_FILENAME = "invoice_profiles.yaml"

# Kentät, joita profiili saa asettaa tai ohjata.
SETTABLE_FIELDS = (
    "supplier_name",
    "supplier_y_tunnus",
    "suggested_debit_account",
    "invoice_number",
    "reference_number",
    "iban",
    "currency",
)

REGEXABLE_FIELDS = (
    "invoice_number",
    "reference_number",
    "total_amount",
    "iban",
    "supplier_name",
)


def default_path():
    from paths import project_root, template_path

    return template_path(project_root(), DEFAULT_FILENAME)


def load_profiles(path=None):
    """Lukee profiilit. Puuttuva tiedosto ei ole virhe."""
    path = path or default_path()
    if not os.path.exists(path):
        return []

    import yaml

    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}

    profiles = data.get("profiles") or []
    return [p for p in profiles if isinstance(p, dict)]


def _normalise(text):
    return re.sub(r"\s+", "", (text or "")).upper()


def match_profile(profiles, full_text):
    """Ensimmäinen profiili, joka tunnistaa tämän laskun.

    Y-tunnus tarkistetaan välilyönnit poistetusta tekstistä, koska se voi
    olla painettuna eri tavoin jaoteltuna.
    """
    haystack = _normalise(full_text)
    lowered = (full_text or "").lower()

    for profile in profiles:
        match = profile.get("match") or {}

        ytunnus = match.get("ytunnus")
        if ytunnus and _normalise(ytunnus) in haystack:
            return profile

        for keyword in match.get("keywords") or []:
            if keyword and keyword.lower() in lowered:
                return profile
    return None


def labels_for(profile, field, defaults):
    """Profiilin lisäotsikot ensin, sitten yleiset.

    Profiilin otsikot ovat edellä, jotta toimittajakohtainen erikoisuus
    voittaa yleisen osuman.
    """
    if not profile:
        return tuple(defaults)
    extra = (profile.get("labels") or {}).get(field) or []
    return tuple(extra) + tuple(defaults)


def regex_value(profile, field, full_text):
    """Profiilin lauseke koko tekstiin, tai None."""
    if not profile or not full_text:
        return None
    pattern = (profile.get("regex") or {}).get(field)
    if not pattern:
        return None
    match = re.search(pattern, full_text, re.IGNORECASE | re.MULTILINE)
    if not match:
        return None
    return (match.group(1) if match.groups() else match.group(0)).strip()


def collapse_repeated_glyphs(text):
    """Korjaa tekstin, jossa jokainen merkki toistuu N kertaa.

    Osa laskugeneraattoreista kirjoittaa tekstikerrokseen jokaisen merkin
    moneen kertaan: "20.3.2025" on tiedostossa muodossa
    "22220000....3333....2222000022225555". Sivu näyttää oikealta, mutta
    poimittu teksti on käyttökelvotonta.

    Sana korjataan vain jos jokaisen merkkijakson pituus on kerrannainen
    samasta kertoimesta (2-4) ja koko sanan pituus jakautuu sillä.

    Jaksot eivät saa olla yhtä pitkiä, koska alkuperäisessä tekstissä voi olla
    peräkkäisiä samoja merkkejä: "13366" nelinkertaistuu muotoon
    "11113333333366666666", jonka jaksot ovat 4, 8 ja 8 - kaksi kolmosta ja
    kaksi kuutosta sulautuvat pitkiksi jaksoiksi. Yhtäpitkyyttä vaatinut
    ehto hylkäsi juuri ne sanat, joissa oli kaksoiskirjaimia, ja laskun
    numeroksi valikoitui viitteen ensimmäinen ryhmä.

    Tavallinen teksti ei täytä ehtoa: "Vasarakatu" ja "40320" koostuvat yhden
    merkin jaksoista, ja "1000,00" jaksoista 1 ja 3.
    """
    if not text:
        return text

    out = []
    for word in re.split(r"(\s+)", text):
        if len(word) < 8 or word.isspace():
            out.append(word)
            continue

        runs = [len(m.group(0)) for m in re.finditer(r"(.)\1*", word)]
        for factor in (4, 3, 2):
            if len(word) % factor:
                continue
            if all(r % factor == 0 for r in runs):
                out.append(word[::factor])
                break
        else:
            out.append(word)
    return "".join(out)


TEXT_REPAIRS = {"collapse_repeated_glyphs": collapse_repeated_glyphs}


def repair_text(profile, text):
    """Profiilin määrittämä tekstikorjaus, tai teksti sellaisenaan."""
    if not profile:
        return text
    name = profile.get("text_repair")
    repair = TEXT_REPAIRS.get(name)
    return repair(text) if repair else text


def repair_words(profile, words):
    """Sama korjaus sanalaatikoiden teksteihin."""
    if not profile or not profile.get("text_repair"):
        return words
    repair = TEXT_REPAIRS.get(profile["text_repair"])
    if not repair:
        return words
    return [dict(w, text=repair(w["text"])) for w in words]


def apply_settings(invoice, profile):
    """Asettaa profiilissa varmaksi merkityt kentät.

    Nämä ohittavat heuristiikan: jos lasku on tunnistettu Y-tunnuksesta,
    toimittajan nimi tiedetään varmemmin kuin sivulta arvaamalla.
    """
    if not profile:
        return invoice
    for field, value in (profile.get("set") or {}).items():
        if field in SETTABLE_FIELDS and value is not None:
            setattr(invoice, field, value)
    return invoice
