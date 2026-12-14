"""An archive must not silently acquire a fictional owner after config failure."""
import pytest

import archive


@pytest.mark.parametrize('content', ['{broken', 'null', '[]'])
def test_invalid_archive_config_does_not_create_package(tmp_path, content):
    path = tmp_path / 'rebuild_config.json'
    path.write_text(content)
    year = tmp_path / '2025'
    year.mkdir()
    with pytest.raises((ValueError, TypeError)):
        archive.create_compliance_archive(str(year), '2025', str(tmp_path))
    assert list(year.iterdir()) == []
    assert path.read_text() == content


def test_internal_archive_reader_error_is_not_owner_mismatch(monkeypatch):
    def broken(*args):
        raise RuntimeError('internal reader bug')
    monkeypatch.setattr(archive.zipfile, 'ZipFile', broken)
    with pytest.raises(RuntimeError, match='internal reader bug'):
        archive._archive_owner_matches('synthetic.zip', 'Synthetic company')


def test_corrupt_archive_is_not_owned(tmp_path):
    path = tmp_path / 'broken.zip'
    path.write_bytes(b'not zip')
    assert not archive._archive_owner_matches(str(path), 'Synthetic company')
