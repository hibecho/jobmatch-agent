from fastapi.testclient import TestClient
from app.job_api import create_api
from app.jobs import Catalog, Job


def test_api(tmp_path):
    path = tmp_path/"jobs.db"
    db = Catalog(path)
    db.replace([Job(job_id="a",company="示例",title="C++",kind="实习",source="https://example.org")])
    db.db.close()
    c = TestClient(create_api(path,"keyword"),headers={"X-Session":"a"*32})
    r = c.post("/recommendations",json={"text":"C++"}).json()
    assert r["status"] == "clarify"
    url = "/recommendations/"+r["id"]
    assert c.get(url,headers={"X-Session":"b"*32}).status_code == 404
    p = c.post(url+"/resume",json=dict(version=r["version"],action="change",feedback="实习")).json()
    assert p["status"] == "approval"
    body = dict(version=p["version"],action="approve",selected=["a"],export=True)
    assert c.post(url+"/resume",json=body).json()["status"] == "saved"
    assert c.post(url+"/resume",json=body).status_code==200
    assert c.post(url+"/resume",json=dict(body,selected=["wrong"])).status_code==400
    h = c.get(url+"/history").json()
    assert h["saves"]==1 and h["tool_reads"]==1 and h["model_calls"]==0
    assert [e["result"] for e in h["audit"]]==["reused","rejected"]
    assert c.get(url+"/history",headers={"X-Session":"b"*32}).status_code==404
    link = "/job-lists/"+r["id"]
    assert c.get(link).json()["ids"] == ["a"]
    assert "示例" in c.get(link+"/report").content.decode()
    assert c.get(link+"/report",headers={"X-Session":"b"*32}).status_code == 404
