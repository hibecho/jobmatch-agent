"""python -m scripts.rebuild_job_index --database storage/jobs.db"""
import argparse
import json
import os
from pathlib import Path

from app.job_encoder import make_encoder
from app.job_search import Search
from app.jobs import Catalog


def sync(database):
    """逐批预热在招文本，服务端从共用 SQLite 缓存加载到进程内 Chroma。"""
    if not Path(database).is_file():
        raise FileNotFoundError("请先创建岗位数据库")
    os.environ.setdefault("ANONYMIZED_TELEMETRY","False")
    os.environ.setdefault("HF_HUB_OFFLINE","1")
    import chromadb
    db = Catalog(database)
    try:
        search = Search(db,make_encoder(),chromadb.EphemeralClient())
        return search.index(db.eligible(),prune=True)[2]
    finally:
        db.db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--database",default="storage/jobs.db")
    print(json.dumps(sync(parser.parse_args().database),ensure_ascii=False))
