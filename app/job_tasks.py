"""独立于问答知识库的任务存储。每次请求使用独立 SQLite 连接。"""
import json
import sqlite3
from time import perf_counter
from uuid import uuid4

from app.job_graph import initial


class Tasks:
    def __init__(self, path, graph):
        self.db = sqlite3.connect(path,timeout=10)
        self.graph = graph
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS tasks(
                id TEXT PRIMARY KEY, owner TEXT NOT NULL, version INTEGER, state TEXT);
            CREATE TABLE IF NOT EXISTS trace(
                task TEXT, version INTEGER, node TEXT, ms INTEGER, status TEXT,
                PRIMARY KEY(task,version));
        """)

    def create(self,owner,text):
        if not owner:
            raise ValueError("缺少身份")
        task = uuid4().hex
        state = initial(text)
        # 初始简历只在内存中使用，首个检查点保存结构化画像。
        return self.run(owner,task,0,state)

    def get(self,owner,task):
        row = self.db.execute("SELECT version,state FROM tasks WHERE id=? AND owner=?",
                              (task,owner)).fetchone()
        if not row:
            raise LookupError("任务不存在")
        return {"id":task,"version":row[0],**json.loads(row[1])}

    def checkpoint(self,owner,task,version,state,node,ms=0):
        data = json.dumps(state,ensure_ascii=False)
        if version == 0:
            self.db.execute("INSERT INTO tasks VALUES(?,?,1,?)",(task,owner,data))
        else:
            changed = self.db.execute("""UPDATE tasks SET version=version+1,state=?
                WHERE id=? AND owner=? AND version=?""",(data,task,owner,version))
            if not changed.rowcount:
                raise ValueError("任务已更新，请刷新")
        self.db.execute("INSERT INTO trace VALUES(?,?,?,?,?)",
                        (task,version+1,node,ms,state["status"]))

    def run(self,owner,task,version,state):
        if state["status"] not in {"profile","search","evaluate"}:
            return self.get(owner,task)
        start = perf_counter()
        node = state["status"]
        for update in self.graph.stream(state,stream_mode="updates"):
            new = update[node]
            with self.db:
                self.checkpoint(owner,task,version,new,node,round((perf_counter()-start)*1000))
            version += 1
            node = new["status"]
            start = perf_counter()
        return self.get(owner,task)

    def recover(self,owner,task):
        state = self.get(owner,task)
        state.pop("id")
        return self.run(owner,task,state.pop("version"),state)

    def decide(self,owner,task,version,action,selected=(),feedback="",export=False):
        current = self.get(owner,task)
        status = current["status"]
        chosen = sorted(set(selected))
        if status == "saved" and action == "approve" and current["ids"] == chosen and current["export"] == export and current["version"] == version+1:
            return current
        if current["version"] != version or status not in {"approval","clarify","empty"}:
            raise ValueError("任务已更新，请刷新")
        if action == "change":
            if not feedback.strip():
                raise ValueError("请填写修改要求")
            from app.profile_jobs import analyze, Profile
            p = analyze(feedback,Profile(**current["profile"]))
            state = dict(initial(""),profile=p.model_dump())
            with self.db:
                self.checkpoint(owner,task,version,state,"change")
            return self.run(owner,task,version+1,state)
        if action == "cancel":
            state = {"status":"cancelled"}
        elif action == "approve" and status == "approval":
            candidates = {r["job"]["job_id"]:r for r in current["rows"]}
            if not chosen or set(chosen)-candidates.keys():
                raise ValueError("请选择推荐范围内的岗位")
            state = dict(status="saved", ids=chosen, export=export,
                         rows=[candidates[k] for k in chosen])
        else:
            raise ValueError("当前操作不可用")
        # 任务的终态即不可变清单，主键限制每个任务只有一份。
        with self.db:
            self.checkpoint(owner,task,version,state,action)
        return self.get(owner,task)

    def report(self,owner,task):
        saved = self.get(owner,task)
        if saved["status"] != "saved" or not saved["export"]:
            raise ValueError("未批准导出")
        import html
        lines = ["# 我的求职清单",""]
        for row in saved["rows"]:
            job = row["job"]
            title,company,city = [html.escape(job[k]).replace("\n"," ") for k in ("title","company","city")]
            lines.extend([f"## {title}", "", f"{company} · {city} · {row['score']}/100",
                          "", f"来源 <{job['source']}>", ""])
        return "\n".join(lines).encode("utf-8")
