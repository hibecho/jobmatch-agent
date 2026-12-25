"""python -m scripts.check_job_search 使用本机 BGE 缓存和临时 Chroma。"""
from types import SimpleNamespace

import chromadb

from app.embedding import EmbeddingBackend
from app.job_search import Search
from app.jobs import Job

if __name__ == "__main__":
    encoder = EmbeddingBackend(SimpleNamespace(embedding_model_name="BAAI/bge-small-zh-v1.5", embedding_revision="7999e1d3359715c523056ef9478215996d62a620"))
    search = Search(None, encoder, chromadb.EphemeralClient())
    jobs = [Job(job_id=str(i), title=t, company="测试",source="https://example.org")
            for i,t in enumerate(["财务会计专员","C++后端开发工程师"])]
    for _ in range(2):
        assert search.semantic(jobs,"C++后端开发")[0] == "1"
    from app.jobs import Catalog, load
    from app.job_graph import workflow
    from app.job_tasks import Tasks
    search.catalog = Catalog(":memory:")
    load("evaluation/sample_jobs.json",search.catalog)
    tasks = Tasks(":memory:",workflow(search))
    out = tasks.create("demo","杭州 C++ 后端实习")
    assert out["rows"][0]["job"]["job_id"] == "cpp"
    saved = tasks.decide("demo",out["id"],out["version"],"approve",["cpp"],export=True)
    assert saved["status"] == "saved" and "C++" in tasks.report("demo",out["id"]).decode()
    print("BGE + Chroma + BM25 + approval: OK")
