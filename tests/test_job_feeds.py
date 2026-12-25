import json

import httpx
import pytest

from app import job_feeds as feeds


HOST = "jobs.example.org"
URL = f"https://{HOST}/careers"


def test_export(tmp_path):
    path = tmp_path/"input.json"
    row = dict(company="示例", source_job_id="J-1", title="开发", city="杭州", source_url=URL,
               kind="实习", skills=["Linux"], daily=200, status="ACTIVE")
    conf = dict(type="export", path=str(path), name="nowcoder")
    path.write_text(json.dumps([row,row]),encoding="utf8")
    actual, = feeds.fetch(conf)
    assert actual["source_job_id"]=="J-1" and actual["daily"]==200
    path.write_text(json.dumps([row,dict(row,daily=250)]),encoding="utf8")
    with pytest.raises(ValueError,match="冲突"):
        feeds.fetch(conf)
    path.write_text(json.dumps([dict(row,source_job_id=None)]),encoding="utf8")
    with pytest.raises(ValueError,match="编号"):
        feeds.fetch(conf)
    path.write_text("[]",encoding="utf8")
    assert feeds.fetch(conf)==[]


def test_university(tmp_path):
    path = tmp_path/"ads.json"
    ad = dict(company="示例",source_url=URL,body="软件工程师\n掌握 Python",
              job_summary_fields=["面议","杭州","全职"],work_location="杭州")
    path.write_text(json.dumps([ad,ad]),encoding="utf8")
    job, = feeds.fetch(dict(type="export",path=str(path)))
    assert job["source_job_id"]==next(feeds.split_ad(ad)).job_id
    assert job["field_lines"]=={"Python":2} and job["kind_source"]=="summary"


def test_html_detail(monkeypatch):
    page = """<html><div class="zp-dept"><a>示例</a></div>
    <p class="zp-info-left-detail"><span>面议</span><span>杭州</span><span>实习</span><span>2030-01-05</span></p>
    <div class="zpgwxq"><p>软件工程师</p><p>日薪200元</p></div></html>"""
    monkeypatch.setattr(feeds,"_get",lambda *_:page)
    job, = feeds.fetch(dict(type="zju",url=URL,allowed_hosts=[HOST]))
    assert job["daily"]==200 and job["kind"]=="实习"
    assert job["deadline"]=="2030-01-05"


def test_jobposting(monkeypatch):
    payload = {"@graph":[{"@type":"JobPosting","identifier":{"value":"123"},
               "title":"前端","employmentType":"INTERN","hiringOrganization":{"name":"示例"},
               "baseSalary":{"currency":"CNY","value":{"unitText":"DAY","minValue":230}},
               "validThrough":"2030-12-01T00:00:00Z"}]}
    calls = []
    def get(url, hosts):
        calls.append(url)
        if url==URL:
            return '<a href="https://other.example/job/09">x</a><a href="/job/1">y</a><a href="/job/1#x">z</a>'
        return '<script type="application/ld+json">'+json.dumps(payload)+'</script>'
    monkeypatch.setattr(feeds,"_get",get)
    monkeypatch.setattr(feeds.time,"sleep",lambda *_:None)
    job, = feeds.fetch(dict(type="jsonld",url=URL,allowed_hosts=[HOST],link_pattern="/job/"))
    assert calls==[URL,"https://jobs.example.org/job/1"]
    assert (job["daily"],job["deadline"],job["source_job_id"])==(230,"2030-12-01","123")


@pytest.mark.parametrize("url", ["http://jobs.example.org","https://other.example",
                                 "https://me@jobs.example.org","https://jobs.example.org:8443"])
def test_disallowed(url):
    with pytest.raises(ValueError):
        feeds._get(url,[HOST])


def test_private_resolution(monkeypatch):
    monkeypatch.setattr(feeds.socket,"getaddrinfo",lambda *a,**kw:[(0,0,0,0,("127.0.0.1",443))])
    with pytest.raises(ValueError,match="公网"):
        feeds._get(URL,[HOST])


def test_https_transport(monkeypatch):
    client = httpx.Client
    logs = []
    codes = iter([503,200,302])
    def handler(req):
        logs.append(req)
        return httpx.Response(next(codes),json=[])
    monkeypatch.setattr(feeds.socket,"getaddrinfo",lambda *a,**kw:[(0,0,0,0,("8.8.8.8",443))])
    monkeypatch.setattr(feeds.time,"sleep",lambda *_:None)
    monkeypatch.setattr(feeds.httpx,"Client",lambda **kw:client(**kw,transport=httpx.MockTransport(handler)))
    assert feeds._get(URL,[HOST])=="[]"
    assert len(logs)==2 and logs[0].url.host=="8.8.8.8"
    assert logs[0].headers["host"]==logs[0].extensions["sni_hostname"]==HOST
    with pytest.raises(ValueError,match="302"):
        feeds._get(URL,[HOST])


def test_boards(monkeypatch):
    def get(url, hosts):
        if hosts==["boards-api.greenhouse.io"]:
            assert "/boards/abc/jobs?content=true" in url
            return json.dumps(dict(jobs=[dict(id=11,title="后端",absolute_url=URL,content="&lt;p&gt;职责&lt;/p&gt;")]))
        assert hosts==["api.lever.co"] and "/postings/abc?mode=json" in url
        return json.dumps([dict(id="12",text="实习",hostedUrl=URL,categories=dict(commitment="Internship"))])
    monkeypatch.setattr(feeds,"_get",get)
    conf = dict(board="abc",company="测试")
    assert feeds.fetch(dict(conf,type="greenhouse"))[0]["description"]=="职责"
    assert feeds.fetch(dict(conf,type="lever"))[0]["kind"]=="实习"
    assert not feeds.fetch(dict(conf,type="lever",enabled=False))


def test_metadata_locations(monkeypatch):
    rows = [dict(id=n, title=title, location={"name":"Shanghai, China"}, absolute_url=URL,metadata=meta)
            for n,(title,meta) in enumerate([
                ("Developer", [dict(name="Employment Type", value="Full-time")]),
                ("Software Intern", []), ("International Engineer", []),
                ("Internship",[dict(name="Job Type",value="full-time")])],1)]
    monkeypatch.setattr(feeds,"_get",lambda *_:json.dumps({"jobs":rows}))
    data = feeds.fetch(dict(type="greenhouse",board="abc",company="公司"))
    assert [row["kind"] for row in data]==["全职","实习","",""]
    assert all(row["city"]=="上海" for row in data)
