"""Bank lookup may reject an identifier, not hide a broken implementation."""
import pytest
import schwifty
from schwifty.exceptions import InvalidBankCode

import fi_validate


@pytest.mark.parametrize('error', [RuntimeError('synthetic registry bug'), ValueError('synthetic logic bug')])
def test_internal_bank_lookup_error_propagates(monkeypatch, error):
    monkeypatch.setattr(fi_validate, 'is_valid_iban', lambda value: True)

    def broken(value):
        raise error

    monkeypatch.setattr(schwifty, 'IBAN', broken)
    with pytest.raises(type(error), match='synthetic'):
        fi_validate.iban_bank('SYNTHETIC')


def test_known_iban_validation_failure_retains_unknown_bank(monkeypatch):
    monkeypatch.setattr(fi_validate, 'is_valid_iban', lambda value: True)

    def invalid(value):
        raise InvalidBankCode('synthetic unsupported bank')

    monkeypatch.setattr(schwifty, 'IBAN', invalid)
    assert fi_validate.iban_bank('SYNTHETIC') == (None, None)
