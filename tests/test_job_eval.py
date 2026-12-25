from evaluation.job_eval import run


def test_cases():
    rows = run()
    assert len(rows) == 20
    assert all(r["success"] for r in rows if r["limit"]==3)
    assert [r["case"] for r in rows if not r["success"]] == [8]
