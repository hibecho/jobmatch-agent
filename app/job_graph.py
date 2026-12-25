"""每个节点产生 JSON 状态，外部执行器负责持久化与人工操作。"""
from langgraph.graph import StateGraph, START, END

from app.jobs import Job
from app.job_agents import enrich, choose, advise
from app.job_model import ModelError
from app.profile_jobs import Profile, analyze
from app.ranking import retrieve
from app.match_score import evaluate


def workflow(search, mode="hybrid", max_rounds=3, model=None):
    def optional(state, fn, default):
        if model is None or not state.get("allow_model"):
            return default
        try:
            return fn()
        except ModelError:
            return default

    def tracked(name, fn):
        def run(state):
            start = len(model.events) if model else 0
            result = fn(state)
            calls = model.events[start:] if model else []
            result["calls"] = state.get("calls",[]) + calls
            if state.get("allow_model") and model is None:
                result["model_warning"] = "模型未配置，使用本地规则"
            return result
        return run

    if not 1 <= max_rounds <= 3:
        raise ValueError("检索轮数应为 1 到 3")

    def profile(state):
        p = analyze(state["input"], Profile(**state.get("profile",{})))
        if state["input"]:
            p = optional(state,lambda:enrich(model,state["input"],p),p)
        return {**state, "input":"", "profile":p.model_dump(), "missing":p.missing(),
                "status":"clarify" if p.missing() else "search", "round":0,
                "rows":[], "plan":[p.target]}

    def search_jobs(state):
        p = Profile(**state["profile"])
        opts = state.get("options") or [state["plan"][-1]]
        q = optional(state,lambda:choose(model,p,opts,state["plan"][:-1]),opts[0])
        jobs = retrieve(search,p,q,mode)
        unknown = search.catalog.db.execute(
            "SELECT COUNT(*) FROM jobs WHERE kind='' AND (deadline IS NULL OR deadline>=date('now','localtime'))"
        ).fetchone()[0]
        return {**state,"options":[],"plan":state["plan"][:-1]+[q],"unverified_type":unknown,"query":q,"round":state["round"]+1,
                "pool":[j.model_dump(mode="json") for j in jobs],"status":"evaluate"}

    def review(state):
        p = Profile(**state["profile"])
        rows = evaluate([Job(**j) for j in state["pool"]],p,state["query"])
        if rows:
            rows = optional(state,lambda:advise(model,rows),rows)
        synonyms = [("服务端","后端"),("后端","服务端"),("前端","Web"),
                    ("运维","系统管理"),("后端","后台"),("服务端","后台")]
        variants = [p.target.replace(a,b) for a,b in synonyms if a in p.target]
        plan = state["plan"][:]
        status = "approval" if rows else "empty"
        options = []
        if not rows and state["round"] < max_rounds:
            alternate = next((q for q in variants if q not in plan),None)
            if alternate:
                options = [q for q in variants if q not in plan]
                plan.append(alternate)
                status = "search"
        return {**state, "options":options, "pool":[], "rows":rows, "plan":plan, "status":status}

    g = StateGraph(dict)
    nodes = {"profile":profile,"search":search_jobs,"evaluate":review}
    def route(state):
        return state["status"] if state["status"] in nodes else END
    for name,fn in nodes.items():
        g.add_node(name,tracked(name,fn))
        g.add_conditional_edges(name,route)
    g.add_conditional_edges(START,route)
    return g.compile()


def initial(text):
    return {"input":text,"status":"profile"}
