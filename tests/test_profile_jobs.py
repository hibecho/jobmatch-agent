from app.profile_jobs import analyze


def test_clarify():
    p = analyze("熟悉 Linux，想找杭州 C++ 后端，日薪至少200元")
    assert p.skills == ["Linux"] and p.daily == 200 and p.missing() == ["kind"]
    q = analyze("实习，优先互联网，不考虑外包",p)
    assert not q.missing() and q.city == "杭州" and q.target == "C++ 后端"
    assert q.excludes == ["外包"] and q.preferences == ["互联网"]
    assert analyze("上海 Python 实习",q).skills == ["Linux"]
    assert analyze("城市：舟山",q).city == "舟山"
    assert analyze("掌握Java").missing() == ["target","kind"]
