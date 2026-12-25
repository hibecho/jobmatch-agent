from app.jobs import Job
from app.profile_jobs import Profile
from app.match_score import score, evaluate


def test_points():
    job = Job(job_id="a",company="示例",title="C++ 后端",source="https://example.org", skills=["C++","Redis"])
    p = Profile(skills=["c++"])
    row = score(job,p,"C++ 后端")
    assert row["score"] == 66.67 and row["pending"] == ["Redis"]
    assert not evaluate([job],p,"C#")
    assert score(job.model_copy(update={"skills":[]}),p,"")["score"] is None
