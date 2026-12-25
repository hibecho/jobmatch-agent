import json
import sqlite3
import subprocess
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace

import pytest

from scripts import schedule_jobs as sched


def config(tmp_path):
    path = tmp_path/"岗位 数据.json"
    path.write_text(json.dumps({"sources":[{"enabled":True}]}), encoding="utf8")
    return path


def test_slot():
    now = datetime(2026,12,25,0,0,tzinfo=timezone.utc)
    assert sched.latest_slot(now).isoformat() == "2026-12-25T08:00:00+08:00"
    assert sched.latest_slot(now-timedelta(seconds=1)).isoformat() == "2026-12-24T23:00:00+08:00"
    for hour in sched.HOURS:
        assert sched.latest_slot(now.astimezone(sched.ZONE).replace(hour=hour)).hour == hour


def test_catchup(tmp_path):
    file = config(tmp_path)
    now = datetime(2026,12,25,13,42,tzinfo=sched.ZONE)
    calls = []
    def run(p, check):
        calls.append(check)
        return 0
    assert sched.tick(file,now,run,tmp_path) == "updated"
    assert sched.tick(file,now+timedelta(minutes=5),run,tmp_path) == "done"
    assert sched.tick(file,now+timedelta(days=4,hours=10),run,tmp_path) == "updated"
    assert calls == [False,True]
    assert sched.tick(file,now,run,tmp_path) == "clock_skew"


def test_backoff_and_disabled(tmp_path):
    file = config(tmp_path)
    now = datetime(2026,12,25,8,tzinfo=sched.ZONE)
    def tick(m):
        return sched.tick(file,now+timedelta(minutes=m),lambda *_: 1,tmp_path)
    assert [tick(m) for m in (0,1,15,30,60)] == ["failed","backoff","failed","failed","exhausted"]
    file.write_text('{"sources":[]}',encoding="utf8")
    assert tick(75) == "disabled"


def test_lock(tmp_path):
    file = config(tmp_path)
    now = datetime(2026,12,25,8,tzinfo=sched.ZONE)
    def run(*args):
        with pytest.raises(sqlite3.OperationalError):
            sched.tick(file, now, lambda *_: pytest.fail("重复执行"), tmp_path)
        return 0
    assert sched.tick(file,now,run,tmp_path) == "updated"


def test_launch(tmp_path,monkeypatch):
    file = config(tmp_path)
    action = sched.login_action(file)
    assert action["JM_EXE"].endswith("pythonw.exe")
    assert f'"{file}"' in action["JM_ARGS"]
    def run(args,**kw):
        assert args[-2:] == [str(file),"--check-status"]
        assert "JOBMATCH_ADMIN_TOKEN" not in kw["env"]
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(subprocess,"run",run)
    assert sched.dispatch(file,True) == 0


def test_real_dispatch(tmp_path):
    from scripts import schedule_jobs
    import sqlite3
    import json
    source = tmp_path / "feed.json"
    source.write_text(json.dumps([dict(source_job_id="x",title="C++",company="示例",
                                       source_url="https://example.org",kind="实习")]))
    db = tmp_path / "jobs.db"
    file = tmp_path / "daily.json"
    file.write_text(json.dumps(dict(database=str(db),sync_vectors=False,
        sources=[dict(enabled=True,name="fixture",type="export",path=str(source))])))
    now=datetime(2026,12,25,23,tzinfo=schedule_jobs.ZONE)
    assert schedule_jobs.tick(file,now,state_dir=tmp_path)=="updated"
    assert schedule_jobs.tick(file,now,state_dir=tmp_path)=="done"
    conn=sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM crawl_runs").fetchone()[0]==1
    conn.close()


def test_daily_api_lifetime(tmp_path,monkeypatch):
    import sys,uvicorn,threading
    from scripts import schedule_jobs,run_jobmatch
    event = threading.Event()
    file = tmp_path/"config.json"
    import json
    file.write_text(json.dumps({"database":str(tmp_path/"jobs.db")}))
    def step(config,now):
        assert config == file
        event.set()
        return "done"
    def server(*args,**kwargs):
        assert event.wait(3)
    monkeypatch.setattr(schedule_jobs,"tick",step)
    monkeypatch.setattr(uvicorn,"run",server)
    for k in ["JOBMATCH_DB","JOBMATCH_LLM","JOBMATCH_MODE","HF_HUB_OFFLINE","ANONYMIZED_TELEMETRY"]:
        monkeypatch.setenv(k,"")
    monkeypatch.setattr(sys,"argv",["run_jobmatch","--daily","--config",str(file)])
    run_jobmatch.main()
    assert (tmp_path/"jobs.db").exists()
