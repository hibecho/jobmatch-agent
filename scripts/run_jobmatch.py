"""Run from the project root with python -m scripts.run_jobmatch."""
import argparse
import os
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description="本机岗位推荐服务")
    parser.add_argument("--database",type=Path)
    parser.add_argument("--hybrid",action="store_true")
    parser.add_argument("--embedding",choices=["small","base","m3"])
    parser.add_argument("--model",action="store_true")
    parser.add_argument("--daily",action="store_true",help="随推荐服务启动每日采集")
    parser.add_argument("--config",type=Path,default=Path("config/crawler.json"))
    args = parser.parse_args()
    if args.embedding:
        os.environ["JOBMATCH_MODEL"] = args.embedding
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["ANONYMIZED_TELEMETRY"] = "False"
    os.environ["JOBMATCH_MODE"] = "hybrid" if args.hybrid else "keyword"
    os.environ["JOBMATCH_LLM"] = "1" if args.model else "0"
    if args.daily:
        import json
        from app.jobs import Catalog
        config = json.loads(args.config.read_text(encoding="utf-8-sig"))
        jobs = Path(config["database"])
        if args.database and jobs.resolve()!=args.database.resolve():
            parser.error("采集与推荐须使用同一数据库")
        jobs.parent.mkdir(exist_ok=True,parents=True)
        Catalog(jobs).db.close()
        args.database = jobs
    db = args.database or Path("storage/demo.db")
    if args.database is not None and not db.is_file():
        parser.error("请先导入指定数据库")
    if not db.exists():
        from app.jobs import Catalog, load
        db.parent.mkdir(parents=True,exist_ok=True)
        db.touch(exist_ok=False)
        catalog = Catalog(db)
        try:
            load("evaluation/sample_jobs.json",catalog)
        finally:
            catalog.db.close()
    os.environ["JOBMATCH_DB"] = str(db)
    import uvicorn
    if args.daily:
        import threading
        from scripts.schedule_jobs import serve
        stop = threading.Event()
        worker = threading.Thread(target=serve,args=(args.config.resolve(),stop),daemon=False)
        worker.start()
    try:
        uvicorn.run("app.job_api:local",factory=True,host="127.0.0.1",port=8011)
    finally:
        if args.daily:
            stop.set()
            worker.join()


if __name__ == "__main__":
    main()
