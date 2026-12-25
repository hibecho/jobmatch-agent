"""按完整快照导入，无法确认的资料不自动补全。"""
import hashlib
import json
import re
import sqlite3
from datetime import date
from pathlib import Path

from app.profile_jobs import TECH
from pydantic import BaseModel, Field, HttpUrl


class Job(BaseModel):
    job_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    company: str
    source: HttpUrl
    line: int = 1
    city: str = ""
    kind: str = ""
    kind_source: str = "provided"
    kind_evidence: str = ""
    daily: int | None = Field(None, ge=0)
    deadline: date | None = None
    skills: list[str] = []
    bonus: list[str] = []
    project_requirements: list[str] = []
    field_lines: dict[str, int] = {}
    description: str = ""
    published: str = ""

    def text(self):
        return " ".join([self.title, self.description, *self.skills, *self.bonus])


def resolve_kind(title, ad):
    """只采信明确的岗位类型。实习经历、校招和签约流程不构成岗位类型。"""
    fields = ad.get("job_summary_fields") or []
    summary = fields[2].strip() if len(fields) > 2 and isinstance(fields[2], str) else ""
    kinds = set(re.split(r"[,，、/|]\s*", summary))
    if not kinds <= {"全职", "实习", "兼职"}:
        kinds = set()
    labels = set(re.findall(r"全职|实习|兼职", title))
    if len(labels) > 1:
        return "", "mixed", title
    if labels:
        label = next(iter(labels))
        if kinds and label not in kinds:
            return "", "conflict", f"{title} / {summary}"
        return label, "title", title
    if len(kinds) != 1:
        return ("", "mixed", summary) if kinds else ("", "unknown", "")
    label = next(iter(kinds))
    context = ad.get("title", "") + "\n" + ad["body"]
    signals = {"实习": r"实习生专项|实习岗|实习生招聘|招聘实习生|在校生实习|实习生计划",
               "全职": r"全职岗|全职招聘|正式岗",
               "兼职": r"兼职岗|兼职招聘|职位类别[:：]\s*兼职"}
    for other, pattern in signals.items():
        if other != label and (m := re.search(pattern, context)):
            return "", "conflict", f"{summary} / {m[0]}"
    return label, "summary", summary


def _titles(ad):
    source = ad["source_url"]
    deadline = ad.get("deadline_as_published") or ""
    end = date.fromisoformat(deadline) if re.fullmatch(r"\d{4}-\d\d-\d\d", deadline) else None
    for line, raw in enumerate(ad["body"].splitlines(), 1):
        part = re.sub(r"^.{0,14}(?:岗位名称|招聘岗位|类|岗位)\s*[:：]", "", raw.strip())
        if re.search(r"负责|参与|协助|熟悉|掌握|工作职责|能够|完成|经验者|至少|工作内容", part):
            continue
        for title in re.split(r"[、|｜，,；;]", part):
            title = re.sub(r"^[●•\s]+", "", title).strip()
            title = re.sub(r"^\d+[.．、]\s*", "", title)
            if not re.fullmatch(r"[\w+#（）()/ .-]{1,24}(?:工程师|开发|设计师|分析师|产品经理|实习生)(?:实习生|[（(][\w+#/ .-]+[）)])?", title):
                continue
            if re.search(r"招聘|负责|熟悉|包括|要求|成为|从事|协助|参与|能够|掌握|完成|具有|具备|经验|成长为|推进|启动|运用|实习经历|的|等|^[-.]",title):
                continue
            title = title.removeprefix("作为")
            if re.search(r"^做过|^有模型|^专注|进行|^跟进|在校|毕业生|^作为", title):
                continue
            if title in {"功能开发","代码开发","一体开发","项目开发","技术开发"}:
                continue
            city = (ad.get("work_location") or "").strip()
            key = f"{source}|{title.casefold()}|{city}"
            kind, origin, evidence = resolve_kind(title, ad)
            yield Job(job_id=hashlib.sha256(key.encode()).hexdigest()[:24],
                      company=ad["company"], source=source, title=title, city=city,
                      kind=kind, kind_source=origin, kind_evidence=evidence, deadline=end,
                      line=line, description=raw[:500], published=ad.get("published_date",""))


def extract_fields(job, lines, stop):
    """只读取紧随单个标题的短区段。分档薪资和可选技能不推断为硬要求。"""
    rates = []
    bonus_section = False
    for index in range(job.line, min(stop, job.line+24)):
        text = lines[index].strip()
        if re.search(r"(?:工程师|实习生|分析师|经理|研发岗)\s*[(（]|^(?:岗位|职位)[一二三四五六七八九\d]",text):
            break
        if re.fullmatch(r"【[^】]*(?:优先|加分)[^】]*】|(?:加分项|优先条件)[:：]?",text):
            bonus_section = True
            continue
        if re.fullmatch(r"【?(?:岗位要求|任职要求|任职资格|必备技能)[:：]?】?",text):
            bonus_section = False
        if re.search(r"投递方式|福利待遇|联系方式|岗位名称|招聘岗位|职位名称", text):
            break
        if re.search(r"元\s*[/／每]\s*[天日]|日薪", text):
            rate = re.fullmatch(
                r"(?:[·•●-]|\d+[.、])?\s*(?:(?:实习薪资|日薪|薪资)[:：]?\s*)?"
                r"(\d{2,4})(?:\s*[-~至—]\s*(\d{2,4}))?\s*元(?:\s*[/／每]\s*[天日])?[。；]?",text)
            if rate and (not rate[2] or int(rate[2])>=int(rate[1])):
                rates.append((int(rate[1]),index+1))
            else:
                rates.append(None)
        for clause in re.split(r"[；;。]", text):
            if re.search(r"无需|不限|不要求|或者|任选|之一|或|至少一种|不强制",clause):
                continue
            extra = bonus_section or re.search(r"优先|加分",clause)
            if not extra and not re.search(r"掌握|熟悉|精通|必备|熟练使用|技能要求",clause):
                continue
            for term in re.findall(TECH,clause,re.I):
                if term.casefold() in {s.casefold() for s in job.skills+job.bonus}:
                    continue
                (job.bonus if extra else job.skills).append(term)
                job.field_lines[term] = index+1
    if len(rates)==1 and rates[0]:
        job.daily, job.field_lines["daily"] = rates[0]


def split_ad(ad):
    from collections import Counter
    lines = ad["body"].splitlines()
    jobs = list(_titles(ad))
    counts = Counter(j.line for j in jobs)
    for i, job in enumerate(jobs):
        stop = jobs[i+1].line-1 if i+1 < len(jobs) else len(lines)
        if counts[job.line] == 1:
            extract_fields(job, lines, stop)
        yield job


class Catalog:
    def __init__(self, path):
        self.db = sqlite3.connect(path,timeout=15)
        self.db.execute("""CREATE TABLE IF NOT EXISTS jobs(
            id TEXT PRIMARY KEY, city TEXT, kind TEXT, daily INTEGER,
            deadline TEXT, payload TEXT NOT NULL)""")

        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS job_meta(
                id TEXT PRIMARY KEY,source TEXT,source_job_id TEXT,status TEXT,
                last_checked TEXT,last_seen TEXT,updated_at TEXT,content_hash TEXT,group_key TEXT,
                UNIQUE(source,source_job_id));
            CREATE TABLE IF NOT EXISTS job_absent(id TEXT PRIMARY KEY,misses INTEGER);
            CREATE TABLE IF NOT EXISTS crawl_runs(
                id INTEGER PRIMARY KEY,source TEXT,started_at TEXT,finished_at TEXT,
                outcome TEXT,added INTEGER,changed INTEGER,unchanged INTEGER,closed INTEGER,error TEXT);
        """)

    def replace(self, jobs):
        rows = {j.job_id: j for j in jobs}
        if not rows:
            raise ValueError("空快照，保留原岗位")
        with self.db:
            self.db.execute("DELETE FROM job_absent")
            self.db.execute("DELETE FROM job_meta")
            self.db.execute("DELETE FROM jobs")
            self.db.executemany("INSERT INTO jobs VALUES(?,?,?,?,?,?)", [
                (j.job_id,j.city,j.kind,j.daily,j.deadline.isoformat() if j.deadline else None,
                 j.model_dump_json()) for j in rows.values()])
        return len(rows)

    def eligible(self, city="", kind="", daily=None, today=None):
        rows = self.db.execute("""SELECT j.payload FROM jobs j LEFT JOIN job_meta m ON m.id=j.id
            WHERE COALESCE(m.status,'ACTIVE')='ACTIVE' AND (deadline IS NULL OR deadline >= ?)
            AND (?='' OR instr(city,?)>0) AND (?='' OR kind=?)
            AND (? IS NULL OR daily>=?) ORDER BY j.id""",
            [(today or date.today()).isoformat(),city,city,kind,kind,daily,daily])
        return [Job.model_validate_json(row[0]) for row in rows]


def load(path, db):
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    jobs, pending = [], []
    for item in data:
        group = list(split_ad(item)) if "body" in item else [Job.model_validate(item)]
        jobs.extend(group)
        if not group:
            pending.append(item["source_url"])
    return db.replace(jobs), pending


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("snapshot")
    parser.add_argument("database")
    args = parser.parse_args()
    count, pending = load(args.snapshot, Catalog(args.database))
    print(f"导入 {count} 个岗位，{len(pending)} 份公告待核验")
