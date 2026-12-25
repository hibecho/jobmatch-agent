import json

import pytest

from app.core.config import Settings
from app.core.errors import AppError
from app.evidence import select_contexts
from app.rag import RAGService
from app.schemas import AskRequest, IndexStatus, RetrievedChunk


QUESTION = '星桥服务部署端口是什么？'
BODY = '星桥服务部署端口为 8080。'


def doc(content=BODY, similarity=0.45, source='deployment.txt', chunk_id='chunk-1'):
    return RetrievedChunk(chunk_id=chunk_id, document_id='document-1', source=source,
                          content=content, chunk_index=0, page=None, distance=1 - similarity)


def select(docs, question=QUESTION, budget=6000, max_sources=3, **kwargs):
    options = {'strong_min_similarity': 0.5, 'rescue_enabled': True,
               'rescue_min_similarity': 0.4, 'rescue_min_lexical_coverage': 0.75}
    options.update(kwargs)
    return select_contexts(docs, question, budget, max_sources, **options)


def test_medium_semantic_score_with_body_anchors_is_rescued():
    item = doc()
    original = item.model_dump()
    result = select([item])
    assert result.contexts == [item]
    assert result.summary['route'] == 'lexical_rescue'
    assert result.diagnostics[0]['lexical_coverage'] == 1
    assert result.diagnostics[0]['reason'] == 'semantic_and_body_lexical_rescue'
    assert item.model_dump() == original


def test_requested_property_cannot_be_hidden_by_long_matching_object_name():
    question = '星桥企业知识库问答系统的VPN地址是什么？'
    result = select([doc('星桥企业知识库问答系统须使用 VPN。')], question)
    assert result.diagnostics[0]['lexical_coverage'] >= 0.75
    assert result.diagnostics[0]['missing_properties'] == ['地址']
    assert not result.contexts
    assert result.diagnostics[0]['reason'] == 'requested_property_missing'


def test_vpn_presence_is_insufficient_for_address_and_password():
    result = select([doc('公司远程办公须使用 VPN。')], 'VPN服务器地址和初始密码是什么？')
    assert not result.contexts
    assert {'服务器', '地址', '密码'} <= set(result.diagnostics[0]['missing_properties'])


def test_filename_is_never_used_as_body_evidence():
    result = select([doc('员工年假为十天。', source=BODY + '.md')])
    assert not result.contexts
    assert result.diagnostics[0]['lexical_coverage'] == 0


@pytest.mark.parametrize('question', ['你好', '请问这个是什么？', '帮我总结这份文档', '什么是系统？'])
def test_generic_question_does_not_trigger_rescue(question):
    result = select([doc('你好，这个系统的文档介绍了相关功能。')], question)
    assert not result.contexts
    assert result.diagnostics[0]['reason'] == 'query_has_insufficient_content_anchors'


def test_short_but_specific_question_can_be_rescued():
    result = select([doc('VPN 端口为 443。')], 'VPN端口？')
    assert len(result.contexts) == 1
    assert result.diagnostics[0]['lexical_coverage'] == 1


def test_single_specific_english_identifier_can_be_rescued():
    result = select([doc('RAG. 结合文档检索与语言生成。')], '什么是RAG？')
    assert len(result.contexts) == 1
    assert result.summary['query_anchors'] == ['rag']
    assert result.summary['route'] == 'lexical_rescue'
    assert result.diagnostics[0]['lexical_coverage'] == 1


def test_single_identifier_in_filename_or_inside_another_word_is_not_evidence():
    for item in [doc('检索与语言生成。', source='RAG.md'), doc('GraphRAG 是另一种实现。')]:
        result = select([item], '什么是RAG？')
        assert not result.contexts
        assert result.diagnostics[0]['lexical_coverage'] == 0


def test_polite_prefix_does_not_destroy_application_action_word():
    result = select([doc('申请年假应至少提前三个工作日。')], '请问如何申请年假？')
    assert len(result.contexts) == 1


def test_english_words_require_boundaries():
    result = select([doc('myvpn 端口为443。')], 'VPN端口？')
    assert not result.contexts
    assert 'vpn' in result.diagnostics[0]['missing_tokens']


def test_entirely_missing_second_object_cannot_be_compensated():
    result = select([doc('星桥企业知识库问答系统现已部署。')], '星桥企业知识库问答系统的检索？')
    assert result.diagnostics[0]['lexical_coverage'] >= 0.75
    assert not result.contexts
    assert result.diagnostics[0]['reason'] == 'query_object_missing'


def test_strong_synonym_evidence_preserves_existing_path_and_blocks_rescue():
    strong = doc('休假结束后应提供医院出具的凭证。', similarity=0.6)
    medium = doc(chunk_id='chunk-2')
    result = select([strong, medium], '病假医疗证明何时补交？')
    assert result.contexts == [strong]
    assert result.summary['route'] == 'strong'
    assert result.diagnostics[1]['reason'] == 'below_strong_threshold'


def test_low_semantic_match_and_disabled_rescue_still_refuse():
    result = select([doc(similarity=0.3)])
    assert not result.contexts
    assert result.diagnostics[0]['reason'] == 'below_rescue_similarity'
    result = select([doc()], rescue_enabled=False)
    assert not result.contexts
    assert result.diagnostics[0]['reason'] == 'rescue_disabled'


def test_strong_budget_and_source_limit_preserve_mapping():
    first = doc('abcdefghij', similarity=0.7)
    second = doc('klmnopqrst', similarity=0.6, chunk_id='chunk-2')
    limited = select([first, second], budget=15, max_sources=1)
    assert limited.contexts == [first]
    assert limited.diagnostics[1]['reason'] == 'source_limit'
    bounded = select([first, second], budget=15, max_sources=2)
    assert [item.content for item in bounded.contexts] == ['abcdefghij', 'klmno']
    assert bounded.contexts[1].chunk_id == second.chunk_id
    assert bounded.summary['selected_chars'] == 15
    assert second.content == 'klmnopqrst'


def test_truncation_must_not_remove_rescue_anchors():
    result = select([doc('背景说明。' * 20 + BODY)], budget=20)
    assert not result.contexts
    assert result.diagnostics[0]['reason'] == 'rescue_evidence_lost_to_budget'
    # A rejected truncation does not consume the budget of a later complete chunk.
    result = select([doc('背景说明。' * 20 + BODY), doc(chunk_id='chunk-2')], budget=20)
    assert [item.chunk_id for item in result.contexts] == ['chunk-2']
    assert result.summary['selected_chars'] == len(BODY)


class FakeKnowledge:
    def __init__(self, docs):
        self.docs = docs
        self.calls = []

    def retrieve(self, question, top_k):
        self.calls.append((question, top_k))
        return self.docs[:top_k]

    def status(self):
        return IndexStatus(index_id='synthetic-index', document_count=1, chunk_count=len(self.docs),
                           embedding_model='synthetic-only', chunk_size=500, overlap=50)


def make_service(tmp_path, key='mock-only-secret'):
    settings = Settings(_env_file=None, data_dir=tmp_path,                         deepseek_api_key=key, deepseek_model='mock-model',
                        semantic_min_similarity=0.5,
                        semantic_rescue_min_similarity=0.4,
                        semantic_rescue_min_lexical_coverage=0.75)
    knowledge = FakeKnowledge([doc(), doc(chunk_id='chunk-2')])
    return RAGService(settings, knowledge), knowledge


def test_rag_records_selection_and_preserves_top_k_and_actual_contexts(tmp_path, monkeypatch):
    service, knowledge = make_service(tmp_path)
    sent = []

    def generate(question, contexts):
        sent.extend(contexts)
        return '星桥服务部署端口为8080 [1]。', None

    monkeypatch.setattr(service, '_generate', generate)
    result = service.answer(AskRequest(question=QUESTION, top_k=1), 'synthetic-request')
    assert result.path == 'normal'
    assert knowledge.calls == [(QUESTION, 1)]
    assert result.sources == sent
    log_text = (tmp_path / 'logs/requests.jsonl').read_text(encoding='utf-8')
    record = json.loads(log_text.splitlines()[-1])
    assert record['selection_summary']['route'] == 'lexical_rescue'
    assert record['selection'][0]['selected']
    assert record['contexts'] == [item.model_dump() for item in sent]
    assert record['docs'][0]['chunk_id'] == sent[0].chunk_id
    assert 'mock-only-secret' not in log_text


@pytest.mark.parametrize('key', [''])
def test_rag_rescue_requires_model_key(tmp_path, monkeypatch, key):
    service, _ = make_service(tmp_path, key=key)

    def forbidden_generate(*args):
        pytest.fail('Rescue-disabled path must not call the model')

    monkeypatch.setattr(service, '_generate', forbidden_generate)
    response = service.answer(AskRequest(question=QUESTION), 'disabled-rescue')
    assert response.path == 'refusal'
    assert response.sources == []
    assert '已检索本地知识库' in response.answer
    assert '证据筛选' not in response.answer


def test_model_error_after_rescue_remains_an_error(tmp_path, monkeypatch):
    service, _ = make_service(tmp_path)

    def fail_generate(*args):
        raise AppError(502, 'llm_error', '模拟模型错误')

    monkeypatch.setattr(service, '_generate', fail_generate)
    with pytest.raises(AppError) as error:
        service.answer(AskRequest(question=QUESTION), 'model-error')
    assert error.value.code == 'llm_error'
    record = json.loads((tmp_path / 'logs/requests.jsonl').read_text(encoding='utf-8').splitlines()[-1])
    assert record['path'] == 'error'
    assert record['selection_summary']['route'] == 'lexical_rescue'
