from types import SimpleNamespace

import pytest

from app.core.errors import AppError
from app.knowledge import KnowledgeBase


def import_bytes(kb, filename, content):
    source_dir = kb.root / '.test_sources'
    source_dir.mkdir(exist_ok=True)
    path = source_dir / filename.replace('\\', '/').rsplit('/', 1)[-1]
    path.write_bytes(content)
    return kb.import_file(path)


def make_kb(tmp_path, **overrides):
    values = dict(data_dir=tmp_path, chunk_size=24, overlap=6,
                  embedding_model_name="BAAI/bge-small-zh-v1.5",
                  embedding_revision="7999e1d3359715c523056ef9478215996d62a620",
                  embedding_local_files_only=True)
    values.update(overrides)
    return KnowledgeBase(SimpleNamespace(**values))


def test_status_cache_survives_restart_but_checks_content_and_exact_chunks(tmp_path, monkeypatch):
    kb = make_kb(tmp_path)
    uploaded = import_bytes(kb, 'policy.txt', ('Annual leave approval. ' * 8).encode())
    kb.build()
    restored = make_kb(tmp_path)
    original = restored._parse
    calls = []

    def tracked(content, suffix):
        calls.append(suffix)
        return original(content, suffix)

    monkeypatch.setattr(restored, '_parse', tracked)
    assert restored.status().document_count == 1
    assert restored.list_documents()[0]['indexed'] is True
    assert calls == []
    collection = restored._collection()
    collection.delete(ids=[collection.get(include=[])['ids'][0]])
    assert restored.list_documents()[0]['indexed'] is False
    assert calls == []
    item = restored._manifest()[uploaded['document_id']]
    (restored.documents_dir / item['storage_name']).write_bytes(b'\xff\xfe')
    with pytest.raises(AppError) as error:
        restored.status()
    assert error.value.code == 'INVALID_DOCUMENT'
    assert calls == ['.txt']


def test_overlap_and_metadata(tmp_path):
    kb = make_kb(tmp_path)
    chunks = kb.split_document("doc", "制度.txt", [(None, "abcdefghij" * 8)])
    assert len(chunks) > 1
    assert chunks[0].content[-6:] == chunks[1].content[:6]
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))
    assert len({c.chunk_id for c in chunks}) == len(chunks)
    pdf_chunks = kb.split_document("pdf", "制度.pdf", [(2, "员工年假五天")])
    assert pdf_chunks[0].page == 2


def test_persistence_deduplication_and_rebuild(tmp_path):
    kb = make_kb(tmp_path, chunk_size=100)
    uploaded = import_bytes(kb, "../../制度.txt", "员工每年享有五天年假。报销必须提供发票和审批单。".encode())
    assert uploaded["filename"] == "制度.txt"
    assert import_bytes(kb, "重复.txt", "员工每年享有五天年假。报销必须提供发票和审批单。".encode())["duplicate"]
    status = kb.build()
    assert status.document_count == 1
    assert kb.build().chunk_count == status.chunk_count
    restored = make_kb(tmp_path, chunk_size=100)
    results = restored.retrieve("报销发票", 5)
    assert results[0].source == "制度.txt"
    assert "发票" in results[0].content
    assert 0 <= results[0].distance <= 2.01
    assert restored.build("rebuild").chunk_count == status.chunk_count
    assert len(restored._embed(["年"])[0]) == 512
    vector = restored._embed(["年"])[0]
    assert pytest.approx(1.0) == sum(value * value for value in vector)


def test_index_configuration_isolation(tmp_path):
    kb = make_kb(tmp_path)
    import_bytes(kb, "制度.txt", "这是公司员工管理制度。员工申请年假须提前审批。".encode())
    kb.build()
    another = make_kb(tmp_path, chunk_size=40)
    assert kb.index_id != another.index_id
    assert another.status().chunk_count == 0
    with pytest.raises(AppError):
        another.retrieve("年假", 2)


@pytest.mark.parametrize("filename,content", [
    ("empty.txt", b"   "), ("broken.pdf", b"not a pdf"),
    ("program.exe", b"hello"), ("binary.txt", b"\xff\xfe"),
])
def test_import_rejections_leave_no_documents(tmp_path, filename, content):
    kb = make_kb(tmp_path)
    with pytest.raises(AppError):
        import_bytes(kb, filename, content)
    assert not kb._manifest()


def test_invalid_configuration_and_empty_index(tmp_path):
    with pytest.raises(ValueError):
        make_kb(tmp_path, overlap=24)
    kb = make_kb(tmp_path)
    with pytest.raises(AppError):
        kb.build()
    with pytest.raises(AppError):
        kb.retrieve("", 5)


def test_real_pdf_import_and_page_source(tmp_path):
    # 构造带可提取文字的真实单页 PDF，不依赖额外的 PDF 生成包。
    stream = b"BT /F1 12 Tf 40 100 Td (Annual leave requires approval.) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    pdf = b"%PDF-1.4\n"
    offsets = [0]
    for i, obj in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf += str(i).encode() + b" 0 obj\n" + obj + b"\nendobj\n"
    xref = len(pdf)
    pdf += b"xref\n0 6\n0000000000 65535 f \n"
    pdf += b"".join(f"{offset:010} 00000 n \n".encode() for offset in offsets[1:])
    pdf += b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n" + str(xref).encode() + b"\n%%EOF"
    kb = make_kb(tmp_path, chunk_size=100)
    import_bytes(kb, "policy.pdf", pdf)
    kb.build()
    result = kb.retrieve("Annual leave approval", 1)[0]
    assert result.page == 1
    assert result.source == "policy.pdf"
    assert "Annual leave" in result.content


def test_document_listing_and_embedding_only_new_chunks(tmp_path, monkeypatch):
    kb = make_kb(tmp_path, chunk_size=100)
    first = import_bytes(kb, "年假.txt", "年假审批规则。".encode())
    assert kb.list_documents() == [dict(document_id=first["document_id"], source="年假.txt",
                                        size_bytes=len("年假审批规则。".encode()), indexed=False)]
    original = kb._embed
    calls = []
    def tracking(texts, **kwargs):
        calls.extend(texts)
        return original(texts, **kwargs)
    monkeypatch.setattr(kb, "_embed", tracking)
    kb.build()
    assert calls == ["年假审批规则。"]
    kb.build()
    assert calls == ["年假审批规则。"]
    import_bytes(kb, "报销.txt", "报销发票规则。".encode())
    kb.build()
    assert calls == ["年假审批规则。", "报销发票规则。"]
    assert all(item["indexed"] for item in kb.list_documents())


def test_failed_rebuild_keeps_old_index(tmp_path, monkeypatch):
    kb = make_kb(tmp_path, chunk_size=100)
    import_bytes(kb, "制度.txt", "年假需要经理批准。".encode())
    before = kb.build()
    previous = kb._active_name()
    original = kb._embed
    def fail(*args, **kwargs):
        raise AppError(503, "EMBEDDING_UNAVAILABLE", "test")
    monkeypatch.setattr(kb, "_embed", fail)
    with pytest.raises(AppError):
        kb.build("rebuild")
    assert kb._active_name() == previous
    assert kb.status().chunk_count == before.chunk_count
    monkeypatch.setattr(kb, "_embed", original)
    assert kb.retrieve("年假", 1)[0].content == "年假需要经理批准。"
    kb.build("rebuild")
    assert kb._active_name() != previous
    restored = make_kb(tmp_path, chunk_size=100)
    assert restored.retrieve("年假", 1)[0].content == "年假需要经理批准。"


def test_semantic_backend_is_lazy_normalized_and_separates_query(tmp_path, monkeypatch):
    import sys
    from app.embedding import BGE_QUERY_INSTRUCTION
    loads, calls = [], []
    class FakeModel:
        def __init__(self, name, **kwargs):
            loads.append((name, kwargs))
        def encode(self, texts, **kwargs):
            calls.append((texts, kwargs))
            return [[3.0, 4.0] for _ in texts]
    monkeypatch.setitem(sys.modules, "sentence_transformers", SimpleNamespace(SentenceTransformer=FakeModel))
    kb = make_kb(tmp_path, embedding_model_name="BAAI/bge-small-zh-v1.5",
                 embedding_revision="fixed-test-revision", embedding_local_files_only=True)
    assert not loads
    assert "fixed-test-revision" in kb.status().embedding_model
    assert not loads
    assert kb._embed(["资料"]) == [[0.6, 0.8]]
    assert calls[-1][0] == ["资料"]
    assert kb._embed(["问题"], query=True) == [[0.6, 0.8]]
    assert calls[-1][0] == [BGE_QUERY_INSTRUCTION + "问题"]
    assert len(loads) == 1
    assert loads[0][1]["revision"] == "fixed-test-revision"
    assert loads[0][1]["local_files_only"] is True
    assert calls[-1][1]["normalize_embeddings"] is True


def test_semantic_failure_does_not_silently_fall_back(tmp_path, monkeypatch):
    kb = make_kb(tmp_path, embedding_model_name="invalid-model")
    def fail():
        raise RuntimeError("unavailable model")
    monkeypatch.setattr(kb.embedder, "_load_model", fail)
    with pytest.raises(AppError) as caught:
        kb._embed(["资料"])
    assert caught.value.status_code == 503
    assert caught.value.code == "EMBEDDING_UNAVAILABLE"


def test_docx_paragraph_table_order_and_indexing(tmp_path):
    import io
    from docx import Document
    document = Document()
    document.add_paragraph("正文前段：员工报销材料。")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "发票"
    table.cell(0, 1).text = "审批单"
    document.add_paragraph("正文后段：提交财务审核。")
    output = io.BytesIO()
    document.save(output)
    content = output.getvalue()
    pages = KnowledgeBase._parse(content, ".docx")
    assert pages == [(None, "正文前段：员工报销材料。\n发票 | 审批单\n正文后段：提交财务审核。")]
    kb = make_kb(tmp_path, chunk_size=500)
    import_bytes(kb, "报销制度.docx", content)
    kb.build()
    result = kb.retrieve("报销发票", 1)[0]
    assert result.source == "报销制度.docx"
    assert result.page is None
    assert "审批单" in result.content


def test_markdown_import_index_retrieve(tmp_path):
    kb = make_kb(tmp_path, chunk_size=500)
    import_bytes(kb, "年假制度.MD", "# 年假制度\n\n员工年假申请需提前三天提交经理审批。".encode("utf-8-sig"))
    kb.build()
    result = kb.retrieve("年假申请", 1)[0]
    assert result.source == "年假制度.MD"
    assert "提前三天" in result.content
    assert result.page is None


@pytest.mark.parametrize("filename,content", [
    ("broken.docx", b"not a zip archive"),
    ("binary.md", b"markdown\x00binary"),
    ("encoding.md", b"\xff\xfe"),
    ("binary.txt", b"text\x00binary"),
])
def test_new_format_invalid_imports_leave_no_documents(tmp_path, filename, content):
    kb = make_kb(tmp_path)
    with pytest.raises(AppError) as caught:
        import_bytes(kb, filename, content)
    assert caught.value.code == "INVALID_DOCUMENT"
    assert not kb.list_documents()


def test_empty_docx_rejected(tmp_path):
    import io
    from docx import Document
    output = io.BytesIO()
    Document().save(output)
    kb = make_kb(tmp_path)
    with pytest.raises(AppError) as caught:
        import_bytes(kb, "empty.docx", output.getvalue())
    assert caught.value.code == "EMPTY_DOCUMENT"
    assert not kb.list_documents()


def test_docx_expanded_size_checked_before_parsing(tmp_path, monkeypatch):
    import io
    import zipfile
    import app.knowledge as knowledge_module
    monkeypatch.setattr(knowledge_module, "MAX_DOCX_EXPANDED_BYTES", 1024)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", b"x" * 2048)
    kb = make_kb(tmp_path)
    with pytest.raises(AppError) as caught:
        import_bytes(kb, "bomb.docx", output.getvalue())
    assert caught.value.status_code == 413
    assert caught.value.code == "DOCX_EXPANDED_TOO_LARGE"
    assert not kb.list_documents()


@pytest.mark.parametrize("with_old_document", [False, True])
def test_partial_build_is_not_complete_or_retrievable_and_retry_recovers(tmp_path, monkeypatch, with_old_document):
    kb = make_kb(tmp_path)
    old_id = None
    if with_old_document:
        old_id = import_bytes(kb, "旧制度.txt", "旧制度保留正常查询。".encode())["document_id"]
        kb.build()
    text = "新资料审批流程与报销材料。" * 200
    new_id = import_bytes(kb, "新增资料.txt", text.encode())["document_id"]
    expected = kb.split_document(new_id, "新增资料.txt", [(None, text)])
    assert len(expected) > 128
    original = kb._embed
    calls = 0
    def fail_second_batch(texts, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise AppError(503, "EMBEDDING_UNAVAILABLE", "test second batch failure")
        return original(texts, **kwargs)
    monkeypatch.setattr(kb, "_embed", fail_second_batch)
    with pytest.raises(AppError):
        kb.build()
    assert kb._collection().count() == 64 + int(with_old_document)
    states = {item["document_id"]: item["indexed"] for item in kb.list_documents()}
    assert states[new_id] is False
    assert kb.status().document_count == int(with_old_document)
    assert kb.status().chunk_count == int(with_old_document)
    monkeypatch.setattr(kb, "_embed", original)
    if with_old_document:
        assert states[old_id] is True
        # 即使问题更匹配部分入库的新文档，也只能召回完整的旧文档。
        assert {item.document_id for item in kb.retrieve("新资料审批报销", 20)} == {old_id}
    else:
        with pytest.raises(AppError) as caught:
            kb.retrieve("新资料审批报销", 20)
        assert caught.value.status_code == 409
        assert caught.value.code == "INDEX_NOT_READY"
    embedded_on_retry = []
    def tracking(texts, **kwargs):
        embedded_on_retry.extend(texts)
        return original(texts, **kwargs)
    monkeypatch.setattr(kb, "_embed", tracking)
    completed = kb.build()
    assert len(embedded_on_retry) == len(expected) - 64
    assert completed.chunk_count == len(expected) + int(with_old_document)
    assert all(item["indexed"] for item in kb.list_documents())
    assert any(item.document_id == new_id for item in kb.retrieve("新资料审批报销", 20))
    count = completed.chunk_count
    assert kb.build().chunk_count == count


def test_indexed_requires_exact_chunk_ids_not_only_matching_count(tmp_path):
    kb = make_kb(tmp_path, chunk_size=100)
    import_bytes(kb, "制度.txt", "员工年假审批规则。".encode())
    kb.build()
    collection = kb._collection()
    records = collection.get(include=["metadatas", "documents"])
    collection.delete(ids=records["ids"])
    collection.upsert(ids=["unexpected-chunk-id"], metadatas=records["metadatas"],
                      documents=records["documents"], embeddings=kb._embed(records["documents"]))
    assert collection.count() == 1
    assert kb.list_documents()[0]["indexed"] is False
    assert kb.status().document_count == 0
    assert kb.status().chunk_count == 0
    with pytest.raises(AppError):
        kb.retrieve("年假", 1)


@pytest.mark.parametrize("storage_error", ["missing", "corrupt"])
def test_stored_document_errors_are_controlled(tmp_path, storage_error):
    kb = make_kb(tmp_path, chunk_size=100)
    uploaded = import_bytes(kb, "制度.txt", "员工年假审批规则。".encode())
    kb.build()
    item = kb._manifest()[uploaded["document_id"]]
    path = kb.documents_dir / item["storage_name"]
    if storage_error == "missing":
        path.unlink()
    else:
        path.write_bytes(b"\xff\xfe")
    expected_code = "DOCUMENT_STORAGE_ERROR" if storage_error == "missing" else "INVALID_DOCUMENT"
    for operation in [kb.list_documents, kb.status, lambda: kb.retrieve("年假", 1)]:
        with pytest.raises(AppError) as caught:
            operation()
        assert caught.value.code == expected_code


def test_scoped_retrieve_never_mixes_documents(tmp_path):
    kb = make_kb(tmp_path, chunk_size=100)
    first = import_bytes(kb, "年假.txt", "员工年假需要经理审批。".encode())["document_id"]
    second = import_bytes(kb, "报销.txt", "员工报销需要提供发票。".encode())["document_id"]
    kb.build()
    assert {item.document_id for item in kb.retrieve("报销发票", 20, document_ids=[first])} == {first}
    assert {item.document_id for item in kb.retrieve("年假审批", 20, document_ids=[second])} == {second}
    assert {item.document_id for item in kb.retrieve("员工", 20)} == {first, second}


def test_overview_samples_beginning_middle_end_with_real_distances(tmp_path, monkeypatch):
    kb = make_kb(tmp_path, chunk_size=20, overlap=0)
    text = "".join(f"章节{i:02d}的制度内容".ljust(20, "。") for i in range(9))
    document_id = import_bytes(kb, "长资料.txt", text.encode())["document_id"]
    import_bytes(kb, "其他资料.txt", "这是其他文档，不应混入概述。".encode())
    kb.build()
    query = "zzzzzz"
    all_results = kb.retrieve(query, 20, document_ids=[document_id])
    actual_distances = {item.chunk_id: item.distance for item in all_results}
    count_before = kb._collection().count()
    calls = []
    original = kb._embed
    def tracking(texts, **kwargs):
        calls.append((texts, kwargs))
        return original(texts, **kwargs)
    monkeypatch.setattr(kb, "_embed", tracking)
    overview = kb.overview(query, [document_id], 3)
    assert [item.chunk_index for item in overview] == [0, 4, 8]
    assert {item.document_id for item in overview} == {document_id}
    assert all(item.distance == pytest.approx(actual_distances[item.chunk_id], abs=1e-6) for item in overview)
    assert all(item.distance > 0 for item in overview)
    assert calls == [([query], {"query": True})]
    assert kb._collection().count() == count_before


def test_overview_fair_quota_and_document_order(tmp_path):
    kb = make_kb(tmp_path, chunk_size=20, overlap=0)
    first = import_bytes(kb, "甲.txt", ("甲文档".ljust(20, "一") * 4).encode())["document_id"]
    second = import_bytes(kb, "乙.txt", ("乙文档".ljust(20, "二") * 4).encode())["document_id"]
    kb.build()
    results = kb.overview("概述", [second, first], 5)
    assert [(item.document_id, item.chunk_index) for item in results] == [
        (second, 0), (second, 1), (second, 3), (first, 0), (first, 3),
    ]
    assert len(kb.overview("概述", [first, second], 20)) == 8
    assert [item.document_id for item in kb.overview("概述", [second, first], 1)] == [second]


@pytest.mark.parametrize("operation", ["retrieve", "overview"])
def test_scope_unknown_incomplete_and_empty_are_controlled(tmp_path, operation):
    kb = make_kb(tmp_path, chunk_size=100)
    complete = import_bytes(kb, "完整.txt", "完整文档内容。".encode())["document_id"]
    kb.build()
    pending = import_bytes(kb, "待入库.txt", "尚未建索引的新文档。".encode())["document_id"]
    def invoke(scope):
        if operation == "retrieve":
            return kb.retrieve("文档", 3, document_ids=scope)
        return kb.overview("文档", scope, 3)
    for scope, status_code in [(["unknown"], 404), ([pending], 409), ([complete, pending], 409), ([], 400)]:
        with pytest.raises(AppError) as caught:
            invoke(scope)
        assert caught.value.status_code == status_code
    assert {item.document_id for item in invoke(None)} == {complete}
