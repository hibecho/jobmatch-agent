from types import SimpleNamespace
import sys

import numpy as np
import pytest

from app.core.config import Settings
from app.core.errors import AppError
from app.embedding import BGE_QUERY_INSTRUCTION, EmbeddingBackend


def options(**values):
    return SimpleNamespace(embedding_model_name='local-test-model',
                           embedding_revision='test-revision',
                           embedding_local_files_only=True, **values)


def test_local_model_is_lazy_cached_and_receives_query_instruction(monkeypatch):
    loads, encodes = [], []

    class Model:
        def encode(self, texts, **kwargs):
            encodes.append((texts, kwargs))
            return np.array([[3., 4.]] * len(texts))

    def load(name, **kwargs):
        loads.append((name, kwargs))
        return Model()

    monkeypatch.setitem(sys.modules, 'sentence_transformers', SimpleNamespace(SentenceTransformer=load))
    backend = EmbeddingBackend(options())
    assert not loads
    assert backend.embed(['岗位要求']) == [[.6, .8]]
    assert backend.embed(['软件开发'], query=True) == [[.6, .8]]
    assert len(loads) == 1
    assert loads[0] == ('local-test-model', dict(revision='test-revision',
                                               local_files_only=True, device='cpu',
                                               trust_remote_code=False))
    assert encodes[0][0] == ['岗位要求']
    assert encodes[1][0] == [BGE_QUERY_INSTRUCTION + '软件开发']
    assert encodes[0][1] == dict(normalize_embeddings=True, convert_to_numpy=True,
                                show_progress_bar=False)
    assert backend.identity == 'sentence-transformers:local-test-model@test-revision:normalized-bge-query-v1'


def test_empty_input_does_not_load_model(monkeypatch):
    backend = EmbeddingBackend(options())
    monkeypatch.setattr(backend, '_load_model', lambda: pytest.fail('unexpected model loading'))
    assert backend.embed([]) == []


@pytest.mark.parametrize('vectors', [[[0., 0.]], [[np.nan, 1.]], [[np.inf, 1.]],
                                     [1., 2.], [[1., 2.], [2., 3.]]])
def test_invalid_semantic_vectors_are_controlled_errors(monkeypatch, vectors):
    backend = EmbeddingBackend(options())
    model = SimpleNamespace(encode=lambda *args, **kwargs: vectors)
    monkeypatch.setattr(backend, '_load_model', lambda: model)
    with pytest.raises(AppError) as caught:
        backend.embed(['招聘条件'])
    assert caught.value.code == 'EMBEDDING_UNAVAILABLE'


def test_model_loading_failure_has_no_alternative_encoder(monkeypatch):
    backend = EmbeddingBackend(options())

    def missing():
        raise OSError('missing local model')

    monkeypatch.setattr(backend, '_load_model', missing)
    with pytest.raises(AppError) as caught:
        backend.embed(['招聘条件'])
    assert caught.value.code == 'EMBEDDING_UNAVAILABLE'
    assert isinstance(caught.value.__cause__, OSError)


def test_settings_only_exposes_semantic_configuration():
    settings = Settings(_env_file=None)
    assert settings.embedding_local_files_only is True
    assert settings.embedding_model_name == 'BAAI/bge-small-zh-v1.5'
    assert not {'embedding_backend', 'embedding_dimensions', 'min_similarity',
                'max_upload_mb'}.intersection(Settings.model_fields)
