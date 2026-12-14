"""Keskeneräiset myyntilaskut.

Luonnos ei ole tosite: sillä ei ole laskunumeroa, PDF:ää eikä Finvoicea, ja
sen voi poistaa jäljettömiin. Numero annetaan vasta, kun lasku luodaan, jotta
laskunumerot pysyvät juoksevina (AVL 209 e §) eikä hylätty luonnos jätä
numerosarjaan aukkoa. Siksi luonnokset ovat omassa tiedostossaan eivätkä
tositteet/myyntilaskut-hakemistossa.
"""

import datetime
import json
import os
import uuid

DRAFTS_FILE = "myyntilasku_luonnokset.json"


def drafts_path(root_dir=None):
    if root_dir is None:
        from paths import project_root

        root_dir = project_root()
    return os.path.join(root_dir, DRAFTS_FILE)


def load_drafts(root_dir=None):
    """Luonnokset uusin ensin. Puuttuva tai rikkinäinen tiedosto = ei luonnoksia."""
    try:
        with open(drafts_path(root_dir), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return []
    drafts = data.get("drafts") if isinstance(data, dict) else None
    drafts = [d for d in drafts or [] if isinstance(d, dict) and d.get("id")]
    return sorted(drafts, key=lambda d: str(d.get("saved_at") or ""), reverse=True)


def _write(drafts, root_dir):
    path = drafts_path(root_dir)
    temp_path = path + ".tmp"
    with open(temp_path, "w", encoding="utf-8") as handle:
        json.dump({"drafts": drafts}, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    os.replace(temp_path, path)


def save_draft(data, draft_id=None, root_dir=None, now=None):
    """Tallentaa uuden luonnoksen tai korvaa saman tunnisteen luonnoksen."""
    drafts = [d for d in load_drafts(root_dir) if d["id"] != draft_id]
    draft = {
        **data,
        "id": draft_id or uuid.uuid4().hex,
        "saved_at": (now or datetime.datetime.now()).isoformat(timespec="seconds"),
    }
    drafts.append(draft)
    _write(drafts, root_dir)
    return draft


def delete_draft(draft_id, root_dir=None):
    """Poistaa luonnoksen. Palauttaa True, jos sellainen oli."""
    drafts = load_drafts(root_dir)
    kept = [d for d in drafts if d["id"] != draft_id]
    if len(kept) == len(drafts):
        return False
    _write(kept, root_dir)
    return True
