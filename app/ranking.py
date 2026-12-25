import math
import re
from collections import Counter


def tokens(text):
    return re.findall(r"c\+\+|c#|[a-z0-9]+|[\u4e00-\u9fff]",text.casefold())


def bm25(jobs, query):
    docs = {j.job_id: Counter(tokens(j.title)) for j in jobs}
    avg = sum(d.total() for d in docs.values()) / max(1,len(docs)) or 1
    scores = Counter()
    for word in set(tokens(query)):
        df = sum(word in d for d in docs.values())
        idf = math.log(1+(len(docs)-df+.5)/(df+.5))
        for key, d in docs.items():
            if word in d:
                scores[key] += idf*d[word]*2.2/(d[word]+1.2*(.25+.75*d.total()/avg))
    return [k for k,_ in scores.most_common()]


def fuse(*lists):
    scores = Counter()
    for ids in lists:
        for rank,key in enumerate(dict.fromkeys(ids),1):
            scores[key] += 1/(60+rank)
    return [k for k,_ in scores.most_common()]


def retrieve(search, profile, query, mode="hybrid", limit=30):
    pool = search.candidates(profile)
    by_id = {j.job_id:j for j in pool}
    if mode not in ("vector","keyword","hybrid"):
        raise ValueError("未知检索模式")
    words = bm25(pool,query)[:limit] if mode != "vector" else []
    vectors = search.semantic(pool,query,limit) if mode != "keyword" else []
    from app.job_update import group_key
    seen = {}
    picked = []
    for key in fuse(words,vectors):
        job = by_id[key]
        signature = group_key(job)
        if job.description.strip() and signature in seen and seen[signature]!=job.source.host:
            continue
        seen[signature] = job.source.host
        picked.append(job)
    return picked[:limit]
