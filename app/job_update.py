"""来源内按稳定 ID 更新。空结果、缺席、解析失败都不能视为撤岗。"""
import hashlib
import json
import sqlite3
from datetime import date, datetime, timezone, timedelta

from app.jobs import Job

ZONE = timezone(timedelta(hours=8))


def stamp():
    return datetime.now(ZONE).isoformat(timespec="seconds")


def digest(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def group_key(job):
    # 只合并企业、职位、城市、类型、要求、报酬和截止日都相同的跨平台记录。
    return digest([job.company.strip(),job.title.strip(),job.city,job.kind,job.description.strip(),
                   job.skills,job.bonus,job.project_requirements,job.daily,str(job.deadline)])


def log(db, source, start, outcome, counts, error=""):
    db.execute("""INSERT INTO crawl_runs(source,started_at,finished_at,outcome,
        added,changed,unchanged,closed,error) VALUES(?,?,?,?,?,?,?,?,?)""",
        (source,start,stamp(),outcome,counts.get("added",0),counts.get("changed",0),
         counts.get("unchanged",0),counts.get("closed",0),error))


def merge(catalog, source, records, *, legacy=False, start=None, complete=False):
    db = catalog.db
    start = start or stamp()
    now = stamp()
    stats = dict(added=0,changed=0,unchanged=0,closed=0)
    batch = {}
    for record in records:
        ext = str(record.get("source_job_id") or "").strip()
        status = record.get("status","UNKNOWN")
        if not ext or status not in ("ACTIVE","CLOSED","UNKNOWN","EXPIRED","PENDING"):
            raise ValueError("缺少稳定编号或状态非法")
        if record.get("deadline") and date.fromisoformat(str(record["deadline"])[:10]) < datetime.now(ZONE).date() and status=="ACTIVE":
            status="EXPIRED"
        key = ext if legacy else digest([source,ext])[:32]
        if status=="CLOSED" and not record.get("title"):
            batch[key] = (ext,status,None)
            continue
        job = Job.model_validate(dict(record,job_id=key,source=record["source_url"]))
        if not job.company.strip() or not job.title.strip():
            raise ValueError("岗位或公司为空")
        if job.source.username or job.source.password:
            raise ValueError("来源链接不能含凭据")
        batch[key] = (ext,status,job)
    with db:
        db.execute("BEGIN IMMEDIATE")
        for key,(ext,status,job) in batch.items():
            old = db.execute("""SELECT j.payload,m.status,m.source FROM jobs j
                LEFT JOIN job_meta m ON m.id=j.id WHERE j.id=?""",(key,)).fetchone()
            if old and old[2] and old[2]!=source:
                raise ValueError("来源编号冲突")
            if job is None:
                if not old:
                    continue
                job = Job.model_validate_json(old[0])
            payload = job.model_dump_json()
            previous = old[1] or "ACTIVE" if old else None
            changed = not old or previous!=status or Job.model_validate_json(old[0])!=job
            if status=="CLOSED" and previous!="CLOSED":
                stats["closed"]+=1
            if changed:
                stats["changed" if old else "added"]+=1
                db.execute("""INSERT INTO jobs VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                    city=excluded.city,kind=excluded.kind,daily=excluded.daily,
                    deadline=excluded.deadline,payload=excluded.payload""",
                    (key,job.city,job.kind,job.daily,str(job.deadline) if job.deadline else None,payload))
            else:
                stats["unchanged"]+=1
            db.execute("""INSERT INTO job_meta
                (id,source,source_job_id,status,last_checked,last_seen,updated_at,content_hash,group_key)
                VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                status=excluded.status,last_checked=excluded.last_checked,last_seen=excluded.last_seen,
                updated_at=CASE WHEN job_meta.content_hash!=excluded.content_hash THEN
                excluded.updated_at ELSE job_meta.updated_at END,content_hash=excluded.content_hash,
                group_key=excluded.group_key""",
                (key,source,ext,status,now,now,now,digest([payload,status]),group_key(job)))
        db.executemany("DELETE FROM job_absent WHERE id=?",[(key,) for key in batch])
        if complete and batch:
            absent = [(key,) for key, in db.execute(
                "SELECT id FROM job_meta WHERE source=? AND status='ACTIVE'",(source,)) if key not in batch]
            db.executemany("""INSERT INTO job_absent VALUES(?,1)
                ON CONFLICT(id) DO UPDATE SET misses=misses+1""",absent)
            stats["unverified"] = db.execute("""UPDATE job_meta SET status='UNKNOWN',updated_at=?
                WHERE source=? AND status='ACTIVE' AND id IN
                (SELECT id FROM job_absent WHERE misses>=2)""",(now,source)).rowcount
        log(db,source,start,"ok",stats)
    return stats
