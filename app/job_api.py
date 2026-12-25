"""仅面向本机的推荐服务，独立启动，不加载问答系统的 .env。"""
import hashlib
import os
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Header, HTTPException, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.job_graph import workflow
from app.job_search import Search
from app.job_tasks import Tasks
from app.jobs import Catalog


class Request(BaseModel):
    text: str = Field(min_length=1,max_length=30000)


class Choice(BaseModel):
    version: int
    action: Literal["approve","change","cancel"]
    selected: list[str] = Field(default_factory=list,max_length=10)
    feedback: str = Field("",max_length=2000)
    export: bool = False


def create_api(path="storage/jobmatch.db",mode="hybrid"):
    api = FastAPI(title="JobMatch")
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True,exist_ok=True)
    encoder = client = None
    if mode != "keyword":
        import chromadb
        from types import SimpleNamespace
        from app.embedding import EmbeddingBackend
        encoder = EmbeddingBackend(SimpleNamespace(embedding_model_name="BAAI/bge-small-zh-v1.5",
                                   embedding_revision="7999e1d3359715c523056ef9478215996d62a620"))
        client = chromadb.EphemeralClient()

    def call(key,fn):
        if len(key) < 32:
            raise HTTPException(401,"缺少本地会话凭据")
        owner = hashlib.sha256(key.encode()).hexdigest()
        catalog = Catalog(path)
        tasks = Tasks(path,workflow(Search(catalog,encoder,client),mode))
        try:
            return fn(tasks,owner)
        except LookupError:
            raise HTTPException(404,"任务不存在") from None
        except ValueError as e:
            raise HTTPException(400,str(e)) from None
        finally:
            catalog.db.close()
            tasks.db.close()

    @api.post("/recommendations")
    def start(body:Request,x_session:str=Header()):
        return call(x_session,lambda t,o:t.create(o,body.text))

    @api.get("/recommendations/{task}")
    def get(task:str,x_session:str=Header()):
        return call(x_session,lambda t,o:t.get(o,task))

    @api.post("/recommendations/{task}/resume")
    def resume(task:str,body:Choice,x_session:str=Header()):
        return call(x_session,lambda t,o:t.decide(o,task,**body.model_dump()))

    @api.post("/recommendations/{task}/recover")
    def recover(task:str,x_session:str=Header()):
        return call(x_session,lambda t,o:t.recover(o,task))

    @api.get("/job-lists/{task}")
    def saved(task:str,x_session:str=Header()):
        obj = call(x_session,lambda t,o:t.get(o,task))
        if obj["status"] != "saved":
            raise HTTPException(404,"清单尚未生成")
        return obj

    @api.get("/job-lists/{task}/report")
    def download(task:str,x_session:str=Header()):
        data = call(x_session,lambda t,o:t.report(o,task))
        return Response(data,media_type="text/markdown",
                        headers={"Content-Disposition":"attachment; filename=jobs.md"})
    return api


def local():
    return create_api(os.getenv("JOBMATCH_DB","storage/jobmatch.db"),
                      os.getenv("JOBMATCH_MODE","hybrid"))
