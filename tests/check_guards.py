"""关键防线的离线自检（不需要网络、不需要 API key）。

用法：
    set PYTHONPATH=extension;.smoke\\stub
    python tests/check_guards.py
"""

from __future__ import annotations

import asyncio
import sys

from deeptutor.assignment.intent import classify
from deeptutor.assignment.reminders import parse_deadline, parse_natural_task
from deeptutor.assignment.schemas import Coverage, Evidence, parse_rubric


def check_quote_guard() -> None:
    """编造的引文必须被降级为 none；真实引文保留。"""
    fake = Evidence(item_id="R1", evidence_quote="这句话稿件里根本没有", coverage=Coverage.full)
    assert fake.verified("真实稿件内容").coverage is Coverage.none

    real = Evidence(item_id="R1", evidence_quote="## 需求分析", coverage=Coverage.full)
    assert real.verified("## 需求分析\n本系统…").coverage is Coverage.full


def check_drop_policy() -> None:
    """没有 source_quote 的条目必须被丢弃。"""
    rubric, dropped = parse_rubric(
        {
            "items": [
                {"id": "R1", "desc": "缺原文", "type": "content", "weight": 3,
                 "mandatory": True, "source_quote": ""},
                {"id": "R2", "desc": "有原文", "type": "content", "weight": 9,
                 "mandatory": True, "source_quote": "原文一句话"},
            ]
        }
    )
    assert len(rubric.items) == 1 and rubric.items[0].id == "R2"
    assert len(dropped) == 1
    assert rubric.items[0].weight == 5, "权重越界必须截断到 5"


def check_deadline() -> None:
    assert parse_deadline("2026 年 10 月 20 日前").strftime("%Y-%m-%d") == "2026-10-20"
    assert parse_deadline("2026-10-20").strftime("%Y-%m-%d") == "2026-10-20"
    assert parse_deadline("10月20日").month == 10


def check_natural_task() -> None:
    parsed = parse_natural_task("后天要交高数实验")
    assert parsed is not None, "后天要交XX 应能解析"
    title, due = parsed
    assert title == "高数实验", f"任务名解析错误：{title!r}"
    assert parse_natural_task("随便说点什么") is None


def check_intent_fallback() -> None:
    """没有「要求 + 稿件」双信号时，必须走 general_chat，不触发检查。"""
    assert asyncio.run(classify("帮我讲讲数据库索引原理")).value == "general_chat"
    assert asyncio.run(classify("今天星期几")).value == "reminder"


def main() -> int:
    checks = [
        ("引文防伪", check_quote_guard),
        ("抽取丢弃策略", check_drop_policy),
        ("截止日期解析", check_deadline),
        ("自然语言建任务", check_natural_task),
        ("意图兜底", check_intent_fallback),
    ]
    failed = 0
    for name, fn in checks:
        try:
            fn()
        except AssertionError as exc:
            failed += 1
            print(f"[FAIL] {name}: {exc}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"[ERROR] {name}: {type(exc).__name__}: {exc}")
        else:
            print(f"[OK] {name}")
    print(f"\n{'全部通过' if failed == 0 else f'{failed} 项失败'}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
