from datetime import date
import pytest

from app.jobs import Catalog
from app.job_update import merge
from app.job_search import Search
from app.ranking import retrieve
from app.profile_jobs import Profile


def row(key="01", **kw):
    return dict(dict(source_job_id=key, source_url="https://a.example/"+key, status="ACTIVE",
                     title="C++ 后端", kind="实习", city="杭州", daily=230,
                     company="样例", description="Linux 网络编程"), **kw)


def test_incremental():
    c = Catalog(":memory:")
    assert merge(c,"a",[row(), row("02")])["added"] == 2
    old = c.eligible()[0].job_id
    assert merge(c,"a",[row(),row("02")])["unchanged"] == 2
    assert not any(merge(c,"a",[]).values())
    assert merge(c,"a",[row(daily=200)])["changed"] == 1
    assert len(c.eligible(daily=220)) == 1
    assert c.eligible()[0].job_id == old
    assert merge(c,"a",[dict(source_job_id="01",status="CLOSED")])["closed"] == 1
    assert len(c.eligible())==1
    merge(c,"a",[row(),row("02",status="UNKNOWN")])
    assert len(c.eligible())==1
    merge(c,"a",[row(deadline="2096-12-25")])
    assert len(c.eligible(today=date(2096,12,25)))==1
    assert not c.eligible(today=date(2096,12,26))
    with pytest.raises(ValueError):
        merge(c,"a",[row(),row("02",company="")])
    assert not c.eligible(today=date(2096,12,26))


def test_same_opening_in_two_feeds():
    c = Catalog(":memory:")
    merge(c,"a",[row()])
    merge(c,"b",[row(source_url="https://b.example/1")])
    assert len(c.eligible())==2
    assert len(retrieve(Search(c,None,None),Profile(),"C++","keyword"))==1
    merge(c,"a",[row(status="CLOSED")])
    assert c.eligible()[0].source.host=="b.example"


@pytest.mark.parametrize("change",[{"status":"CLOSED"},{"daily":100}])
def test_approval_does_not_save_stale_listing(tmp_path,change):
    from app.job_tasks import Tasks
    from app.job_graph import workflow
    path=tmp_path/"jobs.db"
    c=Catalog(path)
    merge(c,"a",[row()])
    t=Tasks(path,workflow(Search(c,None,None),"keyword"))
    a=t.create("owner","杭州 C++ 实习")
    selected=[a["rows"][0]["job"]["job_id"]]
    merge(c,"a",[row(**change)])
    with pytest.raises(ValueError,match="岗位已变更"):
        t.decide("owner",a["id"],a["version"],"approve",selected)
    assert t.history("owner",a["id"])["saves"]==0
    t.db.close()
    c.db.close()


def test_absence_requires_two_complete_snapshots():
    c = Catalog(":memory:")
    merge(c,"one",[row(),row("02")])
    merge(c,"one",[],complete=True)
    merge(c,"one",[row("02")])
    merge(c,"one",[row("02")],complete=True)
    assert len(c.eligible())==2
    assert merge(c,"one",[row("02")],complete=True)["unverified"]==1
    assert len(c.eligible())==1
    merge(c,"one",[row()])
    assert len(c.eligible())==2


def test_config_partial_failure(tmp_path):
    from scripts.crawl_jobs import run
    import json
    good = tmp_path/"feed.json"
    good.write_text(json.dumps([row()]))
    config = tmp_path/"config.json"
    db = tmp_path/"data.db"
    config.write_text(json.dumps(dict(database=str(db),sync_vectors=False,sources=[
        dict(type="export",path=str(good),name="one",enabled=True),
        dict(type="export",path=str(tmp_path/"gone.json"),name="two",enabled=True)])))
    result = run(config)
    assert result["one"]["added"]==1 and result["two"]["outcome"]=="error"
    good.write_text("invalid")
    assert run(config)["one"]["outcome"]=="error"
    c=Catalog(db)
    assert len(c.eligible())==1
    c.db.close()
