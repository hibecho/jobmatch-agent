# 数据契约：用 Pydantic 定义片段、索引状态、文档信息与接口请求响应。
# Chunk 保存身份、来源、正文、序号和可选页码；RetrievedChunk 增加距离。
# AskRequest 校验问题、top_k 与文档范围；IndexRequest 限定建库模式。
# AskResponse 保存答案、来源、路径、耗时、Token、request_id 和检索过程。
# docs 是初步候选，contexts 是筛选后证据，sources 与 contexts 对应。
# 这些类只定义结构与校验，不执行解析、检索或生成。

from typing import Literal
from pydantic import BaseModel, Field, field_validator


class Chunk(BaseModel):
    chunk_id: str
    document_id: str
    source: str
    content: str
    chunk_index: int
    page: int | None = None


class RetrievedChunk(Chunk):
    distance: float


class IndexStatus(BaseModel):
    index_id: str
    document_count: int
    chunk_count: int
    embedding_model: str
    chunk_size: int
    overlap: int
    distance_metric: str = 'cosine'


class IndexRequest(BaseModel):
    mode: Literal['build', 'rebuild'] = 'build'


class DocumentInfo(BaseModel):
    document_id: str
    source: str
    size_bytes: int
    indexed: bool


class DocumentList(BaseModel):
    documents: list[DocumentInfo]
    total: int


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    top_k: int | None = Field(default=None, ge=1, le=20)
    document_ids: list[str] | None = Field(default=None, min_length=1, max_length=10)

    @field_validator('document_ids')
    @classmethod
    def clean_document_ids(cls, values):
        if values is None:
            return None
        cleaned = [value.strip() for value in values]
        if any(not value or len(value) > 128 for value in cleaned):
            raise ValueError('文档标识不能为空或超过128字符')
        return list(dict.fromkeys(cleaned))

    @field_validator('question')
    @classmethod
    def clean_question(cls, value):
        value = value.strip()
        if not value:
            raise ValueError('问题不能为空')
        return value


class AskResponse(BaseModel):
    answer: str
    sources: list[RetrievedChunk]
    path: Literal['normal', 'refusal', 'fallback']
    latency_ms: float
    token_usage: dict | None = None
    request_id: str
    docs: list[RetrievedChunk] | None = Field(default=None, description='本次初步检索或概述取样的片段，尚未进行上下文筛选与裁剪')
    contexts: list[RetrievedChunk] | None = Field(default=None, description='筛选及裁剪后的实际证据，顺序与sources一致')
    generation_used: bool | None = Field(default=None, description='本次是否实际调用生成模型；旧响应可能不提供')
