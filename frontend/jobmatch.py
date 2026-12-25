"""从项目根目录运行 streamlit run frontend/jobmatch.py。"""
import secrets
import sys
from pathlib import Path

import requests
import streamlit as st

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.resume import read_resume

st.set_page_config(page_title="岗位匹配",layout="centered")
st.title("岗位匹配")
st.caption("本机处理简历 · 按岗位来源核对推荐依据 · 审批后保存")
state = st.session_state
state.setdefault("session_code",secrets.token_urlsafe(32))


def api(method,path,payload=None):
    try:
        r = requests.request(method,"http://127.0.0.1:8011"+path,json=payload,
                             headers={"X-Session":state.session_code},timeout=120)
        if r.status_code >= 400:
            st.error("请求失败，请核对任务和输入或检查本地服务。")
            st.stop()
        return r.content if path.endswith("/report") else r.json()
    except requests.RequestException:
        st.error("无法连接本地推荐服务，请检查 8011 端口。")
        st.stop()


def resume(action,**params):
    state.current = api("POST","/recommendations/"+task+"/resume",
                        dict(action=action,version=obj["version"],**params))
    st.rerun()


with st.sidebar:
    st.header("恢复任务")
    st.caption("恢复需要原会话码和任务编号。请私下保存，勿分享。")
    code = st.text_input("本地会话码",type="password",key="session_code")
    key = st.text_input("任务编号",max_chars=32)
    if st.button("恢复",disabled=len(key)!=32 or not key.isalnum()):
        state.current = api("POST","/recommendations/"+key+"/recover")
        st.rerun()

with st.form("new"):
    text = st.text_area("技能和求职条件",placeholder="熟悉 Linux，杭州 C++ 后端实习，日薪至少200元")
    city = st.text_input("限定城市（可选，以此栏为准）")
    allow_model = st.checkbox("允许本任务将简历文本、求职需求及匹配摘要发给 DeepSeek（可能计费，请先自行脱敏）")
    file = st.file_uploader("可选简历",type=["pdf","docx","txt"])
    if st.form_submit_button("查找岗位",type="primary"):
        try:
            value = read_resume(text,file.name,file.getvalue()) if file else read_resume(text)
            if city.strip():
                value += "\n城市："+city.strip()
            state.current = api("POST","/recommendations",{"text":value,"allow_model":allow_model})
        except ValueError as exc:
            st.error(str(exc))
if "current" not in state:
    st.stop()
obj = state.current
task = obj["id"]
st.code(task)
if obj.get("model_warning"):
    st.warning(obj["model_warning"])
if obj.get("calls"):
    calls = obj["calls"]
    if any(c["result"]!="ok" for c in calls):
        st.warning("部分模型调用失败或结果不合法，相关步骤使用本地规则。")
    with st.expander(f"模型调用记录 · {len(calls)} 次"):
        st.table(calls)
status = obj["status"]
if st.button("查看执行轨迹"):
    history = api("GET","/recommendations/"+task+"/history")
    st.caption(f"检索 {history['tool_reads']} 次 · 保存 {history['saves']} 次 · 已知 Token {history['tokens']} · 缺少用量 {history['missing_usage']} 次")
    st.table(history["nodes"])
    if history["audit"]:
        st.table(history["audit"])
if "profile" in obj:
    p = obj["profile"]
    st.caption(f"检索轮次 {obj['round']} · {p['target']} · {p['city'] or '不限城市'} · {p['kind']} · 日薪下限 {p['daily'] or '不限'}")
if status == "clarify":
    st.warning("请补充"+"、".join({"target":"求职方向","kind":"实习或全职"}[k] for k in obj["missing"]))
if status == "empty":
    if obj.get("unverified_type"):
        st.caption(f"全库另有 {obj['unverified_type']} 个未明确岗位类型的候选，未纳入推荐。")
    st.info("没有符合条件的岗位。可修改条件后重新检索。")
if status == "cancelled":
    st.info("任务已取消。")
selected = []
for row in obj.get("rows",[]):
    j = row["job"]
    with st.container(border=True):
        st.subheader(j["title"])
        st.write(j["company"],j["city"],j["kind"] or "类型待核实")
        st.write(f"匹配评分 {row['score']}/100 · 日薪 {j['daily'] or '待确认'}")
        st.write(row["advice"])
        if row.get("suggestion"):
            st.text("模型建议："+row["suggestion"])
        st.caption("匹配依据："+"、".join(row["evidence"]))
        source = {"title":"岗位标题", "summary":"公告摘要", "provided":"导入字段"}.get(
            j.get("kind_source"), "待核验")
        st.caption(f"类型依据：{source} · 公告正文第 {j['line']} 行")
        if j.get("field_lines"):
            refs = [f"{'日薪' if key == 'daily' else key} 第 {line} 行"
                    for key, line in j["field_lines"].items()]
            st.caption("字段依据："+"、".join(refs))
        st.link_button("核对招聘原文",j["source"])
        if status=="approval" and st.checkbox("加入清单",key=task+str(obj["version"])+j["job_id"]):
            selected.append(j["job_id"])
if status=="approval":
    export = st.checkbox("同时允许下载 Markdown 报告")
    st.caption("报告包含岗位、公司、地点、评分与来源。")
    st.json({"岗位编号":selected,"允许导出":export})
    if st.button("批准保存",disabled=not selected,type="primary"):
        resume("approve",selected=selected,export=export)
if status in ("clarify","approval","empty"):
    feedback = st.text_input("补充或修改条件",key=task+str(obj["version"]))
    if st.button("更新条件并检索",disabled=not feedback.strip()):
        resume("change",feedback=feedback)
    if st.button("取消任务"):
        resume("cancel")
if status=="saved":
    st.success("求职清单已保存")
    if obj["export"]:
        st.download_button("下载报告",api("GET","/job-lists/"+task+"/report"),"jobs.md")
