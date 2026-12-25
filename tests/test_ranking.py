from app.ranking import bm25, fuse
from app.jobs import Job


def test_mix():
    pool = [Job(job_id=t,title=t,source="https://example.org",company="x") for t in ["C#","C++","C"]]
    assert bm25(pool,"C++") == ["C++"]
    assert fuse(["a","b","b"],["b","c"]) == ["b","a","c"]
