from datetime import date

import pytest

from app.jobs import Catalog, split_ad


def test_catalog(tmp_path):
    ad = dict(company="测试",source_url="https://example.org/jobs",body="招聘岗位：C++开发工程师、Java开发工程师\n联系招聘部门",
              deadline_as_published="2026-12-31",work_location="杭州")
    jobs = list(split_ad(ad))
    db = Catalog(tmp_path/"test.db")
    assert db.replace(jobs) == db.replace(jobs*2) == 2
    with pytest.raises(ValueError):
        db.replace([])
    assert len(db.eligible(today=date(2026,12,31))) == 2
    assert not db.eligible(today=date(2027,1,1))
    assert not db.eligible(kind="实习", today=date(2026,12,30))
    assert not list(split_ad(dict(ad,body="欢迎投递")))
