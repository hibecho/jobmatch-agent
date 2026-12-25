"""无需启动后端的 Streamlit 用户流程回归测试。"""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import requests
from streamlit.testing.v1 import AppTest

APP = Path(__file__).resolve().parents[1] / "frontend" / "app.py"


def test_initial_timeout_keeps_timeout_message():
    with patch('requests.request', side_effect=requests.Timeout('slow status')):
        app = AppTest.from_file(str(APP)).run()
    assert not app.exception
    assert any('处理时间较长' in item.value for item in app.error)
    assert not any('服务暂时无法连接' in item.value for item in app.error)


def response(payload, status=200):
    return SimpleNamespace(ok=status < 400, status_code=status, json=lambda: payload)


def fake_backend(calls, *, ready=True, answer_path="normal"):
    def request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        if url.endswith("/health"):
            return response({"index_ready": ready, "index_pending": False, "index": {"chunk_count": 3}, "answer_mode": "deepseek", "model": "private-model"})
        if url.endswith("/documents"):
            return response({"documents": [{"document_id": "document-1", "source": "资料.docx", "size_bytes": 7, "indexed": True}], "total": 1})
        if url.endswith("/ask"):
            return response({"answer": "需要发票和审批单。[1]", "path": answer_path, "latency_ms": 12, "token_usage": {"total": 20}, "request_id": "private-request-id", "sources": [{"source": "报销制度.txt", "content": "必须提供发票和审批单。", "distance": 0.12, "page": None}]})
        return response({"chunk_count": 3})
    return request


def button(app, label):
    return next(item for item in app.button if item.label == label)


def visible_text(app):
    values = []
    for kind in ("title", "subheader", "caption", "markdown", "text", "info", "success", "error"):
        values.extend(str(item.value) for item in getattr(app, kind))
    values.extend(item.label for item in app.expander)
    values.extend(item.label for item in app.button)
    return "\n".join(values)


def assert_no_technical_ui(app):
    shown = visible_text(app)
    for value in ("索引", "Token", "运行详情", "请求 ID", "private-model", "private-request-id", "API", "http://", "检索设置", "资料清单", "DeepSeek"):
        assert value not in shown
    assert not app.text_input
    assert not app.slider
    assert not app.json


def test_no_sidebar_and_chat_history_sources():
    calls = []
    with patch("requests.request", side_effect=fake_backend(calls)):
        app = AppTest.from_file(str(APP)).run()
        assert not app.exception
        assert not app.sidebar.button
        assert not app.sidebar.expander
        app.chat_input[0].set_value("报销材料是什么？").run()
        assert not app.exception
        assert len(app.chat_message) == 2
        assert any(item.label == "[1] 报销制度.txt" for item in app.expander)
        assert "必须提供发票和审批单。" in visible_text(app)
        app.chat_input[0].set_value("年假呢？").run()
        assert len(app.chat_message) == 4
        asks = [call for call in calls if call[1].endswith("/ask")]
        assert [call[2]["json"] for call in asks] == [{"question": "报销材料是什么？"}, {"question": "年假呢？"}]
        assert_no_technical_ui(app)
        button(app, "新对话").click().run()
        assert not app.chat_message


def test_offline_message_in_main_and_no_connection_details():
    with patch("requests.request", side_effect=requests.ConnectionError("http://private-host:9999")):
        app = AppTest.from_file(str(APP)).run()
        assert not app.exception
        assert app.chat_input[0].disabled
        assert any("服务暂时无法连接" in item.value for item in app.error)
        assert not app.sidebar.error
        assert "private-host" not in visible_text(app)
        assert_no_technical_ui(app)








def test_minimal_home_and_background_api_change_clear_history():
    calls = []
    with patch.dict("os.environ", {"API_URL": "http://internal-one:8000"}), patch("requests.request", side_effect=fake_backend(calls)):
        app = AppTest.from_file(str(APP)).run()
        assert not app.button
        assert not app.sidebar.subheader
        assert [item.value for item in app.main.subheader] == ["知识库问答"]
        app.chat_input[0].set_value("差旅报销需要哪些材料？").run()
        assert len(app.chat_message) == 2
        with patch.dict("os.environ", {"API_URL": "http://internal-two:8000"}):
            app.run()
        assert not app.exception
        assert not app.chat_message
        assert calls[-1][1].startswith("http://internal-two:8000")
        assert_no_technical_ui(app)


def test_existing_document_scope_and_service_change_reset():
    calls = []
    with patch.dict('os.environ', {'API_URL': 'http://scope-one:8000'}), patch('requests.request', side_effect=fake_backend(calls)):
        app = AppTest.from_file(str(APP)).run()
        app.multiselect[0].set_value(['document-1']).run()
        app.chat_input[0].set_value('这个项目的主要用途').run()
        assert not app.exception
        assert [c for c in calls if c[1].endswith('/ask')][-1][2]['json']['document_ids'] == ['document-1']
        with patch.dict('os.environ', {'API_URL': 'http://scope-two:8000'}):
            app.run()
        assert not app.exception and not app.multiselect[0].value
        assert not app.chat_message


@pytest.mark.parametrize('code,message', [
    ('llm_error', '模型服务请求失败'),
    ('llm_timeout', '模型生成超时'),
    ('llm_busy', '模型服务繁忙'),
    ('llm_auth', '模型服务鉴权失败'),
    ('llm_balance', '模型服务额度不足'),
    ('MODEL_UNAVAILABLE', '配置的生成模型不可用'),
])
def test_model_error_is_friendly_and_preserves_question(code, message):
    calls = []
    backend = fake_backend(calls)

    def request(method, url, **kwargs):
        if url.endswith("/ask"):
            return response({"message": "private DeepSeek request_id=xyz http://private-api", "code": code}, 502)
        return backend(method, url, **kwargs)

    with patch("requests.request", side_effect=request):
        app = AppTest.from_file(str(APP)).run()
        app.chat_input[0].set_value("报销？").run()
        assert not app.exception
        assert len(app.chat_message) == 2
        assert any(message in item.value for item in app.error)
        assert "private" not in visible_text(app)
        assert_no_technical_ui(app)


def test_fallback_disclosure_and_empty_library():
    calls = []
    with patch("requests.request", side_effect=fake_backend(calls, answer_path="fallback")):
        app = AppTest.from_file(str(APP)).run()
        app.chat_input[0].set_value("报销？").run()
        assert "未使用模型生成回答" in visible_text(app)
        assert_no_technical_ui(app)


def test_retrieval_details_preserve_stages_and_history():
    backend = fake_backend([])

    def request(method, url, **kwargs):
        if not url.endswith('/ask'):
            return backend(method, url, **kwargs)
        question = kwargs['json']['question']
        chunk = {'source': question + '.pdf', 'chunk_id': question + '-1', 'page': 2,
                 'content': '完整原文与尾部内容', 'distance': 0.12345}
        context = {**chunk, 'content': '完整原文'}
        return response({'answer': '回答', 'sources': [context], 'docs': [chunk, {**chunk, 'chunk_id': 'discarded', 'content': '未选中的片段'}],
                         'contexts': [context], 'generation_used': True, 'path': 'normal', 'latency_ms': 1234})

    with patch('requests.request', side_effect=request):
        app = AppTest.from_file(str(APP)).run()
        app.chat_input[0].set_value('第一问').run()
        assert not app.exception
        details = [item for item in app.expander if item.label == '检索详情']
        assert len(details) == 1 and not details[0].proto.expanded
        assert [item.label for item in app.tabs] == ['初步检索 docs · 2', '实际上下文 contexts · 1']
        assert '完整原文与尾部内容' in details[0].tabs[0].text[1].value
        assert '未选中的片段' in details[0].tabs[0].text[-1].value
        assert '完整原文' == details[0].tabs[1].text[-1].value
        assert '距离：0.1235' in visible_text(app)
        assert '耗时：1,234 ms' in visible_text(app)
        app.chat_input[0].set_value('第二问').run()
        assert not app.exception
        details = [item for item in app.expander if item.label == '检索详情']
        assert len(details) == 2
        assert '第一问.pdf' in details[0].tabs[0].text[0].value
        assert '第二问.pdf' in details[1].tabs[0].text[0].value


def test_retrieval_details_refusal_and_old_response():
    backend = fake_backend([])

    def request(method, url, **kwargs):
        if url.endswith('/ask'):
            return response({'answer': '资料不足', 'sources': [], 'docs': [], 'contexts': [],
                             'generation_used': False, 'path': 'refusal', 'latency_ms': 1})
        return backend(method, url, **kwargs)

    with patch('requests.request', side_effect=request):
        app = AppTest.from_file(str(APP)).run()
        app.chat_input[0].set_value('未知问题').run()
        assert not app.exception
        assert '本次没有初步检索片段。' in visible_text(app)
        assert '没有选入上下文的片段。' in visible_text(app)
        assert '本次未调用生成模型' in visible_text(app)
    with patch('requests.request', side_effect=backend):
        app = AppTest.from_file(str(APP)).run()
        app.chat_input[0].set_value('旧响应').run()
        assert not app.exception
        assert '该回答未记录此阶段数据' in visible_text(app)
    with patch("requests.request", side_effect=fake_backend([], ready=False)):
        app = AppTest.from_file(str(APP)).run()
        assert app.chat_input[0].disabled
        assert any("知识库暂无可用资料，请联系管理员更新。" in item.value for item in app.info)
        assert_no_technical_ui(app)




def test_existing_material_selection_never_exposes_upload_or_index_actions():
    calls = []
    with patch('requests.request', side_effect=fake_backend(calls)), patch('streamlit.file_uploader') as uploader:
        app = AppTest.from_file(str(APP)).run()
        assert not app.exception
        uploader.assert_not_called()
        assert '上传' not in visible_text(app)
        assert not app.get('file_uploader')
        assert not app.button
        assert [item.proto.popover.label for item in app.get('popover')] == ['选择资料']
        app.multiselect[0].set_value(['document-1']).run()
        app.chat_input[0].set_value('这份资料有什么要求？').run()
        assert not app.exception
        assert all(method == 'GET' or url.endswith('/ask') for method, url, _ in calls)
        assert [call[2]['json'] for call in calls if call[0] == 'POST'] == [
            {'question': '这份资料有什么要求？', 'document_ids': ['document-1']}
        ]


def test_pending_materials_only_direct_to_offline_administrator():
    calls = []
    backend = fake_backend(calls, ready=False)
    def request(method, url, **kwargs):
        if url.endswith('/documents'):
            calls.append((method, url, kwargs))
            return response({'documents': [{'document_id': 'pending', 'source': '待处理资料.md', 'indexed': False}], 'total': 1})
        return backend(method, url, **kwargs)
    with patch('requests.request', side_effect=request):
        app = AppTest.from_file(str(APP)).run()
        assert not app.exception
        assert app.chat_input[0].disabled
        assert not app.button
        assert '请联系管理员完成离线处理' in visible_text(app)
        assert '待处理资料.md' in visible_text(app)
        assert all(method == 'GET' for method, _, _ in calls)
