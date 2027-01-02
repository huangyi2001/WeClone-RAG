"""腾讯云元宝搜索客户端（SearchPro，APIKEY 鉴权）。

请求 ``POST https://api.wsa.cloud.tencent.com/SearchPro``，请求头带
``Authorization: Bearer <YUANBAO_SEARCH_API_KEY>``，响应里的 ``Pages`` 是
JSON 字符串数组，逐条解析为 :class:`WebSearchResult`。仅对网络错误与
408 / 429 / 5xx 重试，4xx 直接抛错并给出可读原因。
"""

from __future__ import annotations

import asyncio
import json
import random
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from app.config import Configuration, get_configuration
from app.core.concurrency import AsyncConcurrencyGate

__all__ = [
    "WebSearchResult",
    "WebSearcher",
    "YuanbaoSearchClient",
    "YuanbaoSearchError",
]

ALLOWED_COUNTS = (10, 20, 30, 40, 50)


class YuanbaoSearchError(RuntimeError):
    """调用元宝搜索失败或返回结果不合法。"""


@dataclass(frozen=True, slots=True)
class WebSearchResult:
    """一条外网搜索结果。"""

    title: str
    url: str
    site: str
    date: str
    passage: str
    score: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        """转成字典，便于写入图状态与序列化。"""
        return {
            "title": self.title,
            "url": self.url,
            "site": self.site,
            "date": self.date,
            "passage": self.passage,
            "score": self.score,
        }


class WebSearcher(Protocol):
    """外网搜索能力协议，便于在图与测试中替换实现。"""

    async def search(self, query: str, *, count: int | None = None) -> list[WebSearchResult]:
        """按查询词搜索并返回结果列表。"""
        ...


class YuanbaoSearchClient:
    """调用元宝搜索 SearchPro 接口，返回标题、链接、来源与摘要。"""

    def __init__(
        self,
        settings: Configuration | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """读取搜索配置，准备地址、密钥、条数与重试参数。"""
        self.settings = settings or get_configuration()
        self._api_key = self.settings.yuanbao_search_api_key.get_secret_value()
        self._url = self.settings.yuanbao_search_url
        self._count = max(1, self.settings.yuanbao_search_count)
        self._timeout = self.settings.request_timeout
        self._max_retries = max(0, self.settings.max_retries)
        self._transport = transport
        self._gate = AsyncConcurrencyGate(self.settings.web_search_max_concurrent)

    async def search(
        self,
        query: str,
        *,
        count: int | None = None,
    ) -> list[WebSearchResult]:
        """限制同时进行的联网搜索数量，调用元宝搜索接口并返回最多 count 条结果。"""
        async with self._gate:
            return await self._search(query, count=count)

    async def _search(
        self,
        query: str,
        *,
        count: int | None = None,
    ) -> list[WebSearchResult]:
        """调用元宝搜索接口，处理重试与结果解析。"""
        text = query.strip()
        if not text:
            raise ValueError("搜索词不能为空")
        if not self._api_key:
            raise YuanbaoSearchError("YUANBAO_SEARCH_API_KEY 未配置，请在 .env 中设置")

        wanted = max(1, count if count is not None else self._count)
        payload = {
            "Query": text,
            "Cnt": _request_count(wanted),
            "Switch": "open_summary",
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json; charset=utf-8",
            "Accept-Encoding": "gzip",
        }
        last_error = ""
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
            for attempt in range(self._max_retries + 1):
                try:
                    response = await client.post(self._url, json=payload, headers=headers)
                except httpx.HTTPError as exc:
                    last_error = str(exc)
                else:
                    if response.is_success:
                        try:
                            results = self._parse_response(response.json())
                        except (KeyError, TypeError, ValueError) as exc:
                            last_error = f"元宝搜索响应解析失败: {exc}"
                        else:
                            return results[:wanted]
                    else:
                        last_error = self._describe_error(response)
                        if not self._is_retryable_status(response.status_code):
                            raise YuanbaoSearchError(last_error)
                if attempt < self._max_retries:
                    base_delay = min(2.0, 0.5 * (attempt + 1))
                    await asyncio.sleep(random.uniform(base_delay * 0.5, base_delay))
        raise YuanbaoSearchError(f"元宝搜索调用失败（已重试 {self._max_retries} 次）: {last_error}")

    @staticmethod
    def _is_retryable_status(status_code: int) -> bool:
        """判断 HTTP 状态码是否值得重试：仅超时、限流与服务端错误。"""
        return status_code in (408, 429) or status_code >= 500

    @staticmethod
    def _describe_error(response: httpx.Response) -> str:
        """从错误响应中提取可读原因，鉴权失败时给出明确提示。"""
        detail = ""
        try:
            body = response.json()
        except ValueError:
            body = None
        if isinstance(body, dict):
            error = body.get("Error") or body.get("error")
            if isinstance(error, dict):
                code = str(error.get("Code") or error.get("code") or "")
                message = str(error.get("Message") or error.get("message") or "")
                detail = f"{code}: {message}".strip(": ")
            elif isinstance(error, str):
                detail = error
            detail = detail or str(body.get("Msg") or body.get("message") or "")
        detail = detail or response.text.strip()[:200] or response.reason_phrase
        if response.status_code in (401, 403):
            return (
                f"元宝搜索鉴权失败（{response.status_code}），"
                f"请检查 .env 中的 YUANBAO_SEARCH_API_KEY 是否有效: {detail}"
            )
        return f"元宝搜索返回 {response.status_code}: {detail}"

    @classmethod
    def _parse_response(cls, body: dict[str, Any]) -> list[WebSearchResult]:
        """解析响应体中的 Pages 字段为搜索结果列表。"""
        payload = body.get("Response") if isinstance(body.get("Response"), dict) else body
        if not isinstance(payload, dict):
            raise ValueError("响应格式不正确")
        error = payload.get("Error")
        if isinstance(error, dict):
            raise ValueError(f"{error.get('Code', '')}: {error.get('Message', '')}".strip(": "))
        pages = payload.get("Pages") or []
        if not isinstance(pages, list):
            raise ValueError("Pages 字段不是数组")
        results: list[WebSearchResult] = []
        for page in pages:
            data = cls._parse_page(page)
            if data is not None:
                results.append(data)
        return results

    @staticmethod
    def _parse_page(page: object) -> WebSearchResult | None:
        """把单条 Pages 元素（JSON 字符串或对象）解析成搜索结果。"""
        if isinstance(page, str):
            try:
                data = json.loads(page)
            except json.JSONDecodeError:
                return None
        elif isinstance(page, dict):
            data = page
        else:
            return None
        if not isinstance(data, dict):
            return None
        title = str(data.get("title") or "").strip()
        url = str(data.get("url") or "").strip()
        passage = str(data.get("passage") or data.get("content") or "").strip()
        if not title and not passage:
            return None
        score = data.get("score")
        return WebSearchResult(
            title=title,
            url=url,
            site=str(data.get("site") or "").strip(),
            date=str(data.get("date") or "").strip(),
            passage=passage,
            score=float(score) if isinstance(score, (int, float)) else 0.0,
        )


def _request_count(count: int) -> int:
    """把期望条数换算成接口允许的 Cnt 取值（10/20/30/40/50）。"""
    for allowed in ALLOWED_COUNTS:
        if count <= allowed:
            return allowed
    return ALLOWED_COUNTS[-1]
