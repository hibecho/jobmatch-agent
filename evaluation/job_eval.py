"""固定样例仅衡量流程正确性，关键词模式不调用外部模型。"""
import json
from pathlib import Path
from time import perf_counter

from app.jobs import Catalog, load
from app.job_graph import workflow
from app.job_search import Search
from app.job_tasks import Tasks


def run():
    folder = Path(__file__).parent
    db = Catalog(":memory:")
    load(folder/"sample_jobs.json",db)
    cases = json.loads((folder/"job_cases.json").read_text(encoding="utf8"))
    result = []
    for rounds in [1,3]:
        t = Tasks(":memory:",workflow(Search(db,None,None),"keyword",rounds))
        for case in cases:
            start = perf_counter()
            a = t.create("demo",case["query"])
            task = a["id"]
            initial = a["status"]
            if case["feedback"]:
                a = t.decide("demo",task,a["version"],"change",feedback=case["feedback"])
            ids = [r["job"]["job_id"] for r in a.get("rows",[])]
            if a["status"]=="approval":
                action = "cancel" if case["action"]=="cancel" else "approve"
                a = t.decide("demo",task,a["version"],action,ids[:1])
            trace = [r[0] for r in t.db.execute("SELECT node FROM trace WHERE task=? ORDER BY version",(task,))]
            expect = {"empty":"empty","cancel":"cancelled"}.get(case["action"],"saved")
            ok = (ids[:1] == ([case["expected"]] if case["expected"] else [])
                  and a["status"] == expect and trace.count("approve")==case["writes"]
                  and (case["action"]!="clarify" or initial=="clarify"))
            result.append(dict(case=case["id"],limit=rounds,success=ok,status=a["status"],
                               actual=ids,rounds=trace.count("search"),writes=trace.count("approve"),
                               llm_calls=0,tokens=0,ms=round(1000*(perf_counter()-start),2),
                               trace=trace,reason="" if ok else "预期 "+expect+" / "+case["expected"]))
        t.db.close()
    db.db.close()
    return result


if __name__ == "__main__":
    rows = run()
    for n in (1,3):
        group = [r for r in rows if r["limit"]==n]
        print(n, sum(r["success"] for r in group),"/",len(group),
              "failed:",[r["case"] for r in group if not r["success"]])
    Path("storage").mkdir(exist_ok=True)
    Path("storage/job_eval.json").write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding="utf8")
