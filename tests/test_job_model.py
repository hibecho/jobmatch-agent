import json
import httpx
import pytest

from app.job_model import Contract, DeepSeek, ModelError


class Answer(Contract):
    n: int


def fake(*items):
    it = iter(items)
    def handler(req):
        assert req.url.host == "api.deepseek.com"
        assert "13800000000" not in req.content.decode()
        v = next(it)
        if isinstance(v,int):
            return httpx.Response(v)
        return httpx.Response(200,json=dict(choices=[{"message":{"content":json.dumps(v)}}],
            usage=dict(prompt_tokens=9,completion_tokens=3)))
    return DeepSeek("demo","fixture",httpx.MockTransport(handler))


def test_model():
    m = fake({"n":1},{"n":"x"},429)
    assert m.ask("test","解析","13800000000",Answer).n == 1
    assert m.events[0]["input_tokens"] == 9
    for why in ["invalid_json","http_429"]:
        with pytest.raises(ModelError,match=why):
            m.ask("test","解析","",Answer)
    assert "fixture" not in str(m.events)

def test_extraction():
    from app.job_extract import extract
    ad = dict(body="系统研发人员\n要求掌握 Linux\n有 C++ 项目经历",company="示例",
              source_url="https://example.org",job_summary_fields=["","","全职"])
    m = fake({"roles":[dict(title="系统研发人员",line=1,end=3,projects=["C++","Redis"]),
                      dict(title="虚构岗位",line=4,end=5)]})
    job, = extract(ad,m)
    assert job.skills == ["Linux"] and job.project_requirements == ["C++"]
    assert job.kind == "全职"

def test_portrait():
    from app.job_agents import enrich
    from app.profile_jobs import analyze
    from app.match_score import score
    from app.jobs import Job
    text="我具备 Linux 技能，项目：Java，杭州 C++ 后端实习"
    p=enrich(fake(dict(target="销售",skills=["Linux","C++"],projects=["Java","Redis"])),text,analyze(text))
    assert p.skills == ["Linux"] and p.projects == ["Java"]
    assert p.city=="杭州" and p.target=="C++ 后端" and p.kind=="实习"
    job=Job(job_id="1",source="https://example.org",company="示例",title="C++ 后端",project_requirements=["Java"])
    assert score(job,p,p.target)["details"]["project"]["points"] == 100

def test_choose():
    from app.job_agents import choose
    from app.profile_jobs import Profile
    opts=["C++ 后端","C++ 后台"]
    m=fake({"choice":1},{"choice":10})
    assert choose(m,Profile(),opts,[]) == opts[1]
    assert choose(m,Profile(),opts,[]) == opts[0]
    assert m.events[-1]["result"]=="invalid_strategy"

def test_review():
    from app.job_agents import advise
    rows = [dict(job=dict(job_id="1",title="开发"),score=90,evidence=[],pending=[])]
    bad = fake(dict(ranked=[dict(job_id="2",suggestion="新增")]))
    assert advise(bad,rows)==rows and bad.events[-1]["result"]=="invalid_rank"
    assert "suggestion" not in rows[0]
    good = fake(dict(ranked=[dict(job_id="1",suggestion="核实日薪")]))
    assert advise(good,rows)[0]["suggestion"]=="核实日薪"

def test_graph_opt_in_and_resume(tmp_path):
    from app.job_api import create_api
    from app.jobs import Catalog, load
    from fastapi.testclient import TestClient
    path = tmp_path/"session.db"
    db = Catalog(path)
    load("evaluation/sample_jobs.json",db)
    db.db.close()
    model=fake(dict(target="Java",skills=[],projects=[]),dict(choice=0),
               dict(ranked=[dict(job_id="cpp",suggestion="核对岗位")]),429,429,429)
    c=TestClient(create_api(path,"keyword",lambda:model),headers={"X-Session":"x"*32})
    payload={"text":"杭州 C++ 后端实习"}
    assert c.post("/recommendations",json=payload).json()["calls"] == []
    assert not model.events
    payload["allow_model"]=True
    obj=c.post("/recommendations",json=payload).json()
    assert [x["role"] for x in obj["calls"]]==["profile","search","evaluate"]
    assert obj["rows"][0]["suggestion"]=="核对岗位"
    assert obj["rows"][0]["job"]["city"]=="杭州"
    assert sum(e["output_tokens"] for e in obj["calls"])==9
    assert c.post("/recommendations/"+obj["id"]+"/recover").json()==obj
    assert len(model.events)==3
    fallback=c.post("/recommendations",json=payload).json()
    assert fallback["status"]=="approval"
    assert [c["result"] for c in fallback["calls"]]==["http_429"]*3
