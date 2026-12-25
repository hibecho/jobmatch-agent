import os
import subprocess
import sys

import pytest

from app.job_tasks import Tasks


def test_process(tmp_path):
    db = tmp_path/"resume.db"
    code = """
import sys
from app.jobs import Job, Catalog
from app.job_search import Search
from app.job_tasks import Tasks
from app.job_graph import workflow
db = Catalog(':memory:')
db.replace([Job(job_id='x',company='X',kind='实习',title='C++',source='https://example.org')])
t = Tasks(sys.argv[1],workflow(Search(db,None,None),'keyword'))
print(t.create('a','C++ 实习')['id'])
"""
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path), PYTHONIOENCODING="utf8")
    task = subprocess.check_output([sys.executable,"-c",code,str(db)],env=env).decode().strip()
    t = Tasks(db,None)
    assert t.recover("a",task)["status"] == "approval"
    assert t.db.execute("SELECT COUNT(*) FROM trace").fetchone()[0] == 3
    with pytest.raises(LookupError):
        t.get("b",task)
    t.db.close()

def test_actions():
    from app.job_graph import workflow
    from app.jobs import Catalog, Job
    from app.job_search import Search
    db = Catalog(":memory:")
    db.replace([Job(job_id=k,company="A",title="C++",city=k,kind="实习",source="https://example.org")
                for k in ("北京","杭州")])
    t = Tasks(":memory:",workflow(Search(db,None,None),"keyword"))
    a = t.create("a","C++ 实习")
    b = t.decide("a",a["id"],a["version"],"change",feedback="杭州")
    assert len(b["rows"]) == 1
    with pytest.raises(ValueError):
        t.decide("a",a["id"],a["version"],"approve",["北京"])
    with pytest.raises(ValueError):
        t.decide("a",b["id"],b["version"],"approve",["北京"])
    args = ("a",b["id"],b["version"],"approve",["杭州"])
    assert t.decide(*args) == t.decide(*args)
    assert t.db.execute("SELECT count(*) FROM trace WHERE node='approve'").fetchone()[0] == 1
    c = t.create("a","C++ 实习")
    assert t.decide("a",c["id"],c["version"],"cancel")["status"] == "cancelled"

def test_export(tmp_path):
    from app.jobs import Catalog, Job
    from app.job_search import Search
    from app.job_graph import workflow
    db = Catalog(":memory:")
    db.replace([Job(job_id=k,title="C++",company=k,kind="实习",source="https://example.org")
                for k in ["甲公司","乙公司"]])
    t = Tasks(":memory:",workflow(Search(db,None,None),"keyword"))
    a = t.create("a","C++ 实习")
    task = a["id"]
    with pytest.raises(ValueError):
        t.report("a",task)
    t.decide("a",task,a["version"],"approve",["甲公司"],export=True)
    with pytest.raises(OSError):
        (tmp_path/"missing"/"report.md").write_bytes(t.report("a",task))
    content = t.report("a",task).decode()
    assert "甲公司" in content and "乙公司" not in content
    assert t.get("a",task)["status"] == "saved"
