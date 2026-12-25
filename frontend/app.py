# 网页入口：使用 Streamlit 提供资料范围选择、独立问答和历史展示。
# 通过 HTTP 调用 FastAPI，后端地址由 API_URL 配置，不直接操作向量库。
# 提问携带 document_ids，展示引用原文与检索详情；资料由管理员离线维护。
# 历史保留当时响应；问题独立处理，不自动进行多轮指代消解。

"""面向已有知识资料与独立问答的简洁界面。"""
import os
from pathlib import Path

import requests
import streamlit as st

st.set_page_config(page_title="企业知识库问答", layout="wide")
st.html("<style>" + Path(__file__).with_name("styles.css").read_text(encoding="utf-8") + "</style>")
api_url = os.getenv("API_URL", "http://127.0.0.1:8000").strip().rstrip("/")


class APIError(Exception):
    """适合直接展示的服务错误。"""


def call_api(method, path, **kwargs):
    try:
        response = requests.request(method, api_url + path, timeout=180 if method == "POST" else 10, **kwargs)
    except requests.Timeout as exc:
        raise APIError("处理时间较长，请稍后重试。") from exc
    except requests.RequestException as exc:
        raise APIError("服务暂时无法连接，请稍后重试。") from exc
    try:
        payload = response.json()
    except ValueError as exc:
        raise APIError("服务暂时无法完成处理，请稍后重试。") from exc
    if not response.ok:
        if path == "/ask":
            code = payload.get('code') if isinstance(payload, dict) else None
            message = {
                'llm_timeout': '模型生成超时，请重新提交问题。',
                'llm_busy': '模型服务繁忙，请稍后重新提交问题。',
                'llm_auth': '模型服务鉴权失败，请检查服务配置。',
                'llm_balance': '模型服务额度不足，请检查账号余额。',
                'MODEL_NOT_CONFIGURED': '尚未配置生成模型，请检查服务配置。',
                'MODEL_UNAVAILABLE': '配置的生成模型不可用，请检查服务配置。',
                'llm_error': '模型服务请求失败，暂时无法回答，请重新提交问题。',
                'INDEX_NOT_READY': '资料尚未就绪，请联系管理员更新。',
            }.get(code, '暂时无法回答这个问题，请稍后重试。')
        else:
            message = "暂时无法读取知识库资料，请稍后重试。"
        raise APIError(str(message))
    if not isinstance(payload, dict):
        raise APIError("服务暂时无法完成处理，请稍后重试。")
    return payload


def render_retrieval_details(result):
    with st.expander("检索详情", expanded=False):
        path = result.get("path")
        label = {"normal": "模型生成", "fallback": "原文摘录", "refusal": "拒答或澄清", "error": "处理失败"}.get(path, "未知")
        st.caption(f"处理路径：{label}（{path or '未记录'}）")
        latency = result.get("latency_ms")
        st.caption(f"耗时：{latency:,.0f} ms" if isinstance(latency, (int, float)) else "耗时：未记录")
        st.caption("距离为余弦距离，越小通常越相关，不代表回答准确率。")
        if result.get("generation_used") is False:
            st.caption("本次未调用生成模型；contexts 表示筛选后的证据片段。")
        elif result.get("generation_used") is True:
            st.caption("contexts 为本次实际交给模型的片段，可能经过裁剪。")
        docs, contexts = result.get("docs"), result.get("contexts")
        for tab, items, empty_message in zip(
            st.tabs([f"初步检索 docs · {len(docs) if docs is not None else '未记录'}",
                     f"实际上下文 contexts · {len(contexts) if contexts is not None else '未记录'}"]),
            (docs, contexts),
            ("本次没有初步检索片段。", "没有选入上下文的片段。"),
        ):
            with tab:
                if items is None:
                    st.caption("该回答未记录此阶段数据，更新后重新提问即可查看。")
                elif not items:
                    st.caption(empty_message)
                else:
                    for number, item in enumerate(items, 1):
                        page = f" · 第 {item['page']} 页" if item.get("page") is not None else ""
                        st.text(f"[{number}] {item.get('source', '未知来源')}{page}")
                        distance = item.get("distance")
                        st.caption(f"距离：{distance:.4f}" if isinstance(distance, (int, float)) else "距离：未记录")
                        st.caption(f"片段编号：{item.get('chunk_id', '未记录')}")
                        st.text(item.get("content", ""))


def render_answer(result):
    st.markdown(result.get("answer", "暂未获取到回答，请重试。"))
    if result.get("path") == "fallback":
        st.caption("本次直接摘录资料，未使用模型生成回答。")
    if result.get("sources"):
        st.caption("参考来源")
    for number, source in enumerate(result.get("sources", []), 1):
        page = f" · 第 {source['page']} 页" if source.get("page") is not None else ""
        with st.expander(f"[{number}] {source.get('source', '未知来源')}{page}"):
            st.text(source.get("content", ""))
    render_retrieval_details(result)


if st.session_state.get("active_api") != api_url:
    st.session_state["active_api"] = api_url
    st.session_state["history"] = []
    st.session_state["document_scope"] = []
    st.session_state["scope_epoch"] = st.session_state.get("scope_epoch", 0) + 1
    for key in list(st.session_state):
        if key.startswith("scope_choice_"):
            del st.session_state[key]
st.session_state.setdefault("history", [])
ready, service_error, documents = False, None, []
try:
    ready = bool(call_api("GET", "/health").get("index_ready"))
    documents = call_api("GET", "/documents").get("documents", [])
except APIError as exc:
    service_error = str(exc)
    ready = False
available_documents = {
    item["document_id"]: item.get("source", "未命名资料")
    for item in documents
    if isinstance(item, dict) and isinstance(item.get("document_id"), str) and item.get("indexed") is True
}
pending_documents = [item for item in documents if isinstance(item, dict) and item.get("indexed") is False]

with st.container(key="chat_header"):
    title_column, action_column = st.columns([5, 1], vertical_alignment="center")
    with title_column:
        st.subheader("知识库问答", anchor=False)
    with action_column:
        if st.session_state["history"] and st.button("新对话", type="tertiary", use_container_width=True):
            st.session_state["history"] = []
            st.rerun()
if service_error:
    st.error(service_error)
elif not ready:
    st.info("知识库暂无可用资料，请联系管理员更新。")
conversation = st.container(height=220 if not st.session_state["history"] else 400, border=False, key="conversation")
with conversation:
    if ready and not st.session_state["history"]:
        st.html('<div class="kb-welcome"><p>有什么想了解的？</p></div>')
    for turn in st.session_state["history"]:
        with st.chat_message("user", avatar=":material/person:"):
            st.write(turn["question"])
        with st.chat_message("assistant", avatar=":material/auto_stories:"):
            if turn.get("error"):
                st.error(turn["error"])
            else:
                render_answer(turn["response"])
with st.container(key="composer"):
    with st.popover("选择资料", icon=":material/library_books:"):
        if pending_documents:
            st.warning("以下资料尚未就绪，请联系管理员完成离线处理。")
            for item in pending_documents:
                st.text(item.get("source", "未命名资料"))
        st.session_state["document_scope"] = st.multiselect(
            "提问使用的资料",
            options=list(available_documents),
            default=[item for item in st.session_state.get("document_scope", []) if item in available_documents],
            format_func=lambda document_id: available_documents[document_id],
            key=f"scope_choice_{st.session_state.get('scope_epoch', 0)}",
            disabled=service_error is not None,
            max_selections=10,
        )
        st.caption("不选择时使用全部资料。")
    if pending_documents:
        st.caption(f"有{len(pending_documents)}份资料尚未就绪，请联系管理员完成离线处理。")
    if st.session_state.get("document_scope"):
        st.caption(f"已选择{len(st.session_state['document_scope'])}份资料")
    question = st.chat_input("询问资料中的内容…", disabled=not ready)
if question and question.strip():
    turn = {"question": question.strip()}
    with conversation:
        with st.chat_message("user", avatar=":material/person:"):
            st.write(turn["question"])
        with st.chat_message("assistant", avatar=":material/auto_stories:"):
            try:
                with st.spinner("正在查阅资料"):
                    ask_payload = {"question": turn["question"]}
                    if st.session_state.get("document_scope"):
                        ask_payload["document_ids"] = st.session_state["document_scope"]
                    turn["response"] = call_api("POST", "/ask", json=ask_payload)
                render_answer(turn["response"])
            except APIError as exc:
                turn["error"] = str(exc)
                st.error(turn["error"])
    st.session_state["history"].append(turn)
    st.rerun()
