import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


@pytest.fixture
def client(tmp_path):
    settings = Settings(_env_file=None, data_dir=tmp_path, deepseek_api_key='')
    with TestClient(create_app(settings)) as connection:
        yield connection


def populate(client):
    knowledge = client.app.state.knowledge
    source = knowledge.root / '.test_sources' / 'handbook.txt'
    source.parent.mkdir(exist_ok=True)
    source.write_text('年假申请必须提前三天提交审批。报销必须提交发票及审批单。', encoding='utf-8')
    knowledge.import_file(source)
    assert client.post('/index', json={'mode': 'build'}).status_code == 200


def test_api_offline_import_index_answer_and_log(client):
    assert client.get('/health').json()['index_ready'] is False
    populate(client)
    response = client.post('/ask', json={'question': '年假申请需要提前几天？'})
    assert response.status_code == 200
    body = response.json()
    assert body['path'] == 'fallback'
    assert '提前三天' in body['answer']
    assert body['sources'][0]['source'] == 'handbook.txt'
    assert isinstance(body['sources'][0]['distance'], float)
    assert body['token_usage'] is None
    assert body['request_id'] == response.headers['X-Request-ID']
    path = client.app.state.rag.settings.data_dir / 'logs' / 'requests.jsonl'
    record = json.loads(path.read_text(encoding='utf-8').splitlines()[-1])
    assert record['docs'] and record['contexts']
    assert body['docs'] == record['docs']
    assert body['contexts'] == body['sources'] == record['contexts']
    assert body['generation_used'] is False
    assert record['token_usage_unavailable_reason']


def test_validation_and_refusal(client):
    assert client.post('/ask', json={'question': '   '}).status_code == 422
    assert client.post('/ask', json={'question': '年假', 'top_k': 21}).status_code == 422
    assert client.post('/index', json={'mode': 'destroy'}).status_code == 422
    populate(client)
    response = client.post('/ask', json={'question': '火星轨道卫星寿命'})
    assert response.status_code == 200
    assert response.json()['path'] == 'refusal'
    assert response.json()['sources'] == []
    assert response.json()['docs']
    assert response.json()['contexts'] == []
    assert response.json()['generation_used'] is False


def test_file_receiving_endpoint_is_removed(client):
    schema = client.get('/openapi.json').json()
    assert '/documents/upload' not in schema['paths']
    assert 'multipart/form-data' not in json.dumps(schema)
    assert 'upload_limit_mb' not in client.get('/health').json()
    assert client.post('/documents/upload', content=b'not accepted').status_code == 404


def test_no_index_error(client):
    response = client.post('/ask', json={'question': '年假'})
    assert response.status_code in (400, 409)
    assert response.json()['path'] == 'error'
    assert response.json()['request_id']


def test_model_not_configured(client):
    populate(client)
    client.app.state.rag.settings.deepseek_api_key = 'test-only-secret'
    client.app.state.rag.settings.deepseek_model = ''
    response = client.post('/ask', json={'question': '年假申请'})
    assert response.status_code == 503
    assert response.json()['code'] == 'MODEL_NOT_CONFIGURED'


@pytest.mark.parametrize('mode,status,code', [('unavailable', 503, 'MODEL_UNAVAILABLE'), ('timeout', 504, 'llm_timeout')])
def test_deepseek_failure(client, monkeypatch, mode, status, code):
    populate(client)
    settings = client.app.state.rag.settings
    settings.deepseek_api_key = 'test-only-secret'
    settings.deepseek_model = 'configured-model'

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, url, **kwargs):
            if mode == 'timeout':
                raise httpx.ReadTimeout('timeout')
            return httpx.Response(200, json={'data': [{'id': 'another-model'}]}, request=httpx.Request('GET', url))

    monkeypatch.setattr('app.rag.httpx.Client', FakeClient)
    response = client.post('/ask', json={'question': '年假申请'})
    assert response.status_code == status
    assert response.json()['path'] == 'error'
    assert response.json()['code'] == code
    assert 'test-only-secret' not in response.text


@pytest.mark.parametrize('upstream,code', [(429, 'llm_busy'), (401, 'llm_auth'),
                                          (402, 'llm_balance'), (503, 'llm_error')])
@pytest.mark.parametrize('stage', ['models', 'completion'])
def test_upstream_failure_has_safe_diagnostics(client, monkeypatch, upstream, code, stage):
    import json
    populate(client)
    settings = client.app.state.rag.settings
    settings.deepseek_api_key = 'test-only-secret'
    settings.deepseek_model = 'configured-model'

    class FakeClient:
        def __init__(self, **kwargs):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def get(self, url, **kwargs):
            if stage == 'models':
                return httpx.Response(upstream, text='private-upstream-body', request=httpx.Request('GET', url))
            return httpx.Response(200, json={'data': [{'id': 'configured-model'}]}, request=httpx.Request('GET', url))
        def post(self, url, **kwargs):
            return httpx.Response(upstream, text='private-upstream-body', request=httpx.Request('POST', url))

    monkeypatch.setattr('app.rag.httpx.Client', FakeClient)
    result = client.post('/ask', json={'question': '年假申请'})
    assert result.json()['code'] == code
    log = (settings.data_dir / 'logs/requests.jsonl').read_text(encoding='utf-8')
    record = json.loads(log.splitlines()[-1])
    assert record['upstream_status'] == upstream
    assert record['upstream_stage'] == stage
    assert record['failure_type'] == 'HTTPStatusError'
    assert 'private-upstream-body' not in log + result.text
    assert 'test-only-secret' not in log + result.text


def test_deepseek_response_and_actual_context_budget(client, monkeypatch):
    populate(client)
    settings = client.app.state.rag.settings
    settings.deepseek_api_key = 'test-only-secret'
    settings.deepseek_model = 'configured-model'
    settings.context_budget = 12
    sent = {}

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, url, **kwargs):
            return httpx.Response(200, json={'data': [{'id': 'configured-model'}]}, request=httpx.Request('GET', url))

        def post(self, url, **kwargs):
            sent.update(kwargs['json'])
            return httpx.Response(200, json={
                'choices': [{'message': {'content': '年假申请必须提前三天提交 [1]。'}}],
                'usage': {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120},
            }, request=httpx.Request('POST', url))

    monkeypatch.setattr('app.rag.httpx.Client', FakeClient)
    response = client.post('/ask', json={'question': '年假申请'})
    assert response.status_code == 200
    assert response.json()['path'] == 'normal'
    assert response.json()['token_usage']['total'] == 120
    assert sent['model'] == 'configured-model'
    assert sum(len(doc['content']) for doc in response.json()['sources']) == 12
    log = settings.data_dir / 'logs' / 'requests.jsonl'
    record = json.loads(log.read_text(encoding='utf-8').splitlines()[-1])
    assert len(record['docs'][0]['content']) > len(record['contexts'][0]['content'])
    body = response.json()
    assert body['generation_used'] is True
    assert body['docs'] == record['docs']
    assert body['contexts'] == body['sources'] == record['contexts']
    assert body['contexts'][0]['content'] in sent['messages'][1]['content']
