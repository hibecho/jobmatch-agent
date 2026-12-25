"""固定 Hugging Face 快照，推荐服务只读取本机文件。"""
from dataclasses import dataclass
import os
from pathlib import Path
from types import SimpleNamespace

from app.embedding import EmbeddingBackend
from app.core.errors import AppError


@dataclass(frozen=True)
class Spec:
    repo: str
    revision: str
    dim: int
    prompt: bool = True


MODELS = {
    "small": Spec("BAAI/bge-small-zh-v1.5", "7999e1d3359715c523056ef9478215996d62a620", 512),
    "base": Spec("BAAI/bge-base-zh-v1.5", "f03589ceff5aac7111bd60cfc7d497ca17ecac65", 768),
    "m3": Spec("BAAI/bge-m3", "5617a9f61b028005a4858fdac845db406aefb181", 1024, False),
}
CACHE = Path(__file__).resolve().parents[1] / "storage" / "hf-cache"


class JobEncoder(EmbeddingBackend):
    def __init__(self, spec):
        self.spec = spec
        super().__init__(SimpleNamespace(embedding_model_name=spec.repo,
                                         embedding_revision=spec.revision))
        if not spec.prompt:
            self.identity = f"sentence-transformers:{spec.repo}@{spec.revision}:dense-no-prompt-v1"

    def _load_model(self):
        if self._model is None:
            from sentence_transformers import SentenceTransformer
            # 显式首选项目目录；兼容机器原本的 Hugging Face 缓存。
            snapshot = CACHE / ("models--"+self.spec.repo.replace("/", "--")) / "snapshots" / self.spec.revision
            kwargs = {"cache_folder": str(CACHE)} if (snapshot / ".validated").is_file() else {}
            self._model = SentenceTransformer(self.model_name,revision=self.revision,
                local_files_only=True,device="cpu",trust_remote_code=False,token=False,**kwargs)
        return self._model

    def embed(self,texts,*,query=False):
        values = super().embed(texts,query=query and self.spec.prompt)
        if any(len(v) != self.spec.dim for v in values):
            raise AppError(503,"MODEL_DIMENSION","向量维度与指定模型不一致")
        return values


def make_encoder(model=None):
    name = (model or os.getenv("JOBMATCH_MODEL","small")).strip().lower()
    if name not in MODELS:
        raise ValueError("JOBMATCH_MODEL 仅支持 small、base、m3")
    return JobEncoder(MODELS[name])
