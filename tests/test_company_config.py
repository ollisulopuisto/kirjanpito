"""Yhtiökohtaiset tiedot tulevat konfiguraatiosta, eivät koodista."""

import json

import holvi_transfer as ht
from rebuild_accounting import company_address


def test_address_is_built_from_the_seller_details():
    config = {"laskuttaja": {"katuosoite": "c/o Firma\nKatu 1", "postinumero": "00100",
                             "postitoimipaikka": "Helsinki"}}
    assert company_address(config) == "c/o Firma, Katu 1, 00100 Helsinki"
    assert company_address({}) == ""


def test_holvi_recipient_is_the_company_in_the_configuration(tmp_path):
    path = tmp_path / "rebuild_config.json"
    path.write_text(json.dumps({"company_name": "Testi Oy"}), encoding="utf-8")
    assert ht.recipient_name(str(path)) == "Testi Oy"
    assert ht.recipient_name(str(tmp_path / "puuttuu.json")) == ""
    dest = ht.wise_destination(None, iban="BE79905000012333", name="Testi Oy")
    assert dest == {"name": "Testi Oy", "iban": "BE79905000012333"}
