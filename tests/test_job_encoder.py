import pytest
import chromadb
from app.job_encoder import make_encoder
from app.job_search import Search
from app.jobs import Catalog, Job


class CounterEncoder:
    def __init__(self, identity):
        self.identity = identity
        self.docs = []
    def embed(self,texts,*,query=False):
        if not query:
            self.docs.extend(texts)
        return [[1.,0.] if "Java" in text else [0.,1.] for text in texts]


def test_cache(tmp_path):
    path = tmp_path/"jobs.db"
    catalog = Catalog(path)
    e = CounterEncoder(str(path))
    client = chromadb.EphemeralClient()
    search = Search(catalog,e,client)
    a = Job(job_id="a",title="Java",company="甲",source="https://example.org")
    b = a.model_copy(update={"job_id":"b"})
    c = a.model_copy(update={"job_id":"c","title":"C++"})
    assert search.semantic([a,b,c],"Java")[:2] == ["a","b"]
    assert len(e.docs)==2
    assert search.semantic([c],"Java")==["c"]
    catalog.db.close()
    # 模拟服务重启，仅有磁盘缓存。
    from app.job_search import digest
    client.delete_collection("jobs-v2-"+digest(e.identity)[:32])
    db = Catalog(path)
    service = Search(db,e,client)
    assert service.semantic([b.model_copy(update={"daily":200})],"Java")==["b"]
    assert len(e.docs)==2
    row = service.index([c],prune=True)[2]
    assert row["removed"] == 1 and row["encoded"]==0
    newer = CounterEncoder(e.identity+"-new")
    assert Search(db,newer,client).index([c])[2]["encoded"]==1
    assert service.index([c.model_copy(update={"description":"new"})])[2]["encoded"]==1
    other = Catalog(":memory:")
    assert Search(other,e,client).index([c],prune=True)[2]["encoded"]==1
    other.db.close()
    db.db.close()


def test_variants(monkeypatch):
    monkeypatch.setenv("JOBMATCH_MODEL","base")
    assert make_encoder().spec.dim==768
    assert make_encoder("small").spec.dim==512
    assert not make_encoder("m3").spec.prompt
    with pytest.raises(ValueError):
        make_encoder("not-configured")
