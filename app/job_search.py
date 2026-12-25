"""候选池受 SQL 硬条件限制，向量索引按岗位快照隔离。"""
import hashlib

from app.jobs import Catalog
from app.profile_jobs import Profile


class Search:
    def __init__(self, catalog: Catalog, encoder, client):
        self.catalog = catalog
        self.encoder = encoder
        self.client = client

    def candidates(self, p: Profile):
        jobs = self.catalog.eligible(p.city, p.kind, p.daily)
        return [j for j in jobs if not any(
            term and term.casefold() in (j.company+j.text()).casefold() for term in p.excludes)]

    def semantic(self, jobs, query, limit=30):
        if not jobs:
            return []
        key = hashlib.sha256(self.encoder.identity.encode())
        for j in jobs:
            key.update(j.model_dump_json().encode())
        index = self.client.get_or_create_collection(
            "jobs-"+key.hexdigest()[:32], metadata={"hnsw:space":"cosine"},embedding_function=None)
        if index.count() != len(jobs):
            for i in range(0,len(jobs),32):
                batch = jobs[i:i+32]
                index.upsert(ids=[j.job_id for j in batch],
                             embeddings=self.encoder.embed([j.text() for j in batch]))
        return index.query(query_embeddings=self.encoder.embed([query],query=True),
                           n_results=min(limit,len(jobs)),include=["distances"])["ids"][0]
