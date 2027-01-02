"""JSONL 文章解析测试：字段映射、时间归一化、正文去头与文件扫描。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.utils import (
    iter_jsonl_articles,
    iter_jsonl_files,
    normalize_publish_time,
    parse_jsonl_article,
)


def _record(**overrides: str) -> dict[str, str]:
    """构造一条默认合法的 JSONL 文章记录。"""
    record = {
        "md5": "abc123",
        "title": "想不出标题",
        "author": "金不换",
        "nickname": "金渐成",
        "link": "https://mp.weixin.qq.com/s/example",
        "publish_time": "2022年11月05日 21:42",
        "is_original": "True",
        "markdown": (
            "# 想不出标题\n\n"
            "*原创 金不换 金渐成 2022年11月05日 21:42*\n\n"
            "第一段正文\n\n第二段正文\n"
        ),
    }
    record.update(overrides)
    return record


def test_normalize_publish_time() -> None:
    """校验中文日期与短横线日期统一为 YYYY-MM-DD HH:MM。"""
    assert normalize_publish_time("2022年11月05日 21:42") == "2022-11-05 21:42"
    assert normalize_publish_time("2024-10-22 21:12") == "2024-10-22 21:12"
    assert normalize_publish_time("  ") == ""
    assert normalize_publish_time("非法时间") == ""


def test_parse_jsonl_article_fields_and_body() -> None:
    """校验公众号取 nickname，正文去掉标题与作者行并按非空行切块。"""
    article = parse_jsonl_article(_record(), source="[金渐成](20270102).jsonl")
    print("\n[parsed]", article.to_dict())
    assert article.md5 == "abc123"
    assert article.title == "想不出标题"
    assert article.author == "金不换"
    assert article.account == "金渐成"
    assert article.link == "https://mp.weixin.qq.com/s/example"
    assert article.time == "2022-11-05 21:42"
    assert article.chunks == ("第一段正文", "第二段正文")
    assert article.content == "第一段正文\n第二段正文"
    assert article.source == "[金渐成](20270102).jsonl"


def test_parse_markdown_body_keeps_one_line_per_chunk() -> None:
    """校验正文沿用原来的一行一个 chunk，并丢弃标题行、作者行、注释行与分隔线后的评论区。"""
    article = parse_jsonl_article(
        _record(
            markdown=(
                "# 想不出标题\n\n"
                "*原创 金不换 金渐成 2022年11月05日 21:42*\n\n"
                "第一段正文\n\n"
                "## 小标题保留\n"
                "> 引用行丢弃\n"
                "# 正文里的标题行也丢弃\n"
                "*原创 金不换 金渐成 2022年11月06日 21:42*\n"
                "第二段**很长**的正文，不做合并也不做长度切分。\n"
                "\n---\n"
                "> 评论区整段丢弃\n"
                "评论第一行\n"
            )
        ),
        source="a.jsonl",
    )
    assert article.chunks == (
        "第一段正文",
        "## 小标题保留",
        "第二段**很长**的正文，不做合并也不做长度切分。",
    )
    assert article.content == "\n".join(article.chunks)


def test_parse_jsonl_article_md5_fallback_and_errors() -> None:
    """校验缺少 md5 时按 markdown 计算，缺少标题或公众号时报错。"""
    no_md5 = parse_jsonl_article(_record(md5=""), source="a.jsonl")
    assert len(no_md5.md5) == 32
    with pytest.raises(ValueError, match="title"):
        parse_jsonl_article(_record(title=" "), source="a.jsonl")
    with pytest.raises(ValueError, match="nickname"):
        parse_jsonl_article(_record(nickname=""), source="a.jsonl")


def test_iter_jsonl_articles_and_files(tmp_path: Path) -> None:
    """校验逐行解析跳过空行、错误带行号，以及目录递归扫描忽略隐藏目录。"""
    path = tmp_path / "articles.jsonl"
    path.write_text(
        json.dumps(_record(md5="m1"), ensure_ascii=False)
        + "\n\n"
        + json.dumps(_record(md5="m2", title="第二篇"), ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )
    rows = list(iter_jsonl_articles(path))
    assert [(line_no, item.md5) for line_no, item in rows] == [(1, "m1"), (3, "m2")]
    assert iter_jsonl_files(path) == [path.resolve()]

    nested = tmp_path / "dir" / "sub" / "b.jsonl"
    nested.parent.mkdir(parents=True)
    nested.write_text("{}\n", encoding="utf-8")
    hidden = tmp_path / "dir" / ".hidden" / "c.jsonl"
    hidden.parent.mkdir(parents=True)
    hidden.write_text("{}\n", encoding="utf-8")
    assert iter_jsonl_files(tmp_path / "dir") == [nested.resolve()]

    bad = tmp_path / "bad.jsonl"
    bad.write_text(json.dumps(_record()) + "\n{not json}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="第 2 行"):
        list(iter_jsonl_articles(bad))
