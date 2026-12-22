from decimal import Decimal

from vat_rate_review import generate_vat_review_csv, load_verified_vat_splits
from vat_report import calculate_vat


def sale(net, tax, voucher='ML1/26'):
    return [
        {'Pvm': '01.02.2026', 'Tosite': voucher, 'Tili': '3000 Myynti', 'Kredit': Decimal(net)},
        {'Pvm': '01.02.2026', 'Tosite': voucher, 'Tili': '2939 ALV', 'Kredit': Decimal(tax)},
    ]


def evidence(net, parts, *, date='01.02.2026'):
    return {'date': date, 'net': net, 'source': 'invoice 1001', 'vat_by_rate': parts}


def test_review_keeps_ambiguous_and_unmatched_amounts(tmp_path):
    rows = sale('0.16', '0.02') + sale('0.25', '0.03', 'ML2/26') + sale('1.00', '0.19', '=voucher')
    review = []
    report = calculate_vat(rows, {}, review=review)
    assert report == calculate_vat(rows, {})
    assert report['301_14'] == Decimal('0.05')
    assert report['301_standard'] == Decimal('0.19')
    assert len(review) == 3
    path = tmp_path / 'review.csv'
    generate_vat_review_csv(review, path)
    body = path.read_text()
    assert 'ML1/26' in body and 'ML2/26' in body and "'=voucher" in body
    assert '10' in body and '13.5' in body


def test_explicit_invoice_split_only_moves_buckets():
    rows = sale('0.25', '0.03') + sale('-0.25', '-0.03', 'ML2/26')
    review = []
    report = calculate_vat(rows, {}, review=review, verified_splits={
        'ML1/26': evidence('0.25', {'13.5': '0.03'}),
        'ML2/26': evidence('-0.25', {'24': '-0.01', '10': '-0.02'}),
    })
    assert report['301_14'] == Decimal('0.03')
    assert report['301_10'] == Decimal('-0.02')
    assert report['301_standard'] == Decimal('-0.01')
    assert report['301'] == report['308'] == 0
    assert not review


def test_stale_or_invalid_evidence_does_not_reclassify():
    rows = sale('0.25', '0.03')
    for bad in [evidence('0.24', {'13.5': '0.03'}), evidence('0.25', {'13.5': '0.02'}),
                evidence('0.25', {'13.5': '0.03'}, date='02.02.2026'),
                evidence('0.25', {'13.5': 'NaN'}), evidence('0.25', {'13.5': '0.04', '10': '-0.01'}),
                {**evidence('0.25', {'13.5': '0.03'}), 'source': ''}]:
        review = []
        report = calculate_vat(rows, {}, review=review, verified_splits={'ML1/26': bad})
        assert report == calculate_vat(rows, {})
        assert len(review) == 1


def test_missing_evidence_file_is_optional_but_duplicate_keys_are_rejected(tmp_path):
    import pytest

    path = tmp_path / 'alv_vahvistetut_kannat.json'
    assert not load_verified_vat_splits(path)
    path.write_text('{"ML1/26": {}, "ML1/26": {}}')
    with pytest.raises(ValueError, match='ML1/26'):
        load_verified_vat_splits(path)


def test_stale_or_ineligible_voucher_ids_are_visible():
    rows = sale('0.25', '0.00')
    review = []
    report = calculate_vat(rows, {}, review=review, verified_splits={
        'ML1/26': evidence('0.25', {'13.5': '0.03'}),
        'ML2/26': evidence('1.00', {'13.5': '0.14'}),
    })
    assert report == calculate_vat(rows, {})
    assert [row[0] for row in review] == ['ML1/26', 'ML2/26']


def test_review_includes_vat_only_correction_with_no_sales_row():
    rows = [
        {'Pvm': '01.02.2026', 'Tosite': 'T9/26', 'Tili': '2939 ALV', 'Debet': Decimal('0.05')},
        {'Pvm': '01.02.2026', 'Tosite': 'T9/26', 'Tili': '1701 Saamiset', 'Kredit': Decimal('0.05')},
    ]
    review = []
    report = calculate_vat(rows, {}, review=review)
    assert report == calculate_vat(rows, {})
    assert report['301_standard'] == report['301'] == report['308'] == Decimal('-0.05')
    assert review == [('T9/26', '01.02.2026', '0', '-0.05', '301_standard', '', 'Ei myyntirivejä')]
