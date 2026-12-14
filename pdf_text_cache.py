"""Tositteiden ja kuittien PDF-teksti, purettuna kerran.

Kaksi paikkaa purki samojen kansioiden (kuitit/, tositteet/) PDF:t
alusta joka kerta: puuttuvien tositteiden tarkistus joka päivityksellä,
ja jälleenrakennuksen eläkemaksujen luokittelu joka kutsulla. Jälkimmäinen
oli kolme neljäsosaa koko rakennuksen ajasta, vaikka kutsuja oli vain
kuusi - jokainen kutsu purki jokaisen PDF:n.

Molemmat käyttävät nyt tätä, joten teksti puretaan samalla tavalla ja
välimuisti on yhteinen: kumman tahansa purkama teksti kelpaa toiselle.

Teksti talletetaan pienillä kirjaimilla. Kumpikin käyttäjä hakee siitä
pelkkiä avainsanoja ja summia, joihin kirjainkoolla ei ole merkitystä.
"""

from pypdf.errors import PyPdfError

import file_cache

CACHE_FILE = "tositteet_teksti_valimuisti.json"


def cache_path():
    return file_cache.store_path(CACHE_FILE)


def load():
    return file_cache.load(cache_path())


def save(cache):
    file_cache.save(cache, cache_path())


def text_of(path, cache):
    """PDF:n teksti pienillä kirjaimilla, tai None jos sitä ei saa luettua.

    Palauttaa (teksti, muuttuiko välimuisti). Lukukelvotonta ei talleteta:
    vika voi olla ohimenevä, eikä tyhjä teksti saa jäädä voimaan tiedoston
    korjaamisen jälkeenkin.
    """
    cached = file_cache.get(cache, path)
    if cached is not None:
        return cached, False
    try:
        import pypdf

        reader = pypdf.PdfReader(path)
        text = "".join(page.extract_text() or "" for page in reader.pages)
    except (OSError, ValueError, PyPdfError):
        return None, False
    text = text.lower()
    file_cache.put(cache, path, text)
    return text, True
