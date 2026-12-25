"""SQLite 保存可复用向量，Chroma 按当前 SQL 候选的内容哈希限制召回。"""
from collections import defaultdict
import hashlib
import threading

import numpy as np

from app.jobs import Catalog
from app.profile_jobs import Profile


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def chunks(values, size=256):
    for i in range(0,len(values),size):
        yield values[i:i+size]


class Search:
    _lock = threading.RLock()

    def __init__(self, catalog: Catalog, encoder, client):
        self.catalog = catalog
        self.encoder = encoder
        self.client = client

    def candidates(self, p: Profile):
        jobs = self.catalog.eligible(p.city, p.kind, p.daily)
        return [j for j in jobs if not any(
            term and term.casefold() in (j.company+j.text()).casefold() for term in p.excludes)]

    def _vectors(self, docs):
        """只为未缓存的文本编码。一次 upsert 一个批次，不在编码时占写锁。"""
        db = self.catalog.db if self.catalog else None
        model = self.encoder.identity
        vectors = {}
        if db is not None:
            db.execute("""CREATE TABLE IF NOT EXISTS job_vectors(
                model TEXT, digest TEXT, vec BLOB NOT NULL, PRIMARY KEY(model,digest))""")
            for keys in chunks(list(docs)):
                placeholders = ",".join("?" for _ in keys)
                found = db.execute(f"""SELECT digest,vec FROM job_vectors WHERE model=?
                    AND digest IN ({placeholders})""",[model,*keys])
                for key, blob in found:
                    vectors[key] = np.frombuffer(blob,dtype="<f4").tolist()
        missing = [k for k in docs if k not in vectors]
        for keys in chunks(missing,16):
            batch = self.encoder.embed([docs[k] for k in keys])
            vectors.update(zip(keys,batch,strict=True))
            if db is not None:
                with db:
                    db.executemany("INSERT OR IGNORE INTO job_vectors VALUES(?,?,?)",
                                   [(model,k,np.asarray(vectors[k],dtype="<f4").tobytes()) for k in keys])
        return vectors,len(missing)

    def index(self,jobs,*,prune=False):
        docs = {}
        groups = defaultdict(list)
        for job in jobs:
            value = job.text()
            key = digest(value)
            docs[key] = value
            groups[key].append(job.job_id)
        model = self.encoder.identity
        with self._lock:
            index = self.client.get_or_create_collection(
                "jobs-v2-"+digest(model)[:32],metadata={"hnsw:space":"cosine"},embedding_function=None)
            # Chroma 只保存不变的内容向量。岗位 ID 由当前在招清单映射，旧向量不能越过硬条件。
            keys = list(docs)
            cached = set()
            for part in chunks(keys):
                cached.update(index.get(ids=part,include=[])["ids"])
            uncached = {k:v for k,v in docs.items() if k not in cached}
            vectors,count = self._vectors(docs if prune else uncached)
            for part in chunks(list(uncached)):
                index.upsert(ids=part,embeddings=[vectors[k] for k in part],
                             metadatas=[{"digest":k} for k in part])
            removed = 0
            if prune:
                # 只能在读取完整有效快照时执行。其他模型保留以支持回退。
                db = self.catalog.db
                old = [key for key, in db.execute("SELECT digest FROM job_vectors WHERE model=?",(model,))
                       if key not in docs]
                with db:
                    db.executemany("DELETE FROM job_vectors WHERE model=? AND digest=?",
                                   [(model,key) for key in old])
                removed = len(old)
                stale = set(index.get(include=[])["ids"]) - docs.keys()
                for part in chunks(list(stale)):
                    index.delete(ids=part)
        return index,groups,dict(model=model,jobs=len(jobs),unique_texts=len(docs),
                                 encoded=count,reused=len(docs)-count,removed=removed)

    def semantic(self, jobs, query, limit=30):
        if not jobs or limit < 1:
            return []
        index,groups,_ = self.index(jobs)
        keys = index.query(query_embeddings=self.encoder.embed([query],query=True),
                           where={"digest":{"$in":list(groups)}},
                           n_results=min(limit,len(groups)),include=["distances"])["ids"][0]
        return [job for key in keys for job in groups[key]][:limit]
