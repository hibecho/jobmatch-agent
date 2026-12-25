"""显式调用时才向 DeepSeek 发送选定公告。输出待复核快照，不替换生产数据库。"""
import argparse
import hashlib
import json
from pathlib import Path
from datetime import date

from pydantic import Field

from app.job_model import Contract, DeepSeek
from app.jobs import Job, resolve_kind, extract_fields


class Opening(Contract):
    title: str = Field(min_length=2,max_length=70)
    line: int = Field(ge=1)
    end: int = Field(ge=1)
    projects: list[str] = Field(default_factory=list,max_length=5)


class Batch(Contract):
    roles: list[Opening] = Field(max_length=30)


def extract(ad, model):
    lines = ad["body"].splitlines()
    if len(ad["body"]) > 14000:
        raise ValueError("单份公告过长，请按完整岗位分段")
    result = model.ask("extract","逐字提取具体职位标题、正文起止行，projects 为原文明确要求的项目技术词列表。没有则返回空数组",
                       list(enumerate_as_rows(lines)),Batch)
    jobs = {}
    roles = sorted(result.roles,key=lambda r:r.line)
    for i,r in enumerate(roles):
        if not r.line <= r.end <= len(lines) or r.title not in lines[r.line-1]:
            continue
        stop = min(r.end,roles[i+1].line-1 if i+1<len(roles) else r.end)
        city = (ad.get("work_location") or "").strip()
        key = f"{ad['source_url']}|{r.title.casefold()}|{city}"
        kind,origin,evidence = resolve_kind(r.title,ad)
        deadline = ad.get("deadline_as_published")
        try:
            end = date.fromisoformat(deadline or "")
        except ValueError:
            end = None
        job = Job(job_id=hashlib.sha256(key.encode()).hexdigest()[:24],company=ad["company"],
                  title=r.title,city=city,source=ad["source_url"],kind=kind,kind_source=origin,
                  kind_evidence=evidence,line=r.line,deadline=end,description=lines[r.line-1][:500])
        if sum(v.line==r.line for v in roles)==1:
            extract_fields(job,lines,stop)
            for word in dict.fromkeys(r.projects):
                for n in range(r.line,stop):
                    if 1<len(word)<=32 and word in lines[n] and "项目" in lines[n]:
                        job.project_requirements.append(word)
                        job.field_lines["项目:"+word] = n+1
                        break
        jobs[job.job_id] = job
    return list(jobs.values())


def enumerate_as_rows(lines):
    for n,line in enumerate(lines,1):
        yield {"line":n,"text":line}


if __name__=="__main__":
    parser = argparse.ArgumentParser(description="送审单份公开招聘公告，输出仅供人工复核")
    parser.add_argument("ad",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--allow-public-ad",action="store_true",required=True)
    args = parser.parse_args()
    model = DeepSeek.configured()
    rows = extract(json.loads(args.ad.read_text(encoding="utf-8-sig")),model)
    with args.output.open("x",encoding="utf8") as f:
        json.dump([j.model_dump(mode="json") for j in rows],f,ensure_ascii=False,indent=2)
    print(len(rows),model.events)
