from fastapi.testclient import TestClient
from io import BytesIO
import pytest

from app.core.config import Settings
from app.main import create_app


@pytest.mark.parametrize('suffix', ['md', 'docx'])
def test_new_formats_through_offline_import_index_and_ask(tmp_path, suffix):
    text = '报销必须提交发票与审批单。'
    content = text.encode('utf-8')
    if suffix == 'docx':
        from docx import Document
        document = Document()
        document.add_paragraph(text)
        stream = BytesIO()
        document.save(stream)
        content = stream.getvalue()
    settings = Settings(_env_file=None, data_dir=tmp_path, deepseek_api_key='')
    with TestClient(create_app(settings)) as client:
        source = tmp_path / f'报销资料.{suffix}'
        source.write_bytes(content)
        client.app.state.knowledge.import_file(source)
        client.post('/index', json={'mode': 'build'}).raise_for_status()
        response = client.post('/ask', json={'question': '报销材料'})
        response.raise_for_status()
        result = response.json()
        assert result['path'] == 'fallback'
        assert result['sources'][0]['source'] == f'报销资料.{suffix}'
        assert result['sources'][0]['page'] is None
        assert '发票' in result['answer']


def test_document_lifecycle_and_pending_state(tmp_path):
    settings = Settings(_env_file=None, data_dir=tmp_path, deepseek_api_key='')
    with TestClient(create_app(settings)) as client:
        assert client.get('/documents').json() == {'documents': [], 'total': 0}
        source = tmp_path / '规则.txt'
        source.write_text('年假需要提前三天审批。', encoding='utf-8')
        client.app.state.knowledge.import_file(source)
        assert client.get('/health').json()['index_pending'] == 1
        item = client.get('/documents').json()['documents'][0]
        assert item['indexed'] is False and item['size_bytes'] > 0
        client.post('/index', json={'mode': 'build'}).raise_for_status()
        assert client.get('/health').json()['index_pending'] == 0
        assert client.get('/documents').json()['documents'][0]['indexed'] is True


def test_logging_failure_does_not_hide_original_error(tmp_path, monkeypatch):
    app = create_app(Settings(_env_file=None, data_dir=tmp_path, deepseek_api_key=''))
    def fail(*args):
        raise OSError('disk unavailable')
    monkeypatch.setattr(app.state.rag, '_log', fail)
    with TestClient(app) as client:
        response = client.post('/ask', json={'question': '年假'})
        assert response.status_code == 409
        assert response.json()['code'] == 'INDEX_NOT_READY'
