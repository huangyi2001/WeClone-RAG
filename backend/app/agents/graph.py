"""博主对话 LangGraph 编排：加载风格 → 规划 → 三路并行检索 → 模仿助手回答。

图结构::

    START → load_style → plan ─┬→ rag      ─┐
                               ├→ articles ─┼→ imitate → END
                               └→ web      ─┘

- ``load_style`` 按前端传入的公众号读取或生成博主风格提示词；
- ``plan`` 由规划助手判断是否需要 RAG、文章全文、外网搜索并给出检索词；
- ``rag``、``articles``、``web`` 三个节点并行执行，各自失败时记录错误并降级为空结果；
- ``imitate`` 汇总风格提示词、用户输入与三路结果，由语气模仿助手生成最终回答。
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime

from app.agents.chat_assistant import ChatPlan
from app.agents.state import ChatContext, ChatState

__all__ = ["build_chat_graph", "get_chat_graph"]


async def load_style_node(state: ChatState, runtime: Runtime[ChatContext]) -> dict[str, Any]:
    """按公众号加载博主对话风格提示词，未生成过则自动生成并落库。"""
    context = runtime.context
    prompt = await context.style_service.get_prompt(context.session, state["account"])
    return {"style_prompt": prompt}


async def plan_node(state: ChatState, runtime: Runtime[ChatContext]) -> dict[str, Any]:
    """调用规划助手结合历史对话判断是否需要 RAG、完整文章与外网搜索。"""
    plan = await runtime.context.planner.plan(
        state["input"],
        state["account"],
        history=state.get("messages", []),
    )
    return {"plan": plan.to_dict()}


async def rag_node(state: ChatState, runtime: Runtime[ChatContext]) -> dict[str, Any]:
    """按规划结果在线程中调用 RAG 检索，失败时记录错误并返回空结果。"""
    context = runtime.context
    plan = ChatPlan.from_dict(state.get("plan", {}))
    if not plan.use_rag:
        return {"rag_hits": [], "rag_error": ""}
    query = plan.rag_query or state["input"]
    try:
        hits = await asyncio.to_thread(
            context.rag_service.search,
            query,
            top_k=context.rag_top_k,
        )
    except Exception as exc:
        return {"rag_hits": [], "rag_error": _format_error(exc)}
    return {"rag_hits": [hit.to_dict() for hit in hits], "rag_error": ""}


async def articles_node(state: ChatState, runtime: Runtime[ChatContext]) -> dict[str, Any]:
    """按规划结果从文章表取该公众号相关文章的完整内容，失败时记录错误。"""
    context = runtime.context
    plan = ChatPlan.from_dict(state.get("plan", {}))
    if not plan.use_articles:
        return {"articles": [], "article_error": ""}
    query = plan.article_query or state["input"]
    try:
        rows = await context.article_service.search_relevant(
            context.session,
            state["account"],
            query,
            limit=context.article_limit,
        )
    except Exception as exc:
        return {"articles": [], "article_error": _format_error(exc)}
    articles = [
        {
            "title": row.title,
            "time": _format_time(row.published_at),
            "content": row.content,
        }
        for row in rows
    ]
    return {"articles": articles, "article_error": ""}


async def web_node(state: ChatState, runtime: Runtime[ChatContext]) -> dict[str, Any]:
    """按规划结果调用元宝搜索获取外网资料，失败时记录错误并返回空结果。"""
    context = runtime.context
    plan = ChatPlan.from_dict(state.get("plan", {}))
    if not plan.use_web:
        return {"web_results": [], "web_error": ""}
    query = plan.web_query or state["input"]
    try:
        results = await context.web_search.search(query, count=context.web_count)
    except Exception as exc:
        return {"web_results": [], "web_error": _format_error(exc)}
    return {"web_results": [result.to_dict() for result in results], "web_error": ""}


async def imitate_node(state: ChatState, runtime: Runtime[ChatContext]) -> dict[str, Any]:
    """把风格提示词、历史对话、用户输入与三路检索结果交给语气模仿助手，并追加本轮到消息历史。"""
    context = runtime.context
    answer = await context.imitator.answer(
        account=state["account"],
        style_prompt=state["style_prompt"],
        user_input=state["input"],
        rag_hits=state.get("rag_hits", []),
        articles=state.get("articles", []),
        web_results=state.get("web_results", []),
        history=state.get("messages", []),
    )
    return {
        "answer": answer,
        "messages": [
            HumanMessage(content=state["input"]),
            AIMessage(content=answer),
        ],
    }


def build_chat_graph(checkpointer: BaseCheckpointSaver | None = None) -> CompiledStateGraph:
    """构建并编译博主对话状态图，可挂载 checkpoint 保存多轮短期记忆。"""
    graph = StateGraph(ChatState, context_schema=ChatContext)
    graph.add_node("load_style", load_style_node)
    graph.add_node("plan", plan_node)
    graph.add_node("rag", rag_node)
    graph.add_node("articles", articles_node)
    graph.add_node("web", web_node)
    graph.add_node("imitate", imitate_node)

    graph.add_edge(START, "load_style")
    graph.add_edge("load_style", "plan")
    graph.add_edge("plan", "rag")
    graph.add_edge("plan", "articles")
    graph.add_edge("plan", "web")
    graph.add_edge(["rag", "articles", "web"], "imitate")
    graph.add_edge("imitate", END)
    return graph.compile(checkpointer=checkpointer)


_CHAT_GRAPH: CompiledStateGraph | None = None


def get_chat_graph() -> CompiledStateGraph:
    """返回进程级复用的无持久化对话图，带 checkpoint 的图由 ChatService 按 saver 编译。"""
    global _CHAT_GRAPH
    if _CHAT_GRAPH is None:
        _CHAT_GRAPH = build_chat_graph()
    return _CHAT_GRAPH


def _format_time(value: datetime | None) -> str:
    """把发布时间格式化成 YYYY-MM-DD HH:MM，空值返回空字符串。"""
    if value is None:
        return ""
    return value.strftime("%Y-%m-%d %H:%M")


def _format_error(exc: Exception) -> str:
    """把检索异常格式化成简短的错误描述，供结果展示与排查。"""
    return f"{type(exc).__name__}: {exc}"
