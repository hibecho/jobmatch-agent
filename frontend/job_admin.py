"""独立管理端，仅监听 127.0.0.1。设置 JOBMATCH_ADMIN_TOKEN 后启动。"""
from contextlib import closing
from datetime import datetime
import hashlib
import hmac
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from zoneinfo import ZoneInfo

import streamlit as st


ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / os.getenv("JOBMATCH_CRAWLER_CONFIG","config/crawler.json")
ZONE = ZoneInfo("Asia/Shanghai")


def authorize():
    secret = os.environ.get("JOBMATCH_ADMIN_TOKEN","")
    if len(secret.strip()) < 16:
        st.warning("请在本地环境中配置至少 16 个字符的 JOBMATCH_ADMIN_TOKEN，并重新启动管理端。")
        st.stop()
    def digest(value):
        return hashlib.sha256(value.encode()).digest()
    if hmac.compare_digest(st.session_state.get("auth",b""),digest(secret)):
        if st.sidebar.button("退出管理"):
            del st.session_state.auth
            st.rerun()
        return
    with st.form("login",clear_on_submit=True):
        token = st.text_input("管理员凭据",type="password")
        if st.form_submit_button("登录"):
            if hmac.compare_digest(digest(token),digest(secret)):
                st.session_state.auth = digest(secret)
                st.rerun()
            st.error("凭据无效")
    st.stop()


def overview(path):
    counts, logs = {}, []
    if not path.is_file():
        return counts,logs
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "jobs" in tables:
            sql = """SELECT '历史导入', count(*) FROM jobs WHERE (deadline IS NULL OR deadline>=?)"""
            if "job_meta" in tables:
                sql = """SELECT COALESCE(m.source,'历史导入'), count(*) FROM jobs j
                         LEFT JOIN job_meta m ON m.id=j.id
                         WHERE COALESCE(m.status,'ACTIVE')='ACTIVE'
                         AND (j.deadline IS NULL OR j.deadline>=?) GROUP BY 1"""
            counts = dict(db.execute(sql,(datetime.now(ZONE).date().isoformat(),)))
        if "crawl_runs" in tables:
            for source,started,finished,outcome,added,changed,unchanged,closed,cause in db.execute(
                """SELECT source,started_at,finished_at,outcome,added,changed,unchanged,closed,
                   CASE WHEN outcome != 'error' THEN ''
                        WHEN error LIKE '%timeout%' OR error LIKE '%超时%' THEN '请求超时'
                        WHEN error LIKE '%403%' OR error LIKE '%401%' THEN '访问未获授权'
                        WHEN error LIKE '%429%' THEN '访问频率受限'
                        WHEN error LIKE '%network%' OR error LIKE '%connect%' OR error LIKE '%DNS%' THEN '网络连接失败'
                        WHEN error LIKE '%FileNotFound%' OR error LIKE '%不存在%' THEN '文件不存在'
                        WHEN error LIKE '%ValueError%' OR error LIKE '%ValidationError%' THEN '配置或字段校验失败'
                        WHEN error LIKE '%sqlite%' OR error LIKE '%OperationalError%' THEN '数据库异常'
                        ELSE '请检查数据来源及配置' END
                   FROM crawl_runs WHERE substr(finished_at,1,10)=?
                   OR rowid IN (SELECT rowid FROM crawl_runs ORDER BY started_at DESC,rowid DESC LIMIT 50)
                   ORDER BY started_at DESC,rowid DESC""",(datetime.now(ZONE).date().isoformat(),)):
                # 不读取 error 原文，避免第三方响应中含 URL 令牌或个人信息。
                logs.append(dict(来源=source,开始=started,结束=finished,失败分类=cause,
                                 结果={"ok":"成功","error":"失败"}.get(outcome,"未完成"),
                                 新增=added,修改=changed,未变=unchanged,关闭=closed))
    return counts,logs


def execute(module,*args):
    env = os.environ.copy()
    env.pop("JOBMATCH_ADMIN_TOKEN",None)
    try:
        with st.spinner("任务执行中，请勿重复提交"):
            result = subprocess.run([sys.executable,"-m",module,*args],cwd=ROOT,
                                    env=env,timeout=3600,stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL,
                                    creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        if result.returncode:
            st.error("任务未全部成功，请检查来源配置和最近更新记录。")
        else:
            st.success("任务执行完成。")
    except subprocess.TimeoutExpired:
        st.error("任务已超时，请检查本地更新记录。")
    except OSError:
        st.error("无法启动任务，请检查 Python 环境。")


def main():
    st.set_page_config(page_title="岗位数据管理",layout="wide")
    st.title("岗位数据管理")
    authorize()
    try:
        cfg = json.loads(CONFIG.read_text(encoding="utf-8-sig"))
        db = ROOT / cfg["database"]
        sources = [item["name"] for item in cfg["sources"] if item.get("enabled") is True]
        counts, logs = overview(db)
    except (OSError,ValueError,TypeError,AttributeError,KeyError,sqlite3.Error):
        st.error("读取失败，请检查本机采集配置、数据库和权限。")
        st.stop()
    st.caption("按上海时间统计。有效岗位排除已到期、下架及状态未明的记录。")
    options = ["全部已启用来源",*sources]
    source = st.selectbox("更新范围",options)
    params = ["--config",str(CONFIG)]
    if source in sources:
        params.extend(["--source",source])
    latest = {}
    for row in logs:
        latest.setdefault(row["来源"],row["结果"])
    failed = [name for name in sources if latest.get(name)=="失败"]
    left,middle,right = st.columns(3)
    with left:
        if st.button("立即更新",type="primary",disabled=not sources):
            execute("scripts.crawl_jobs",*params)
    with middle:
        if st.button("更新并核验状态",disabled=not sources):
            execute("scripts.crawl_jobs",*params,"--check-status")
    with right:
        st.button("刷新统计")
    if failed:
        name = st.selectbox("最近失败来源",failed)
        if st.button("重试失败来源"):
            execute("scripts.crawl_jobs","--config",str(CONFIG),"--source",name)
    if not sources:
        st.info("尚未启用任何来源。先在本机配置可用的数据渠道。")
    with st.expander("索引维护"):
        confirmed = st.checkbox("确认使用当前模型重建岗位向量索引")
        if st.button("重建索引", disabled=not confirmed or not db.is_file()):
            execute("scripts.rebuild_job_index","--database",str(db))
    try:
        counts,logs = overview(db)
    except sqlite3.Error:
        st.warning("数据库暂时不可读，请稍后刷新。")
        return
    today = datetime.now(ZONE).date().isoformat()
    current = [r for r in logs if (r["结束"] or "").startswith(today) and r["结果"]=="成功"]
    metrics = st.columns(4)
    metrics[0].metric("有效岗位",sum(counts.values()))
    for column,key in zip(metrics[1:],["新增","修改","关闭"]):
        column.metric("今日"+key,sum(r[key] or 0 for r in current))
    st.subheader("来源分布")
    names = sorted(set(sources)|set(counts))
    if names:
        st.dataframe([dict(来源=n,有效岗位=counts.get(n,0),已启用=n in sources) for n in names],
                     hide_index=True)
    st.subheader("最近更新")
    if logs:
        st.caption("最近 50 次运行，今日计数汇总今日所有成功批次。")
        st.dataframe(logs[:50],hide_index=True)
    else:
        st.info("暂无更新记录。")


if __name__ == "__main__":
    main()
