import json

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from app.rag import is_document_overview, policy_overview_topic


def import_test_document(app, name, content):
    source = app.state.knowledge.root / '.test_sources' / name
    source.parent.mkdir(exist_ok=True)
    source.write_bytes(content.encode())
    return app.state.knowledge.import_file(source)['document_id']


@pytest.mark.parametrize('question', ['这是什么文件', '这份文件', '如何理解这里的文字', '请分析一下当前文档', '这个资料是讲什么的', '这个项目主要是干什么的？', '这个项目的主要用途'])
def test_overview_intent_matches_reported_questions(question):
    assert is_document_overview(question)


@pytest.mark.parametrize('question', ['这个项目的初始密码是什么', '服务器端口是多少', '报销需要哪些材料', '年假申请提前多久'])
def test_factual_questions_keep_evidence_filter(question):
    assert not is_document_overview(question)


def test_scoped_overview_and_clarification_end_to_end(tmp_path, monkeypatch):
    app = create_app(Settings(_env_file=None, data_dir=tmp_path, deepseek_api_key='mock-key'))
    calls = []
    def generate(question, contexts):
        calls.append((question, contexts))
        return '该项目用于知识库检索和来源核验。[1]', {'prompt': 20, 'completion': 10, 'total': 30}
    monkeypatch.setattr(app.state.rag, '_generate', generate)
    with TestClient(app) as client:
        ids = []
        for name, content in [('项目.md', '本项目用于知识库检索和来源核验。' * 20), ('其他.txt', '这份资料说明休假审批。')]:
            ids.append(import_test_document(app, name, content))
        client.post('/index', json={'mode': 'build'}).raise_for_status()
        ambiguous = client.post('/ask', json={'question': '这是什么文件'}).json()
        assert ambiguous['path'] == 'refusal' and '选择' in ambiguous['answer'] and not calls
        result = client.post('/ask', json={'question': '这个项目的主要用途', 'document_ids': [ids[0]]})
        result.raise_for_status()
        body = result.json()
        assert body['path'] == 'normal' and '所选资料片段' in body['answer']
        assert {s['document_id'] for s in body['sources']} == {ids[0]}
        assert len(body['sources']) <= app.state.rag.settings.top_k
        assert '不能声称已读完整文档' in calls[0][0]
        record = json.loads((tmp_path / 'logs/requests.jsonl').read_text(encoding='utf-8').splitlines()[-1])
        assert record['selection_summary']['route'] == 'document_overview'
        assert record['selection_summary']['partial'] is True
        assert client.post('/ask', json={'question': '这是什么文件', 'document_ids': ['unknown']}).status_code == 404
        assert client.post('/ask', json={'question': '问题', 'document_ids': []}).status_code == 422


def test_single_document_overview_without_key_is_explicit_excerpt(tmp_path):
    app = create_app(Settings(_env_file=None, data_dir=tmp_path, deepseek_api_key=''))
    with TestClient(app) as client:
        import_test_document(app, '项目.txt', '这个项目用于文档检索。')
        client.post('/index', json={'mode': 'build'}).raise_for_status()
        response = client.post('/ask', json={'question': '这是什么文件'})
        response.raise_for_status()
        assert response.json()['path'] == 'fallback'
        assert response.json()['sources'][0]['source'] == '项目.txt'


def test_external_link_is_not_falsely_claimed_as_read(tmp_path, monkeypatch):
    app = create_app(Settings(_env_file=None, data_dir=tmp_path, deepseek_api_key='mock-key'))
    def forbidden(*args):
        pytest.fail('不得调用生成模型或访问外部链接')
    monkeypatch.setattr(app.state.rag, '_generate', forbidden)
    with TestClient(app) as client:
        result = client.post('/ask', json={'question': '请阅读并总结 https://example.test/private'})
        assert result.status_code == 200
        assert result.json()['path'] == 'refusal'
        assert '不能直接打开外部链接' in result.json()['answer']


@pytest.mark.parametrize('question', ['帮我查询一下关于休假规定', '请介绍一下休假规定', '查询休假规定的内容'])
def test_policy_topic_extraction(question):
    assert policy_overview_topic(question) == '休假规定'


@pytest.mark.parametrize('question', ['查询休假规定中的奖金是多少', '查询休假规定病假需要几天', '休假规定审批人是谁', '查询奖金规定', '你好'])
def test_factual_question_not_policy_overview(question):
    assert policy_overview_topic(question) is None


def test_policy_overview_low_similarity_scope_and_body_guard(tmp_path, monkeypatch):
    app = create_app(Settings(_env_file=None, data_dir=tmp_path,
                              deepseek_api_key='mock-key', semantic_min_similarity=0.99))
    calls = []
    def generate(question, contexts):
        calls.append(contexts)
        return '正式员工每年十天带薪年假。[1]', None
    monkeypatch.setattr(app.state.rag, '_generate', generate)
    with TestClient(app) as client:
        ids = []
        for name, body in [('休假规定.txt', '星桥科技休假规定。正式员工每年十天带薪年假。'),
                           ('休假规定.pdf.md', '文档只讨论网络安全，不含任何请假政策。')]:
            ids.append(import_test_document(app, name, body))
        client.post('/index', json={'mode': 'build'}).raise_for_status()
        result = client.post('/ask', json={'question': '帮我查询一下关于休假规定', 'document_ids': [ids[0]]}).json()
        assert result['path'] == 'normal' and result['generation_used']
        assert result['docs'] and result['contexts'] == result['sources']
        assert {c['document_id'] for c in result['contexts']} == {ids[0]}
        assert len(calls) == 1
        result = client.post('/ask', json={'question': '帮我查询一下关于休假规定', 'document_ids': [ids[1]]}).json()
        assert result['path'] == 'refusal' and not result['contexts'] and len(calls) == 1
        result = client.post('/ask', json={'question': '休假规定中的奖金是多少', 'document_ids': [ids[0]]}).json()
        assert result['path'] == 'refusal' and not result['contexts'] and len(calls) == 1
