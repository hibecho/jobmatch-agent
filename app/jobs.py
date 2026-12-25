"""按完整快照导入，无法确认的资料不自动补全。"""
import hashlib
import json
import re
import sqlite3
from datetime import date
from pathlib import Path

from pydantic import BaseModel, Field, HttpUrl


class Job(BaseModel):
    job_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    company: str
    source: HttpUrl
    line: int = 1
    city: str = ""
    kind: str = ""
    daily: int | None = Field(None, ge=0)
    deadline: date | None = None
    skills: list[str] = []
    bonus: list[str] = []
    description: str = ""
    published: str = ""

    def text(self):
        return " ".join([self.title, self.description, *self.skills, *self.bonus])


def split_ad(ad):
    source = ad["source_url"]
    deadline = ad.get("deadline_as_published") or ""
    end = date.fromisoformat(deadline) if re.fullmatch(r"\d{4}-\d\d-\d\d", deadline) else None
    for line, raw in enumerate(ad["body"].splitlines(), 1):
        part = re.sub(r"^.{0,14}(?:岗位名称|招聘岗位|类|岗位)\s*[:：]", "", raw.strip())
        for title in re.split(r"[、|｜，,；;]", part):
            title = re.sub(r"^[●•\s\d.、]+", "", title).strip()
            if not re.fullmatch(r"[\w+#（）()/ .-]{1,24}(?:工程师|开发|设计师|分析师|产品经理)(?:实习生|[（(][\w+#/ .-]+[）)])?", title):
                continue
            if re.search(r"招聘|负责|熟悉|包括|要求|成为|从事",title):
                continue
            city = (ad.get("work_location") or "").strip()
            key = f"{source}|{title.casefold()}|{city}"
            yield Job(job_id=hashlib.sha256(key.encode()).hexdigest()[:24],
                      company=ad["company"], source=source, title=title, city=city,
                      kind="实习" if "实习" in title else "", deadline=end,
                      line=line, description=raw[:500], published=ad.get("published_date",""))


class Catalog:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute("""CREATE TABLE IF NOT EXISTS jobs(
            id TEXT PRIMARY KEY, city TEXT, kind TEXT, daily INTEGER,
            deadline TEXT, payload TEXT NOT NULL)""")

    def replace(self, jobs):
        rows = {j.job_id: j for j in jobs}
        if not rows:
            raise ValueError("空快照，保留原岗位")
        with self.db:
            self.db.execute("DELETE FROM jobs")
            self.db.executemany("INSERT INTO jobs VALUES(?,?,?,?,?,?)", [
                (j.job_id,j.city,j.kind,j.daily,j.deadline.isoformat() if j.deadline else None,
                 j.model_dump_json()) for j in rows.values()])
        return len(rows)

    def eligible(self, city="", kind="", daily=None, today=None):
        rows = self.db.execute("""SELECT payload FROM jobs
            WHERE (deadline IS NULL OR deadline >= ?)
            AND (?='' OR instr(city,?)>0) AND (?='' OR kind=?)
            AND (? IS NULL OR daily>=?) ORDER BY id""",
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
