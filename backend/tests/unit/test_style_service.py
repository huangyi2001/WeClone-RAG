"""风格提示词服务测试：同公众号并发请求只生成一次并落库。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import Article, Base, BloggerStyle
from app.services.style_service import StyleService


def test_style_service_singleflight(tmp_path: Path) -> None:
    """校验同一公众号并发请求共享一次模型生成，且结果只写入一条记录。"""

    async def _flow() -> None:
        """用临时 SQLite 文件库启动并发生成流程。"""
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'style.db'}")
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as session:
                session.add(Article(account="A", title="文章", content="正文"))
                await session.commit()

            calls = 0

            class FakeGenerator:
                """替身生成器：记录调用次数并在事件循环中让出。"""

                async def generate(self, account: str, sources: list[object]) -> str:
                    """返回固定提示词并累计调用次数。"""
                    nonlocal calls
                    calls += 1
                    await asyncio.sleep(0.05)
                    return f"{account} 的风格提示词"

            class FakeScorer:
                """替身评分器：返回固定分数与理由。"""

                async def score(self, account: str, prompt: str) -> SimpleNamespace:
                    """返回固定评分结果。"""
                    return SimpleNamespace(score=90, reason="ok")

            service = StyleService(
                generator=FakeGenerator(),
                scorer=FakeScorer(),
                session_factory=factory,
            )
            results = await asyncio.gather(*(service.get_or_generate("A") for _ in range(5)))
            assert calls == 1
            assert {record.prompt for record in results} == {"A 的风格提示词"}

            async with factory() as session:
                rows = (await session.execute(BloggerStyle.__table__.select())).all()
            assert len(rows) == 1
        finally:
            await engine.dispose()

    asyncio.run(_flow())
