from datetime import datetime
import json
from pathlib import Path
import secrets
import sqlite3
import subprocess
from types import SimpleNamespace

from streamlit.testing.v1 import AppTest
from frontend.job_admin import ZONE, overview


def fixture(tmp_path):
    db = tmp_path/"岗位 状态.db"
    con = sqlite3.connect(db)
    con.executescript("""
        CREATE TABLE jobs(id TEXT PRIMARY KEY, deadline TEXT);
        INSERT INTO jobs VALUES ('1', NULL), ('2','2001-01-01'), ('3', NULL), ('4', NULL);
        CREATE TABLE job_meta(id TEXT, source TEXT, status TEXT);
        INSERT INTO job_meta VALUES ('1','demo','ACTIVE'), ('3','demo','CLOSED');
        CREATE TABLE crawl_runs(source TEXT,started_at TEXT,finished_at TEXT,outcome TEXT,
            added INTEGER, changed INTEGER, unchanged INTEGER,closed INTEGER,error TEXT);
    """)
    now = datetime.now(ZONE).isoformat()
    con.executemany("INSERT INTO crawl_runs VALUES ('demo',?,?,?,1,0,0,0,'sensitive')",
                    [(now,now,"ok")]*55+[(now,now,"error")])
    con.commit()
    con.close()
    cfg = tmp_path/"配置 文件.json"
    cfg.write_text(json.dumps(dict(database=str(db),sources=[
        dict(name="demo",enabled=True),dict(name="off",enabled=False)])),encoding="utf8")
    return db,cfg


def page():
    return AppTest.from_file(str(Path(__file__).resolve().parents[1]/"frontend/job_admin.py"),
                             default_timeout=12).run()


def test_overview(tmp_path):
    db,cfg = fixture(tmp_path)
    counts,logs = overview(db)
    assert counts == {"demo":1,"历史导入":1}
    assert "sensitive" not in str(logs)
    assert logs[0]["结果"]=="失败" and len(logs)==56


def test_live_schema(tmp_path):
    from app.jobs import Catalog
    from app.job_update import merge,log,stamp
    path=tmp_path/"live.db"
    db=Catalog(path)
    try:
        merge(db,"demo",[dict(source_job_id="new",source_url="https://example.org",
                              title="开发",company="测试",status="ACTIVE")])
        with db.db:
            log(db.db,"demo",stamp(),"error",{},"HTTP 429 private")
        counts,logs=overview(path)
        assert counts=={"demo":1}
        assert logs[0]["失败分类"]=="访问频率受限" and "private" not in str(logs)
    finally:
        db.db.close()


def test_access(tmp_path,monkeypatch):
    db,cfg = fixture(tmp_path)
    monkeypatch.setenv("JOBMATCH_CRAWLER_CONFIG",str(cfg))
    monkeypatch.delenv("JOBMATCH_ADMIN_TOKEN",raising=False)
    app=page()
    assert app.warning and not app.metric
    token=secrets.token_urlsafe(24)
    monkeypatch.setenv("JOBMATCH_ADMIN_TOKEN",token)
    app=page()
    app.text_input[0].input("wrong")
    app.button[0].click().run()
    assert app.error and not app.metric
    app.text_input[0].input(token)
    app.button[0].click().run()
    assert not app.exception and app.metric[0].value=="2" and app.metric[1].value=="55"
    assert "off" not in app.selectbox[0].options
    calls=[]
    def run(args,**kw):
        assert "JOBMATCH_ADMIN_TOKEN" not in kw["env"]
        calls.append(args)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(subprocess,"run",run)
    def click(label):
        next(b for b in app.button if b.label==label).click().run()
        assert not app.exception
    click("立即更新")
    assert calls[-1][-2:]==["--config",str(cfg)]
    app.selectbox[0].select("demo").run()
    click("更新并核验状态")
    assert calls[-1][-3:]==["--source","demo","--check-status"]
    click("重试失败来源")
    assert calls[-1][-2:]==["--source","demo"]
    app.checkbox[0].check().run()
    click("重建索引")
    assert calls[-1][-3:]==["scripts.rebuild_job_index","--database",str(db)]
    click("退出管理")
    assert not app.metric
