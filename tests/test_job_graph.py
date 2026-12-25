from app.jobs import Job, Catalog
from app.job_search import Search
from app.job_graph import workflow, initial


def test_loop():
    db = Catalog(":memory:")
    db.replace([Job(job_id="cpp",company="A",title="C++ 后端",kind="实习",city="杭州",source="https://example.org")])
    graph = workflow(Search(db,None,None),"keyword")
    assert graph.invoke(initial("杭州"))["status"] == "clarify"
    result = graph.invoke(initial("杭州 服务端 实习"))
    assert result["round"] == 2 and result["status"] == "approval"
    result = graph.invoke(initial("北京 服务端 实习"))
    assert result["round"] == 3 and result["status"] == "empty"
    assert result["profile"]["city"] == "北京"
