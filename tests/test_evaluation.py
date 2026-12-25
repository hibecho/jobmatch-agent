import copy
from pathlib import Path

import pytest

from evaluation.metrics import keyword_coverage, retrieval_metrics, summarize, validate_dataset
from evaluation.run import fixed_settings, parser, read_inputs


def test_metrics_match_manual_calculation():
    corpus = {'a.txt': 'abcdefghij', 'b.txt': 'uvwxyz'}
    evidence = [{'source': 'a.txt', 'snippet': 'cdef'}, {'source': 'b.txt', 'snippet': 'uvwxyz'}]
    docs = [
        {'source': 'a.txt', 'content': 'ij'},
        {'source': 'a.txt', 'content': 'bcde'},
        {'source': 'b.txt', 'content': 'uvwxyz'},
    ]
    result = retrieval_metrics(docs, evidence, corpus)
    assert result['hit_at_k'] == 1
    assert result['mrr'] == 0.5
    assert result['recall_at_k'] == 0.5  # Only b's unit is fully covered.
    assert result['precision_at_k'] == pytest.approx(2 / 3)
    assert result['relevant_ranks'] == [2, 3]


def test_cross_chunk_union_covers_evidence_without_double_counting():
    corpus = {'a.txt': 'abcdefghij'}
    evidence = [{'source': 'a.txt', 'snippet': 'cdef'}]
    docs = [{'source': 'a.txt', 'content': 'bcde'}, {'source': 'a.txt', 'content': 'defg'}]
    assert retrieval_metrics(docs[:1], evidence, corpus)['recall_at_k'] == 0
    assert retrieval_metrics(docs, evidence, corpus)['recall_at_k'] == 1
    assert retrieval_metrics(docs, evidence, corpus)['precision_at_k'] == 1
    assert retrieval_metrics([], evidence, corpus)['hit_at_k'] == 0
    assert retrieval_metrics([], evidence, corpus)['precision_at_k'] == 0
    with pytest.raises(ValueError, match='无答案题'):
        retrieval_metrics(docs, [], corpus)


def test_whitespace_is_ignored_but_ambiguous_positions_abort():
    result = retrieval_metrics([{'source': 'a.txt', 'content': '甲 乙\n丙'}],
                               [{'source': 'a.txt', 'snippet': '乙丙'}], {'a.txt': '甲乙丙丁'})
    assert result['recall_at_k'] == 1
    with pytest.raises(ValueError, match='不唯一'):
        retrieval_metrics([{'source': 'a.txt', 'content': '甲'}],
                          [{'source': 'a.txt', 'snippet': '甲乙'}], {'a.txt': '甲乙甲丙'})


@pytest.mark.parametrize('filename', ['eval_v1.json', 'eval_v2.json'])
def test_frozen_dataset_has_fifteen_verifiable_questions(filename):
    if not (Path(__file__).resolve().parents[1] / 'data' / filename).exists():
        pytest.skip('旧样例评估数据已按用户要求删除')
    root = Path(__file__).resolve().parents[1]
    dataset, _, corpus, provenance = read_inputs(root / 'data' / filename, root / 'data/samples')
    assert len(dataset['questions']) == 15
    assert {row['category'] for row in dataset['questions']} == {'fact', 'multi_hop', 'unanswerable'}
    assert len(provenance['dataset_sha256']) == 64
    broken = copy.deepcopy(dataset)
    del broken['questions'][0]['expected_doc_snippets']
    with pytest.raises(ValueError, match='标注缺失'):
        validate_dataset(broken, corpus)
    broken = copy.deepcopy(dataset)
    broken['questions'][0]['expected_doc_snippets'][0]['snippet'] = '不存在的证据'
    with pytest.raises(ValueError, match='未在原文中找到'):
        validate_dataset(broken, corpus)


def test_no_llm_mode_never_inherits_paid_api_key(monkeypatch):
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'must-not-be-used')
    monkeypatch.setenv('DEEPSEEK_MODEL', 'must-not-be-used')
    options = fixed_settings(parser().parse_args([]))
    assert options['deepseek_api_key'] == ''
    assert options['deepseek_model'] == ''


def test_summary_separates_unanswerable_and_keeps_missing_usage_null():
    metric = {'hit_at_k': 1, 'mrr': 0.5, 'recall_at_k': 0.5, 'precision_at_k': 0.25}
    rows = [
        {'should_refuse': False, 'retrieval': metric, 'answer_keyword_coverage_proxy': 0.5,
         'path': 'fallback', 'latency_ms': 20, 'token_usage': None},
        {'should_refuse': True, 'retrieval': None, 'answer_keyword_coverage_proxy': None,
         'path': 'refusal', 'latency_ms': 10, 'token_usage': None},
        {'should_refuse': True, 'retrieval': None, 'answer_keyword_coverage_proxy': None,
         'path': 'error', 'latency_ms': 30, 'token_usage': None},
    ]
    result = summarize(rows)
    assert result['retrieval'] == metric
    assert result['correct_refusal_rate'] == 0.5
    assert result['false_refusal_rate'] == 0
    assert result['error_rate'] == pytest.approx(1 / 3)
    assert result['token_usage_reported_sum'] == {'prompt': None, 'completion': None, 'total': None}
    assert result['mean_latency_ms'] == 20
    assert keyword_coverage('需要甲 和乙', ['甲', '乙', '丙']) == pytest.approx(2 / 3)
    assert keyword_coverage('拒答', []) is None
