from pathlib import Path
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from app.job_api import create_api
from app.jobs import Catalog, Job


def test_ui(tmp_path,monkeypatch):
    path = tmp_path/"ui.db"
    db = Catalog(path)
    db.replace([Job(job_id="a",title="Java开发",kind="全职",source="https://example.org",company="A")])
    db.db.close()
    client = TestClient(create_api(path,"keyword"))
    def request(method,url,**kw):
        kw.pop("timeout")
        return client.request(method,url,**kw)
    monkeypatch.setattr("requests.request",request)
    page = AppTest.from_file(str(Path(__file__).resolve().parents[1]/"frontend/jobmatch.py"),default_timeout=15).run()
    page.text_area[0].input("Java 全职")
    next(b for b in page.button if b.label=="查找岗位").click().run()
    assert not page.exception
    page.checkbox[0].check()
    page.checkbox[1].check().run()
    next(b for b in page.button if b.label=="批准保存").click().run()
    assert not page.exception and page.success[0].value == "求职清单已保存"
