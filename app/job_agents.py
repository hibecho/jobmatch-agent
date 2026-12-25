"""模型只提供有边界的建议。审批、写操作和分数均由程序控制。"""
import re
from pydantic import Field

from app.job_model import Contract
from app.profile_jobs import TECH


class Portrait(Contract):
    target: str = Field(max_length=60)
    skills: list[str] = Field(max_length=30)
    projects: list[str] = Field(max_length=30)


def enrich(model, text, p):
    data = model.ask("profile","提取原文中的目标岗位短语、已掌握技术、项目技术；不能将意向当能力，缺失用空串或空列表",text,Portrait)
    if not p.target and data.target and data.target in text:
        p.target = data.target
    for key,marker in [("skills","具备|熟悉|掌握|技能|擅长|精通"),("projects","项目|开发经历")]:
        for word in getattr(data,key):
            if not re.fullmatch(TECH,word,re.I):
                continue
            clauses = re.split(r"[\n，,。；;]",text)
            if any(re.search(marker,c) and not re.search("不熟|不懂|没有|未掌握|希望|想找|要求",c)
                   and word in re.findall(TECH,c,re.I) for c in clauses):
                if word not in getattr(p,key):
                    getattr(p,key).append(word)
    return p

class Strategy(Contract):
    choice: int = Field(ge=0)


def choose(model, p, options, history):
    result = model.ask("search","选出最符合用户目标的未尝试检索词。返回从零开始的选项序号。",
                       {"target":p.target,"skills":p.skills,"options":options,"tried":history},Strategy)
    if result.choice >= len(options):
        model.events[-1]["result"] = "invalid_strategy"
        return options[0]
    return options[result.choice]

class Hint(Contract):
    job_id: str
    suggestion: str = Field(min_length=1,max_length=180)


class Review(Contract):
    ranked: list[Hint] = Field(max_length=10)


def advise(model, rows):
    items = [{"id":r["job"]["job_id"],"title":r["job"]["title"],"score":r["score"],
              "matched":r["evidence"],"unknown":r["pending"]} for r in rows]
    review = model.ask("evaluate","在同分岗位内排序，逐岗位给出核验或面试建议，不能新增岗位或断言未知技能。",items,Review)
    lookup = {r["job"]["job_id"]:r for r in rows}
    order = {}
    for hint in review.ranked:
        if hint.job_id not in lookup or hint.job_id in order:
            model.events[-1]["result"] = "invalid_rank"
            return rows
        order[hint.job_id] = len(order)
    for hint in review.ranked:
        lookup[hint.job_id]["suggestion"] = hint.suggestion
    return sorted(rows,key=lambda r:(-r["score"],order.get(r["job"]["job_id"],len(rows))))
