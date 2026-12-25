"""从项目根目录运行 python -m scripts.crawl_jobs。网络失败只记录类型，不记录响应正文。"""
import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import sys

from app.job_feeds import fetch
from app.jobs import Catalog
from app.job_update import merge, log, stamp


def run(config, source=None, keyword="", city="", check_status=False, skip_index=False):
    cfg = json.loads(Path(config).read_text(encoding="utf-8-sig"))
    entries = cfg["sources"]
    names = [s["name"] for s in entries]
    if len(names)!=len(set(names)) or not all(re.fullmatch(r"[\w.-]{1,64}",s) for s in names):
        raise ValueError("来源名无效或重复")
    selected = [s for s in entries if s.get("enabled") is True and (not source or source==s["name"])]
    if not selected:
        raise ValueError("来源不存在或未启用")
    dbpath = Path(cfg["database"])
    dbpath.parent.mkdir(parents=True,exist_ok=True)
    results = {}
    # 独立的 SQLite 写锁阻止手动刷新和定时采集互相覆盖，不阻塞推荐读取。
    with closing(sqlite3.connect(str(dbpath)+".refresh.db",timeout=.2)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        catalog = Catalog(dbpath)
        with closing(catalog.db) as db:
            for entry in selected:
                name = entry["name"]
                started = stamp()
                if not source and entry.get("optional") and not Path(entry["path"]).exists():
                    results[name] = {"outcome":"skipped"}
                    continue
                try:
                    rows = fetch(entry)
                    if keyword or city:
                        rows = [r for r in rows if r["status"]=="CLOSED" or
                                (keyword.casefold() in r["title"].casefold() and city in r["city"])]
                    legacy = entry.get("legacy") and entry["type"]=="export" and bool(entry.get("path"))
                    stats = merge(catalog,name,rows,legacy=legacy,start=started,
                                  complete=entry.get("complete_snapshot") is True and not (keyword or city))
                    results[name] = dict(outcome="ok",**stats)
                except (ValueError,TypeError,KeyError,OSError,sqlite3.Error) as exc:
                    reason = type(exc).__name__
                    if isinstance(exc,ValueError) and re.fullmatch(r"来源配置、连接或响应异常：[A-Za-z]+",str(exc)):
                        reason = str(exc).split("：")[1]
                    with db:
                        log(db,name,started,"error",{},reason)
                    results[name] = dict(outcome="error",error=reason)
            if check_status:
                from app.job_update import ZONE
                from datetime import datetime
                cutoff = datetime.now(ZONE).date().isoformat()
                with db:
                    count = db.execute("""UPDATE job_meta SET status='EXPIRED',updated_at=?
                       WHERE status='ACTIVE' AND id IN (SELECT id FROM jobs WHERE deadline < ?)""",
                       (stamp(),cutoff)).rowcount
                results["expiry"] = dict(outcome="ok",expired=count)
        if cfg.get("sync_vectors",True) and not skip_index:
            started=stamp()
            try:
                from scripts.rebuild_job_index import sync
                results["index"] = dict(outcome="ok",**sync(dbpath))
            except Exception as exc:
                reason=type(exc).__name__
                results["index"] = dict(outcome="error",error=reason)
                with closing(sqlite3.connect(dbpath)) as conn,conn:
                    log(conn,"index",started,"error",{},reason)
    return results


def main():
    p=argparse.ArgumentParser(description="增量更新岗位；不会整表替换")
    p.add_argument("--config",default="config/crawler.json")
    p.add_argument("--source")
    p.add_argument("--keyword",default="")
    p.add_argument("--city",default="")
    p.add_argument("--check-status",action="store_true")
    p.add_argument("--skip-index",action="store_true")
    p.add_argument("--incremental",action="store_true",help="默认行为")
    options=vars(p.parse_args())
    options.pop("incremental")
    try:
        result = run(**options)
    except (OSError, ValueError, TypeError, KeyError,sqlite3.Error) as exc:
        print("请检查配置、来源启用状态及更新锁",type(exc).__name__,file=sys.stderr)
        return 2
    print(json.dumps(result,ensure_ascii=False))
    return int(any(r["outcome"]=="error" for r in result.values()))


if __name__ == "__main__":
    sys.exit(main())
