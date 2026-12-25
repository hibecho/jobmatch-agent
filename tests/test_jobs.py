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


def opening(body, kind):
    return next(split_ad(dict(company="测试", source_url="https://example.org",
                              body=body, job_summary_fields=["面议", "杭州", kind])))


@pytest.mark.parametrize("body,summary,expected,origin", [
    ("研发工程师\n要求有实习经验", "全职", "全职", "summary"),
    ("研发工程师", "实习", "实习", "summary"),
    ("研发工程师", "全职,实习", "", "mixed"),
    ("研发工程师实习生", "全职,实习", "实习", "title"),
    ("研发工程师实习生", "全职", "", "conflict"),
    ("研发工程师\n实习生专项招聘", "全职", "", "conflict"),
    ("研发工程师", "校园招聘", "", "unknown"),
])
def test_kind(body, summary, expected, origin):
    j = opening(body,summary)
    assert (j.kind,j.kind_source) == (expected,origin)


def test_titles_distinguish_duties():
    ad = dict(company="示例", source_url="https://example.org",body=(
        "模拟电路设计实习生\n工作职责：\n6、 协助应用工程师，现场应用工程师解决客户问题\n"
        "能够独立完成模型开发\n参与软件开发\n1. 3D打印工程师\n2、 C++开发工程师"))
    assert [j.title for j in split_ad(ad)] == ["模拟电路设计实习生","3D打印工程师","C++开发工程师"]


def test_fields_do_not_cross_roles():
    ad = dict(company="测试",source_url="https://example.org",body=(
        "后端开发实习生\n任职要求：\n掌握 C++、Linux\n熟悉 Redis 优先\n日薪：200-300元/天\n"
        "前端开发实习生\n要求掌握 Vue\n月薪 5000元/月"))
    a,b = list(split_ad(ad))
    assert a.daily == 200 and a.skills == ["C++","Linux"] and a.bonus == ["Redis"]
    assert a.field_lines == {"C++":3,"Linux":3,"Redis":4,"daily":5}
    assert b.daily is None and b.skills == ["Vue"]


def test_ambiguous_fields():
    assert opening("算法工程师\n硕士200元/天，博士300-500元/天","实习").daily is None
    a = opening("Java开发工程师、软件工程师\n掌握 Java\n日薪300元","实习")
    assert not a.skills and a.daily is None
    assert not list(split_ad(dict(company="测试",source_url="https://example.org",
                                  body="应届毕业生或大四在校实习生\n功能开发")))


def test_sections_and_bonus():
    j = opening("模型工程师\n熟悉 Git\n【有后端经验者优先考虑】\n精通 Redis\n"
                "Infra工程师 (实习岗同步开放申请)\n岗位职责\n熟悉 Docker", "全职")
    assert j.skills == ["Git"] and j.bonus == ["Redis"]
    assert j.field_lines == {"Git":2,"Redis":4}
    assert not list(split_ad(dict(company="测试", source_url="https://example.org",
                                  body="1. 负责数据清理、模型开发，整理文档。")))
