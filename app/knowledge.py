# 文档与索引核心：本地文件导入、解析清洗、字符切分、向量入库和范围检索。
# 支持 PDF、DOCX、UTF-8 TXT/MD；扫描 PDF 暂需先执行 OCR。
# 切分步长为 chunk_size - overlap，PDF 每页分别切分并保留物理页码。
# 文件 SHA-256 生成文档 ID，索引身份、文档 ID 和序号共同生成片段 ID。
# Chroma 持久化保存正文、向量及元数据；chunk_id 写入 ids，来源等写入 metadatas。
# build 补齐缺失片段；rebuild 先写临时集合，成功切换后再清理旧集合。
# 状态检查核对片段完整性；检索按文档 ID 过滤，返回余弦距离。
# 文档概述仅抽样读取片段，不代表覆盖全文。

"""最小知识库：本地文件导入、字符切分、本地语义向量和 Chroma。"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import threading
import uuid
import zipfile
from pathlib import Path

import chromadb
from pypdf import PdfReader

from app.core.errors import AppError
from app.embedding import EmbeddingBackend
from app.schemas import Chunk, IndexStatus, RetrievedChunk

_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()
logger = logging.getLogger(__name__)
MAX_DOCX_EXPANDED_BYTES = 50 * 1024 * 1024
MAX_DOCX_ARCHIVE_ENTRIES = 2000


class KnowledgeBase:
    def __init__(self, settings):
        self.settings = settings
        self.root = Path(settings.data_dir).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.documents_dir = self.root / "documents"
        self.documents_dir.mkdir(exist_ok=True)
        self.manifest_path = self.root / "documents.json"
        with _LOCKS_GUARD:
            self.lock = _LOCKS.setdefault(str(self.root), threading.RLock())
        if not 0 <= settings.overlap < settings.chunk_size:
            raise ValueError("必须满足 0 <= overlap < chunk_size")
        self.embedder = EmbeddingBackend(settings)
        self.embedding_model = self.embedder.identity
        identity = f"{self.embedding_model}:{settings.chunk_size}:{settings.overlap}:cosine"
        self.index_id = "kb-" + hashlib.sha256(identity.encode()).hexdigest()[:20]
        self.pointer_path = self.root / (self.index_id + ".json")
        chroma_path = self.root / "chroma"
        # Windows HNSW persistence can fail to reopen a non-ASCII absolute path.
        # Prefer an ASCII relative spelling of the same directory when possible.
        try:
            relative_path = os.path.relpath(chroma_path, Path.cwd())
        except ValueError:  # Different Windows drives have no relative path.
            relative_path = str(chroma_path)
        self.client = chromadb.PersistentClient(
            path=relative_path if relative_path.isascii() else str(chroma_path))

    def _manifest(self):
        if not self.manifest_path.exists():
            return {}
        return json.loads(self.manifest_path.read_text(encoding="utf-8"))

    @staticmethod
    def _parse(content: bytes, suffix: str):
        try:
            if suffix in {".txt", ".md"}:
                text = content.decode("utf-8-sig")
                if "\x00" in text:
                    raise ValueError("文本中含有二进制 NUL 字符")
                pages = [(None, text)]
            elif suffix == ".docx":
                # python-docx 会加载 ZIP 部件，必须先限制展开总量。
                with zipfile.ZipFile(io.BytesIO(content)) as archive:
                    entries = archive.infolist()
                    if (len(entries) > MAX_DOCX_ARCHIVE_ENTRIES
                            or sum(entry.file_size for entry in entries) > MAX_DOCX_EXPANDED_BYTES):
                        raise AppError(413, "DOCX_EXPANDED_TOO_LARGE", "DOCX 解压后总大小不得超过 50 MB，且部件数量不得超过 2000。")
                    if any(entry.flag_bits & 1 for entry in entries):
                        raise ValueError("不支持加密 DOCX")
                from docx import Document
                from docx.text.paragraph import Paragraph

                document = Document(io.BytesIO(content))
                blocks = []
                for block in document.iter_inner_content():
                    if isinstance(block, Paragraph):
                        blocks.append(block.text)
                    else:
                        # 读取正文顶层表格；嵌套表格、页眉页脚及文本框不在最小范围内。
                        blocks.extend(" | ".join(cell.text for cell in row.cells) for row in block.rows)
                pages = [(None, "\n".join(blocks))]
            elif suffix == ".pdf":
                reader = PdfReader(io.BytesIO(content))
                if reader.is_encrypted:
                    raise ValueError("不支持加密 PDF")
                pages = [(i + 1, page.extract_text() or "") for i, page in enumerate(reader.pages)]
            else:
                raise ValueError("不支持的文档格式")
        except AppError:
            raise
        except Exception as exc:
            raise AppError(400, "INVALID_DOCUMENT", "文件损坏、编码不支持或无法解析；TXT/Markdown 请使用 UTF-8 纯文本。") from exc
        pages = [(page, re.sub(r"[ \t]+", " ", text.replace("\r\n", "\n").replace("\r", "\n")).strip()) for page, text in pages]
        if not any(text for _, text in pages):
            raise AppError(400, "EMPTY_DOCUMENT", "文档没有可提取文本；扫描 PDF 需要先执行 OCR。")
        return pages

    def import_file(self, path: str | Path) -> dict:
        """Register a local source file for administrator-managed indexing."""
        path = Path(path)
        source = path.name
        content = path.read_bytes()
        suffix = Path(source).suffix.lower()
        if suffix not in {".txt", ".pdf", ".md", ".docx"}:
            raise AppError(400, "UNSUPPORTED_TYPE", "只支持 PDF、DOCX 和 UTF-8 TXT/Markdown。")
        self._parse(content, suffix)
        document_id = hashlib.sha256(content).hexdigest()
        with self.lock:
            manifest = self._manifest()
            duplicate = document_id in manifest
            if not duplicate:
                storage_name = document_id + suffix
                (self.documents_dir / storage_name).write_bytes(content)
                manifest[document_id] = {"source": source, "storage_name": storage_name, "size_bytes": len(content)}
                temporary = self.manifest_path.with_suffix(".tmp")
                temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
                temporary.replace(self.manifest_path)
            return {"document_id": document_id, "filename": manifest[document_id]["source"],
                    "status": "duplicate" if duplicate else "imported", "duplicate": duplicate}

    def split_document(self, document_id: str, source: str, pages) -> list[Chunk]:
        chunks = []
        for page, text in pages:
            start = 0
            while start < len(text):
                content = text[start:start + self.settings.chunk_size]
                index = len(chunks)
                chunk_id = hashlib.sha256(f"{self.index_id}:{document_id}:{index}".encode()).hexdigest()
                chunks.append(Chunk(chunk_id=chunk_id, document_id=document_id, source=source,
                                    content=content, chunk_index=index, page=page))
                if start + self.settings.chunk_size >= len(text):
                    break
                start += self.settings.chunk_size - self.settings.overlap
        return chunks

    def _embed(self, texts, *, query=False):
        return self.embedder.embed(texts, query=query)

    def _active_name(self):
        if self.pointer_path.exists():
            return json.loads(self.pointer_path.read_text(encoding="utf-8"))["collection"]
        return self.index_id

    def _collection(self):
        return self.client.get_or_create_collection(self._active_name(), metadata={"hnsw:space": "cosine"})

    def _document_states(self, collection):
        """只将当前配置所需 chunk 全部存在的受控文档视为可检索。"""
        records = collection.get(include=["metadatas"])
        actual_by_document = {}
        for chunk_id, metadata in zip(records["ids"], records["metadatas"] or []):
            actual_by_document.setdefault(metadata["document_id"], set()).add(chunk_id)
        states = []
        manifest = self._manifest()
        cache_changed = False
        for document_id, item in manifest.items():
            path = self.documents_dir / item["storage_name"]
            try:
                content = path.read_bytes()
            except OSError as exc:
                raise AppError(409, "DOCUMENT_STORAGE_ERROR", "本地文档的存储文件缺失或无法读取，请检查受控存储。") from exc
            digest = hashlib.sha256(content).hexdigest()
            layouts = item.setdefault("chunk_layout_v1", {})
            layout = layouts.get(self.index_id, {})
            count = layout.get("chunk_count")
            if (layout.get("content_sha256") != digest or type(count) is not int or count < 0):
                pages = self._parse(content, path.suffix)
                count = len(self.split_document(document_id, item["source"], pages))
                layouts[self.index_id] = {"content_sha256": digest, "chunk_count": count}
                cache_changed = True
            # IDs are deterministic; compare the exact expected set, not just counts.
            expected = {hashlib.sha256(f"{self.index_id}:{document_id}:{i}".encode()).hexdigest()
                        for i in range(count)}
            actual = actual_by_document.get(document_id, set())
            states.append(dict(document_id=document_id, source=item["source"],
                               size_bytes=item.get("size_bytes", len(content)),
                               indexed=bool(expected) and expected.issubset(actual)))
        if cache_changed:
            temporary = self.manifest_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(self.manifest_path)
        complete = {item["document_id"] for item in states if item["indexed"]}
        usable_chunk_count = sum(len(actual_by_document[document_id]) for document_id in complete)
        return states, complete, usable_chunk_count

    def list_documents(self) -> list[dict]:
        with self.lock:
            states, _, _ = self._document_states(self._collection())
            return states

    def status(self) -> IndexStatus:
        with self.lock:
            collection = self._collection()
            _, complete, usable_chunk_count = self._document_states(collection)
            return IndexStatus(index_id=self.index_id,
                               document_count=len(complete),
                               chunk_count=usable_chunk_count, embedding_model=self.embedding_model,
                               chunk_size=self.settings.chunk_size, overlap=self.settings.overlap)

    def build(self, mode="build") -> IndexStatus:
        if mode not in {"build", "rebuild"}:
            raise AppError(400, "INVALID_INDEX_MODE", "索引模式必须为 build 或 rebuild。")
        with self.lock:
            manifest = self._manifest()
            if not manifest:
                raise AppError(409, "NO_DOCUMENTS", "知识库暂无文档，请由管理员离线导入。")
            chunks = []
            for document_id, item in manifest.items():
                path = self.documents_dir / item["storage_name"]
                pages = self._parse(path.read_bytes(), path.suffix)
                chunks.extend(self.split_document(document_id, item["source"], pages))
            # 重建在临时集合完成，写入失败时保留唯一可用索引。
            previous_name = self._active_name()
            staging_name = self.index_id + "-" + uuid.uuid4().hex[:12] if mode == "rebuild" else None
            collection = self.client.create_collection(staging_name, metadata={"hnsw:space": "cosine"}) if staging_name else self._collection()
            existing = set(collection.get(include=[])["ids"])
            pending = [chunk for chunk in chunks if chunk.chunk_id not in existing]
            try:
                for start in range(0, len(pending), 64):
                    batch = pending[start:start + 64]
                    metadatas = []
                    for chunk in batch:
                        metadata = {"document_id": chunk.document_id, "source": chunk.source, "chunk_index": chunk.chunk_index}
                        if chunk.page is not None:
                            metadata["page"] = chunk.page
                        metadatas.append(metadata)
                    collection.upsert(ids=[c.chunk_id for c in batch], documents=[c.content for c in batch],
                                      embeddings=self._embed([c.content for c in batch]), metadatas=metadatas)
                if staging_name:
                    temporary = self.pointer_path.with_suffix(".tmp")
                    temporary.write_text(json.dumps({"collection": staging_name}), encoding="utf-8")
                    temporary.replace(self.pointer_path)
            except Exception:
                if staging_name:
                    try:
                        self.client.delete_collection(staging_name)
                    except Exception:
                        logger.warning("重建失败后的临时集合清理失败：%s", staging_name)
                raise
            if staging_name and previous_name in {item.name for item in self.client.list_collections()}:
                # 仅在新索引指针持久化后清理旧集合；不影响新集合可用性。
                try:
                    self.client.delete_collection(previous_name)
                except Exception:
                    logger.warning("新索引已生效，旧集合清理失败：%s", previous_name)
            return self.status()

    def _selected_documents(self, collection, document_ids):
        states, complete, _ = self._document_states(collection)
        known = {item["document_id"] for item in states}
        if document_ids is None:
            selected = [item["document_id"] for item in states if item["indexed"]]
        else:
            selected = list(dict.fromkeys(document_ids))
            if not selected:
                raise AppError(400, "INVALID_DOCUMENT_SCOPE", "请选择至少一份文档。")
            if any(document_id not in known for document_id in selected):
                raise AppError(404, "DOCUMENT_NOT_FOUND", "所选文档不存在。")
            if any(document_id not in complete for document_id in selected):
                raise AppError(409, "INDEX_NOT_READY", "所选文档索引尚未完整，请先建索引或重试未完成的索引任务。")
        if not selected:
            raise AppError(409, "INDEX_NOT_READY", "当前配置尚无完整文档索引，请先建索引或重试未完成的索引任务。")
        return selected

    def _query_chunks(self, collection, query, where, n_results):
        result = collection.query(query_embeddings=self._embed([query], query=True), n_results=n_results,
                                  where=where, include=["documents", "metadatas", "distances"])
        return [RetrievedChunk(chunk_id=chunk_id, document_id=metadata["document_id"],
                               source=metadata["source"], content=content,
                               chunk_index=metadata["chunk_index"], page=metadata.get("page"), distance=float(distance))
                for chunk_id, content, metadata, distance in zip(result["ids"][0], result["documents"][0],
                                                                result["metadatas"][0], result["distances"][0])]

    def retrieve(self, query: str, top_k: int, document_ids=None) -> list[RetrievedChunk]:
        if not query.strip() or not 1 <= top_k <= 20:
            raise AppError(400, "INVALID_QUERY", "问题不能为空且 top_k 必须介于 1 到 20。")
        with self.lock:
            collection = self._collection()
            selected = self._selected_documents(collection, document_ids)
            where = {"document_id": {"$in": selected}}
            available = len(collection.get(where=where, include=[])["ids"])
            return self._query_chunks(collection, query, where, min(top_k, available))

    def overview(self, query: str, document_ids, top_k: int) -> list[RetrievedChunk]:
        """均匀采样文档片段，距离仍由 Chroma 计算；不代表全文摘要。"""
        if not query.strip() or not 1 <= top_k <= 20:
            raise AppError(400, "INVALID_QUERY", "问题不能为空且 top_k 必须介于 1 到 20。")
        with self.lock:
            collection = self._collection()
            selected = self._selected_documents(collection, document_ids)
            records = collection.get(where={"document_id": {"$in": selected}}, include=["metadatas"])
            by_document = {document_id: set() for document_id in selected}
            for metadata in records["metadatas"] or []:
                by_document[metadata["document_id"]].add(metadata["chunk_index"])
            quotas = dict.fromkeys(selected, 0)
            remaining = top_k
            while remaining:
                allocated = False
                for document_id in selected:
                    if quotas[document_id] < len(by_document[document_id]):
                        quotas[document_id] += 1
                        remaining -= 1
                        allocated = True
                        if not remaining:
                            break
                if not allocated:
                    break
            filters = []
            sample_count = 0
            for document_id in selected:
                quota = quotas[document_id]
                if not quota:
                    continue
                indices = sorted(by_document[document_id])
                sampled = [indices[0]] if quota == 1 else [indices[i * (len(indices) - 1) // (quota - 1)] for i in range(quota)]
                filters.append({"$and": [{"document_id": document_id}, {"chunk_index": {"$in": sampled}}]})
                sample_count += len(sampled)
            where = filters[0] if len(filters) == 1 else {"$or": filters}
            docs = self._query_chunks(collection, query, where, sample_count)
            order = {document_id: i for i, document_id in enumerate(selected)}
            return sorted(docs, key=lambda doc: (order[doc.document_id], doc.chunk_index))
