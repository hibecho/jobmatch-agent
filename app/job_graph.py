"""每个节点产生 JSON 状态，外部执行器负责持久化与人工操作。"""
from langgraph.graph import StateGraph, START, END

from app.jobs import Job
from app.profile_jobs import Profile, analyze
from app.ranking import retrieve
from app.match_score import evaluate


def workflow(search, mode="hybrid", max_rounds=3):
    if not 1 <= max_rounds <= 3:
        raise ValueError("检索轮数应为 1 到 3")

    def profile(state):
        p = analyze(state["input"], Profile(**state.get("profile",{})))
        return {**state, "input":"", "profile":p.model_dump(), "missing":p.missing(),
                "status":"clarify" if p.missing() else "search", "round":0,
                "rows":[], "plan":[p.target]}

    def search_jobs(state):
        p = Profile(**state["profile"])
        q = state["plan"][-1]
        jobs = retrieve(search,p,q,mode)
        unknown = search.catalog.db.execute(
            "SELECT COUNT(*) FROM jobs WHERE kind='' AND (deadline IS NULL OR deadline>=date('now','localtime'))"
        ).fetchone()[0]
        return {**state,"unverified_type":unknown,"query":q,"round":state["round"]+1,
                "pool":[j.model_dump(mode="json") for j in jobs],"status":"evaluate"}

    def review(state):
        p = Profile(**state["profile"])
        rows = evaluate([Job(**j) for j in state["pool"]],p,state["query"])
        synonyms = [("服务端","后端"),("后端","服务端"),("前端","Web"),
                    ("运维","系统管理"),("后端","后台"),("服务端","后台")]
        variants = [p.target.replace(a,b) for a,b in synonyms if a in p.target]
        plan = state["plan"][:]
        status = "approval" if rows else "empty"
        if not rows and state["round"] < max_rounds:
            alternate = next((q for q in variants if q not in plan),None)
            if alternate:
                plan.append(alternate)
                status = "search"
        return {**state, "pool":[], "rows":rows, "plan":plan, "status":status}

    g = StateGraph(dict)
    nodes = {"profile":profile,"search":search_jobs,"evaluate":review}
    def route(state):
        return state["status"] if state["status"] in nodes else END
    for name,fn in nodes.items():
        g.add_node(name,fn)
        g.add_conditional_edges(name,route)
    g.add_conditional_edges(START,route)
    return g.compile()


def initial(text):
    return {"input":text,"status":"profile"}
