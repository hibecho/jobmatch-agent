"""以三条合成岗位复验检索回边，默认同时运行本机 BGE，禁止在线下载。"""
import argparse
import json
import os
from pathlib import Path
from statistics import mean, median
from time import perf_counter
from types import SimpleNamespace

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["ANONYMIZED_TELEMETRY"] = "False"

from app.job_graph import workflow
from app.job_search import Search
from app.job_tasks import Tasks
from app.jobs import Catalog, load

BASE = Path(__file__).resolve().parent
OUT = BASE.parent / "delivery" / "eval"
REVISION = "7999e1d3359715c523056ef9478215996d62a620"


class MeasuredSearch(Search):
    def candidates(self, p):
        results = super().candidates(p)
        self.pool_sizes.append(len(results))
        return results

    def semantic(self, jobs, query, limit=30):
        ids = super().semantic(jobs, query, limit)
        if jobs:
            self.vector_queries += 1
        return ids


def execute(tasks, search, case):
    search.pool_sizes = []
    search.vector_queries = 0
    start = perf_counter()
    state = tasks.create("demo", case["query"])
    task = state["id"]
    initial = state["status"]
    if case["feedback"]:
        state = tasks.decide("demo", task, state["version"], "change", feedback=case["feedback"])
    plan = state.get("plan", [])
    ids = [r["job"]["job_id"] for r in state.get("rows", [])]
    if state["status"] == "approval":
        op = "cancel" if case["action"] == "cancel" else "approve"
        state = tasks.decide("demo", task, state["version"], op, ids[:1])
    elapsed = round(1000 * (perf_counter() - start), 3)
    trace = [dict(node=node, status=status, ms=ms) for node,status,ms in tasks.db.execute(
        "SELECT node,status,ms FROM trace WHERE task=? ORDER BY version", (task,))]
    writes = sum(step["node"] == "approve" for step in trace)
    reads = len(search.pool_sizes)
    expected = {"empty": "empty", "cancel": "cancelled"}.get(case["action"], "saved")
    checks = {
        "top": ids[:1] == ([case["expected"]] if case["expected"] else []),
        "state": state["status"] == expected,
        "writes": writes == case["writes"],
        "clarify": case["action"] != "clarify" or initial == "clarify",
        "change": case["action"] != "change" or initial == "approval",
        "retry": case["action"] != "retry" or reads > 1,
    }
    return dict(case=case["id"], success=all(checks.values()), status=state["status"],
                actual=ids, initial=initial, expected=expected, queries=plan,
                rounds=reads, sql_pool=search.pool_sizes.copy(), vector_queries=search.vector_queries,
                writes=writes, tool_calls=reads+writes, llm_calls=0, tokens=0, ms=elapsed,
                failed_checks=[k for k,ok in checks.items() if not ok], trace=trace)


def probe(tasks):
    """补充验证拒绝路径，结果与推荐准确性分开报告。"""
    p = tasks.create("demo","杭州 C++ 后端实习")
    task, version = p["id"], p["version"]
    checks = []

    def reject(step, call, exc):
        try:
            call()
        except exc as err:
            now = tasks.get("demo",task)
            writes = tasks.db.execute(
                "SELECT COUNT(*) FROM trace WHERE task=? AND node='approve'", (task,)).fetchone()[0]
            checks.append(dict(step=step, error=type(err).__name__, message=str(err),
                               status=now["status"], writes=writes))
        else:
            raise AssertionError(step)
    reject("未推荐岗位",lambda:tasks.decide("demo",task,version,"approve",["java"]),ValueError)
    q = tasks.decide("demo",task,version,"change",feedback="杭州 Python 开发实习")
    reject("过期审批",lambda:tasks.decide("demo",task,version,"approve",["cpp"]),ValueError)
    saved = tasks.decide("demo",task,q["version"],"approve",["py"],export=False)
    assert saved["ids"] == ["py"]
    reject("未授权导出",lambda:tasks.report("demo",task),ValueError)
    assert [c["writes"] for c in checks] == [0,0,1]
    return checks


def group(search, mode, limit, cases, repeats):
    tasks = Tasks(":memory:", workflow(search, mode, limit))
    try:
        start = perf_counter()
        for case in cases:
            execute(tasks, search, case)
        warm_ms = round((perf_counter()-start)*1000, 3)
        runs = []
        for i in range(repeats):
            for case in cases:
                row = execute(tasks, search, case)
                row["run"] = i+1
                runs.append(row)
        signature = lambda r: (r["status"],r["success"],r["actual"],r["rounds"],r["writes"])
        first = runs[:len(cases)]
        assert all(signature(r) == signature(first[n % len(cases)]) for n,r in enumerate(runs))
        assert all(len(r["sql_pool"]) == r["rounds"] ==
                   sum(step["node"] == "search" for step in r["trace"]) for r in runs)
        summary = dict(mode=mode, limit=limit, passed=sum(r["success"] for r in first),
                       cases=len(cases), repeats=repeats, warmup_ms=warm_ms,
                       median_ms=round(median(r["ms"] for r in runs),3))
        for metric in ["rounds","tool_calls","vector_queries","writes","llm_calls","tokens","ms"]:
            summary["mean_"+metric] = round(mean(r[metric] for r in runs),3)
        return dict(summary=summary, runs=runs)
    finally:
        tasks.db.close()


def report(data):
    lines = ["# 岗位推荐工作流评估", "",
             "固定 3 个合成岗位，10 个任务。每种配置预热 10 题后，按相同顺序重复执行。逐题检查各轮结果是否相同，通过数只统计不同题目。", "",
             "| 检索 | 最多轮数 | 通过 | 平均检索轮数 | 平均工具次数 | 平均向量查询 | 平均耗时 ms | 中位耗时 ms |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for g in data["groups"]:
        s = g["summary"]
        lines.append("| {mode} | {limit} | {passed}/{cases} | {mean_rounds} | {mean_tool_calls} | {mean_vector_queries} | {mean_ms} | {median_ms} |".format(**s))
    lines += ["", "同一检索方式内只改变自动检索上限。keyword 使用 BM25，hybrid 融合 BM25 与本地 BGE 向量排名。"
              "每轮读工具按查询候选池计一次，写工具按实际批准保存计一次。向量检索属于读工具内部操作，单独列出。"
              "用户修改条件后再次检索也计入任务总轮数。所有组使用离线规则，生成模型调用与 Token 消耗均为 0。", "",
              "计时涵盖任务创建、自动模拟的用户操作与保存，使用内存 SQLite，不含预热、图编译、网络传输及人工等待。"
              "不同组共享进程和模型缓存，耗时仅反映本次环境。", "",
              "## 首轮逐题结果", "",
              "表内按检索方式和轮数上限展示。通过需同时符合首位岗位、终态、写入次数及指定交互，正确的无结果和取消也计通过。", "",
              "| 题号 | 输入 | 反馈 | 期望岗位 | 期望动作 | "+" | ".join(g["summary"]["mode"]+" × "+str(g["summary"]["limit"]) for g in data["groups"])+" |",
              "|---:|---|---|---|---|"+"---|"*len(data["groups"])]
    for i,c in enumerate(data["cases"]):
        marks = ["通过" if g["runs"][i]["success"] else "失败" for g in data["groups"]]
        lines.append(f"| {c['id']} | {c['query']} | {c['feedback'] or '无'} | {c['expected'] or '无'} | {c['action']} | "+" | ".join(marks)+" |")
    lines += ["", "## 失败复盘", "",
              "第 8 题单轮检索没有保存目标岗位。查询中的“服务端”和岗位标题中的“后端”不完全重合，方向校验未通过。"
              "开放回边后，第二轮使用“后端”命中 cpp。第 10 题则在 SQL 过滤时已经没有满足日薪条件的记录，反复改词无法弥补薪资差距。"
              "这组小样本仅能说明工作流能否按预期执行，不能据此推断真实岗位的召回率或录用概率。", "",
              "另测三次预期应失败的操作。以下拒绝不计入 10 题的失败率。", "",
              "| 失败操作 | 实际返回 | 当时已保存次数 | 根因和处理 |", "|---|---|---:|---|"]
    explanations = ["参数错误。杭州实习任务中提交了北京全职岗位 java。按当前候选清单校验并保留审批。",
                    "状态错误。用户把 C++ 改成 Python，旧版本仍尝试审批。拒绝后读取最新版本，重选 py 成功。",
                    "授权错误。用户只批准保存，没有批准导出。拒绝下载，已保存清单仍存在。"]
    for row, desc in zip(data["rejections"],explanations):
        lines.append(f"| {row['step']} | {row['message']} | {row['writes']} | {desc} |")
    return "\n".join(lines)+"\n"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--keyword-only", action="store_true")
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("重复次数至少为 1")
    cases = json.loads((BASE/"job_cases.json").read_text(encoding="utf8"))
    catalog = Catalog(":memory:")
    load(BASE/"sample_jobs.json",catalog)
    search = MeasuredSearch(catalog,None,None)
    data = dict(cases=cases, jobs=json.loads((BASE/"sample_jobs.json").read_text(encoding="utf8")), groups=[])
    for mode in (["keyword"] if args.keyword_only else ["keyword","hybrid"]):
        if mode == "hybrid":
            import chromadb
            from app.embedding import EmbeddingBackend
            data["bge_version"] = REVISION
            search.encoder = EmbeddingBackend(SimpleNamespace(
                embedding_model_name="BAAI/bge-small-zh-v1.5",embedding_revision=REVISION,embedding_local_files_only=True))
            search.client = chromadb.EphemeralClient()
        for limit in [1,3]:
            g = group(search, mode, limit, cases, args.repeats)
            data["groups"].append(g)
            print(g["summary"], flush=True)
    tasks = Tasks(":memory:",workflow(search, "keyword",3))
    try:
        data["rejections"] = probe(tasks)
    finally:
        tasks.db.close()
        catalog.db.close()
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT/"results.json").write_text(json.dumps(data, ensure_ascii=False, indent=2)+"\n",encoding="utf8")
    (OUT/"results.md").write_text(report(data),encoding="utf8")


if __name__ == "__main__":
    main()
