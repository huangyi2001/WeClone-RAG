"""博主对话 ReAct 图：加载博主风格 → 模型自主调用工具 → 整理最终回答。

图结构::

    START → load_style → prepare → agent ─┬→ tools → agent
                                           └→ finalize → END

- ``load_style`` 按前端传入的公众号读取或生成博主风格提示词；
- ``prepare`` 把本轮用户输入追加为 HumanMessage；
- ``agent`` 组装含博主风格的系统提示词，用 ``llm.bind_tools`` 绑定 RAG、文章全文、元宝搜索三个工具，
  由模型决定调用哪些工具或直接回答；
- ``tools`` 是 LangGraph ``ToolNode``，执行模型给出的 tool_calls 并把 ToolMessage 回传给模型查看，
  形成 ReAct 循环；单轮最多 ``MAX_TOOL_ROUNDS`` 轮工具调用；
- ``finalize`` 取出最终回答；本轮的工具调用 AIMessage 与 ToolMessage 一并留在 ``messages`` 里，
  随 checkpoint 持久化，下一轮对话模型能看到上一轮调用过哪些工具、拿到了什么结果。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.runnables import Runnable
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.prebuilt import ToolNode
from langgraph.runtime import Runtime

from app.agents.prompts.chat import CHAT_AGENT_SYSTEM_PROMPT
from app.agents.state import ChatContext, ChatState
from app.agents.tools import CHAT_TOOLS
from app.core.chat_model import LLMError, extract_token_usage, stream_message
from app.core.logging import logger

__all__ = ["MAX_TOOL_ROUNDS", "build_chat_graph", "get_chat_graph"]

MAX_TOOL_ROUNDS = 4


async def load_style_node(state: ChatState, runtime: Runtime[ChatContext]) -> dict[str, Any]:
    """按公众号加载博主对话风格提示词，未生成过则自动生成并落库。"""
    context = runtime.context
    account = state["account"]
    logger.info("load_style | 获取博主「{}」风格提示词", account)
    await context.emit("status", stage="load_style", message="正在加载博主对话风格…")
    prompt = await context.style_service.get_prompt(account)
    logger.info("load_style | 风格提示词就绪（{} 字）", len(prompt))
    await context.emit("status", stage="style_ready", message="博主对话风格已就绪")
    return {"style_prompt": prompt}


async def prepare_node(state: ChatState) -> dict[str, Any]:
    """把本轮用户输入追加为 HumanMessage，后续 ReAct 循环不再重复追加。"""
    return {"messages": [HumanMessage(content=state["input"])]}


async def agent_node(state: ChatState, runtime: Runtime[ChatContext]) -> dict[str, Any]:
    """按博主风格与历史消息调用模型，由模型决定调用工具或直接作答。"""
    context = runtime.context
    messages: list[BaseMessage] = [
        SystemMessage(
            content=CHAT_AGENT_SYSTEM_PROMPT.format(
                account=state["account"],
                style_prompt=state["style_prompt"].strip(),
            )
        )
    ]
    history = _trim_history(list(state.get("messages", [])), context.history_max_turns)
    messages.extend(history)
    model: Runnable[Any, Any] = context.llm
    if _tool_rounds(history) < MAX_TOOL_ROUNDS:
        model = model.bind_tools(CHAT_TOOLS)
    await context.emit("status", stage="thinking", message="正在思考…")
    response = await stream_message(model, messages, context.emit_delta)
    if isinstance(response, AIMessage):
        context.usage.add(extract_token_usage(response))
    if isinstance(response, AIMessage) and response.tool_calls:
        names = ", ".join(call["name"] for call in response.tool_calls)
        logger.info("agent | 第 {} 轮调用工具：{}", _tool_rounds(history) + 1, names)
        await context.emit(
            "status",
            stage="tool_call",
            message="正在调用工具补充资料…",
            tools=[call["name"] for call in response.tool_calls],
        )
    else:
        logger.info("agent | 模型给出最终回答")
    return {"messages": [response]}


def route_after_agent(state: ChatState) -> Literal["tools", "finalize"]:
    """模型返回 tool_calls 且未超过轮次上限时进入工具节点，否则进入收尾节点。"""
    messages = state.get("messages", [])
    last = messages[-1] if messages else None
    if isinstance(last, AIMessage) and last.tool_calls:
        if _tool_rounds(messages) <= MAX_TOOL_ROUNDS:
            return "tools"
    return "finalize"


async def finalize_node(state: ChatState) -> dict[str, Any]:
    """提取最终回答，工具调用与 ToolMessage 不清理，随 checkpoint 保留在对话记录中。"""
    answer = _final_answer(state.get("messages", []))
    logger.info("finalize | 最终回答生成完成（{} 字）", len(answer))
    return {"answer": answer}


def build_chat_graph(checkpointer: BaseCheckpointSaver | None = None) -> CompiledStateGraph:
    """构建并编译 ReAct 对话图，可挂载 checkpoint 保存多轮短期记忆。"""
    graph = StateGraph(ChatState, context_schema=ChatContext)
    graph.add_node("load_style", load_style_node)
    graph.add_node("prepare", prepare_node)
    graph.add_node("agent", agent_node)
    graph.add_node("tools", ToolNode(CHAT_TOOLS))
    graph.add_node("finalize", finalize_node)

    graph.add_edge(START, "load_style")
    graph.add_edge("load_style", "prepare")
    graph.add_edge("prepare", "agent")
    graph.add_conditional_edges(
        "agent",
        route_after_agent,
        {"tools": "tools", "finalize": "finalize"},
    )
    graph.add_edge("tools", "agent")
    graph.add_edge("finalize", END)
    return graph.compile(checkpointer=checkpointer)


_CHAT_GRAPH: CompiledStateGraph | None = None


def get_chat_graph() -> CompiledStateGraph:
    """返回进程级复用的无持久化对话图，带 checkpoint 的图由 ChatService 按 saver 编译。"""
    global _CHAT_GRAPH
    if _CHAT_GRAPH is None:
        _CHAT_GRAPH = build_chat_graph()
    return _CHAT_GRAPH


def _trim_history(messages: Sequence[AnyMessage], max_turns: int) -> list[AnyMessage]:
    """只保留最近 max_turns 轮消息（以 HumanMessage 为边界切分），避免历史上下文无限增长。"""
    limit = max(1, int(max_turns))
    human_indices = [index for index, message in enumerate(messages) if isinstance(message, HumanMessage)]
    if len(human_indices) <= limit:
        return list(messages)
    return list(messages[human_indices[-limit] :])


def _tool_rounds(messages: Sequence[AnyMessage]) -> int:
    """统计本轮（最后一条 HumanMessage 之后）模型发起工具调用的轮数，历史轮次不计入上限。"""
    start = 0
    for index in range(len(messages) - 1, -1, -1):
        if isinstance(messages[index], HumanMessage):
            start = index + 1
            break
    return sum(
        1
        for message in messages[start:]
        if isinstance(message, AIMessage) and bool(message.tool_calls)
    )


def _final_answer(messages: Sequence[AnyMessage]) -> str:
    """取最后一条非工具调用的 AI 消息文本作为回答，空结果抛 LLMError。"""
    for message in reversed(messages):
        if isinstance(message, AIMessage) and not message.tool_calls:
            text = _message_text(message).strip()
            if text:
                return text
    raise LLMError("博主对话未生成有效回答")


def _message_text(message: BaseMessage) -> str:
    """提取消息的纯文本内容，兼容字符串与分段内容。"""
    content = message.content
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(part.get("text", "")) if isinstance(part, dict) else str(part)
            for part in content
        )
    return str(content or "")
