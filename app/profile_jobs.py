"""可离线复算的保守解析。优先使用用户明确补充的条件。"""
import re

from pydantic import BaseModel, Field

TECH = r"(?<![a-zA-Z])(?:C\+\+|C#|JavaScript|Java|Python|Go|Linux|MySQL|Redis|Docker|Rust|SQL|Git|React|Vue|epoll)(?![a-zA-Z])"


class Profile(BaseModel):
    target: str = ""
    kind: str = ""
    city: str = ""
    daily: int | None = Field(None,ge=0)
    skills: list[str] = []
    projects: list[str] = []
    preferences: list[str] = []
    excludes: list[str] = []

    def missing(self):
        return [k for k in ("target", "kind") if not getattr(self,k)]


def analyze(text, previous=None):
    fields = previous.model_dump() if previous else Profile().model_dump()
    for clause in re.split(r"[\n。；，,]",text):
        clause = clause.strip()
        if not clause:
            continue
        if clause.startswith(("城市：","城市:")):
            fields["city"] = clause[3:].strip()
            continue
        if re.match(r"项目[：:]|项目经历[：:]",clause):
            fields["projects"] = sorted(set(fields["projects"] + re.findall(TECH,clause,re.I)))
            continue
        if re.match(r"不考虑|排除|不要",clause):
            fields["excludes"].append(clause[3:] if clause.startswith("不考虑") else clause[2:])
            continue
        if re.match(r"熟悉|掌握|精通|会|技能|擅长",clause):
            fields["skills"] = sorted(set(fields["skills"] + re.findall(TECH,clause,re.I)))
            continue
        if clause.startswith(("偏好","优先")):
            fields["preferences"].append(clause[2:])
            continue
        for key, pattern in (("city",r"杭州|北京|上海|深圳|广州|宁波|南京|苏州|成都|武汉|天津|重庆|西安|长沙|合肥|厦门"),
                             ("kind",r"实习|全职|兼职|正式")):
            matches = re.findall(pattern,clause)
            if matches:
                if len(set(matches)) > 1:
                    raise ValueError("当前请指定一个城市和一种岗位类型")
                fields[key] = matches[-1].replace("正式","全职")
        salary = re.search(r"(?:日薪\s*(?:不低于|至少|>=|≥)?\s*(\d+)|(\d+)\s*元/天)",clause)
        if salary:
            fields["daily"] = int(salary[1] or salary[2])
        terms = re.findall(TECH+r"|后端|前端|服务端|运维|测试|算法|产品经理|数据分析|网络开发",clause,re.I)
        if terms:
            fields["target"] = " ".join(terms)
    return Profile(**fields)
