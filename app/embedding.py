# 向量化模块：把文本片段与问题转换为供 Chroma 比较的数字向量。
# SentenceTransformer 按需加载本地缓存中的语义模型，在本地 CPU 上编码。
# 查询添加 BGE 检索提示，文档不添加；检查并归一化输出向量。
# 模型不可用时报告错误，不切换到其他向量化方式。

"""Local semantic embeddings; models load only when vectors are required."""
from __future__ import annotations

import threading

import numpy as np

from app.core.errors import AppError

BGE_QUERY_INSTRUCTION = "为这个句子生成表示以用于检索相关文章："


class EmbeddingBackend:
    def __init__(self, settings):
        self._model = None
        self._lock = threading.RLock()
        self.model_name = settings.embedding_model_name
        self.revision = getattr(settings, "embedding_revision", "") or None
        self.local_files_only = getattr(settings, "embedding_local_files_only", True)
        self.identity = f"sentence-transformers:{self.model_name}@{self.revision or 'default-unpinned'}:normalized-bge-query-v1"

    def _load_model(self):
        if self._model is None:
            from sentence_transformers import SentenceTransformer
            self._model = SentenceTransformer(
                self.model_name, revision=self.revision, local_files_only=self.local_files_only,
                device="cpu", trust_remote_code=False,
            )
        return self._model

    def embed(self, texts: list[str], *, query: bool = False) -> list[list[float]]:
        if not texts:
            return []
        with self._lock:
            try:
                model = self._load_model()
                inputs = [BGE_QUERY_INSTRUCTION + text for text in texts] if query else texts
                vectors = np.asarray(model.encode(inputs, normalize_embeddings=True,
                                                  convert_to_numpy=True, show_progress_bar=False), dtype=float)
                if vectors.ndim != 2 or len(vectors) != len(texts) or not np.isfinite(vectors).all():
                    raise ValueError("模型返回无效向量")
                norms = np.linalg.norm(vectors, axis=1, keepdims=True)
                if (norms == 0).any():
                    raise ValueError("模型返回零向量")
                return (vectors / norms).tolist()
            except Exception as exc:
                raise AppError(503, "EMBEDDING_UNAVAILABLE", "本地语义向量模型加载或推理失败，请检查模型、版本与本地缓存。") from exc
