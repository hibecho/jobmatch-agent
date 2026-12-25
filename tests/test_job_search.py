from app.jobs import Catalog, Job
from app.job_search import Search
from app.profile_jobs import analyze


def test_filter():
    db = Catalog(":memory:")
    j = Job(job_id="a",title="C++开发",company="甲",city="杭州",kind="实习",daily=210,source="https://example.org")
    db.replace([j, j.model_copy(update={"job_id":"b","daily":None}),
                j.model_copy(update={"job_id":"c","city":"北京"})])
    s = Search(db,None,None)
    assert s.candidates(analyze("杭州 C++ 实习 日薪200元")) == [j]
    assert not s.candidates(analyze("北京 C++ 实习 日薪300元"))
    assert s.semantic([],"x") == []
