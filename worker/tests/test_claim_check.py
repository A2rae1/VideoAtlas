from videoatlas.claim_check import claim_checks


def test_binary_units_keep_their_meaning():
    checks = claim_checks({'answer': '大小5 MiB[1]。大小5 MB[1]。', 'citations': [{'quote': '5MiB'}]})
    assert [row['missing'] for row in checks] == [[], ['5MB']]


def test_neighbour_cannot_lend_a_number():
    checks = claim_checks({'answer': '锁性能提升十倍[1]。缓存提升十倍。[2]',
                           'citations': [{'quote': '锁性能提升'}, {'quote': '缓存提升十倍'}]})
    assert checks[0]['missing'] == ['十倍']
    assert checks[0]['status'] == 'quantity_gap'
    assert checks[1]['status'] == 'needs_semantic_review'
    assert checks[1]['refs'] == [2]


def test_not_substring_or_code_or_visual_proof():
    checks = claim_checks({'answer': '耗时2秒[1]。`a[1]`没有出处。画面10秒[2]',
                           'citations': [{'quote': '耗时12秒'}, {'source': 'VISUAL'}]})
    assert [c['status'] for c in checks] == ['quantity_gap', 'unbound', 'visual_review']
