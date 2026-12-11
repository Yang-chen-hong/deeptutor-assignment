"""确定性前置检查：把"可数的事实"从模型手里拿回来。

适用两类要求：
1. 文件命名 —— 用正则看学号、扩展名、是否含姓名；
2. 字数/篇幅 —— 直接数字符数，与要求里的阈值比。

为什么必须这么做：让模型"读一遍估计正文字数"是不可靠的，它既看不到字符计数，
也不该负责算术。这类条目如果交给模型，结果只能靠猜；实测中它一律判"未找到"。
代码算出来的结论是可复现的，而且引文就是稿件开头的文件信息行，可核对。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .schemas import Coverage, Evidence, RubricItem

_STUDENT_ID = re.compile(r"\d{8,}")
_WORD_COUNT = re.compile(r"(?:不少于|至少|不低于|大于等于)\s*(\d+)\s*(?:字|字符)")
_PAGE_COUNT = re.compile(r"(?:不少于|至少|不低于)\s*(\d+)\s*页")


@dataclass
class FormatFacts:
    """从提交物里直接能算出来的事实。"""

    file_name: str
    char_count: int
    has_student_id: bool
    extension: str


def collect_facts(file_name: str, text: str) -> FormatFacts:
    stripped = re.sub(r"\s+", "", text or "")
    suffix = ""
    if "." in file_name:
        suffix = "." + file_name.rsplit(".", 1)[1].lower()
    return FormatFacts(
        file_name=file_name,
        char_count=len(stripped),
        has_student_id=bool(_STUDENT_ID.search(file_name)),
        extension=suffix,
    )


def precheck(items: list[RubricItem], facts: FormatFacts) -> dict[str, Evidence]:
    """对能算的条目直接给证据；算不出来的不返回，留给模型。"""
    result: dict[str, Evidence] = {}
    meta_line = f"【提交文件信息】文件名：{facts.file_name}；正文约 {facts.char_count} 字"

    for item in items:
        desc = item.desc
        # 1) 文件名/命名规范
        if any(keyword in desc for keyword in ("文件名", "命名为", "命名规范", "文件命名")):
            result[item.id] = _check_naming(item, facts, meta_line)
            continue

        # 2) 字数要求
        match = _WORD_COUNT.search(desc) or _WORD_COUNT.search(item.source_quote)
        if match:
            result[item.id] = _check_word_count(item, facts, meta_line, int(match.group(1)))
            continue

        # 3) 页数要求：代码拿不到页数（docx 分页依赖渲染），明确交回模型
        if _PAGE_COUNT.search(desc):
            continue

    return result


def _check_naming(item: RubricItem, facts: FormatFacts, meta_line: str) -> Evidence:
    """命名检查：学号存在且扩展名不冲突就算达标；缺学号算缺失。"""
    expects_doc = any(keyword in item.desc for keyword in ("docx", "doc", "word"))
    wrong_extension = expects_doc and facts.extension not in {".docx", ".doc"}

    if not facts.has_student_id:
        return Evidence(
            item_id=item.id,
            evidence_quote=meta_line,
            evidence_location="提交文件信息行",
            coverage=Coverage.none,
        )
    if wrong_extension:
        return Evidence(
            item_id=item.id,
            evidence_quote=meta_line,
            evidence_location="提交文件信息行",
            coverage=Coverage.partial,
        )
    return Evidence(
        item_id=item.id,
        evidence_quote=meta_line,
        evidence_location="提交文件信息行",
        coverage=Coverage.full,
    )


def _check_word_count(
    item: RubricItem, facts: FormatFacts, meta_line: str, required: int
) -> Evidence:
    """字数检查：达到阈值 full，达到一半 partial，不足一半 none。

    阈值取 50% 是评测协议的一部分（写进 evals/README）：低于一半视为"基本没写"，
    介于一半与阈值之间视为"写了但不够"，达到阈值视为达标。
    """
    if facts.char_count >= required:
        coverage = Coverage.full
    elif facts.char_count >= required * 0.5:
        coverage = Coverage.partial
    else:
        coverage = Coverage.none
    return Evidence(
        item_id=item.id,
        evidence_quote=meta_line,
        evidence_location="提交文件信息行",
        coverage=coverage,
    )


__all__ = ["collect_facts", "precheck", "FormatFacts"]
