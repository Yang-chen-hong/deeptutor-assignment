"""命令行入口：对一批 case 跑检查，产出评测用的 run_*.json。

用法（在基座仓库根目录）：
    python assignment_cli.py --case-dir evals/data --out evals/out/run_improved.json
    python assignment_cli.py --requirement 要求.docx --submission 我的报告.docx --print

设计说明：
- 只依赖 `deeptutor.assignment` 的公开入口，不碰内部实现；
- 每个 case 的产物结构 = `CheckResult.to_dict()` + `case_id`，正好是 compute_metrics 的输入。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import pathlib
import sys
from typing import Any

from deeptutor.assignment import DocumentParseError, parse_document, run_check
from deeptutor.assignment.baseline import run_baseline
from deeptutor.assignment.pipeline import CheckResult
from deeptutor.assignment.report import render_markdown

logger = logging.getLogger(__name__)


async def run_one(
    requirement_path: pathlib.Path,
    submission_path: pathlib.Path,
    *,
    mode: str = "two-stage",
) -> dict[str, Any]:
    """跑一个 case，返回可写入 run_*.json 的结构。

    mode="two-stage"（默认）走 抽取 → 定位 → 判定 三段；
    mode="baseline" 只做一次"要求 + 稿件 → 判定"的调用，用作对照。
    """
    requirement_text = parse_document(requirement_path)
    submission_text = parse_document(submission_path)
    case_id = requirement_path.parent.name

    # case 目录里如果有 gold.json，用它记录的"提交时的文件名"。
    # 评测目录里的文件叫 submission.md，但真实提交时文件名是「学号_姓名_课设报告.docx」，
    # 命名类要求要按后者判，否则一定会误判。
    submission_name = _gold_submission_name(requirement_path.parent) or submission_path.name

    if mode == "baseline":
        report, dropped = await run_baseline(
            requirement_text,
            submission_text,
            submission_name=submission_name,
            assignment_id=case_id,
        )
        result = CheckResult(
            report=report, markdown=render_markdown(report), rubric=report.rubric,
            dropped_items=dropped,
        )
    else:
        result = await run_check(
            requirement_text,
            submission_text,
            submission_name=submission_name,
            assignment_id=case_id,
        )

    payload = result.to_dict()
    payload["case_id"] = case_id
    payload["mode"] = mode
    return payload


async def run_case_dir(
    case_dir: pathlib.Path, limit: int | None = None, *, mode: str = "two-stage"
) -> list[dict[str, Any]]:
    """遍历 `case_dir/*/requirement.* + submission.*`。"""
    runs: list[dict[str, Any]] = []
    cases = sorted(path for path in case_dir.iterdir() if path.is_dir())
    if limit:
        cases = cases[:limit]

    for case in cases:
        requirement = _find(case, "requirement")
        submission = _find(case, "submission")
        if requirement is None or submission is None:
            logger.warning("跳过 %s：缺少 requirement 或 submission", case.name)
            continue
        try:
            payload = await run_one(requirement, submission, mode=mode)
        except (DocumentParseError, RuntimeError) as exc:
            logger.error("%s 失败：%s", case.name, exc)
            runs.append({"case_id": case.name, "error": str(exc), "rows": []})
            continue
        runs.append(payload)
        logger.info("%s 完成：%d 条要求", case.name, len(payload["rows"]))
    return runs


def _find(case_dir: pathlib.Path, prefix: str) -> pathlib.Path | None:
    for suffix in (".md", ".txt", ".docx", ".pdf"):
        candidate = case_dir / f"{prefix}{suffix}"
        if candidate.exists():
            return candidate
    return None


def _gold_submission_name(case_dir: pathlib.Path) -> str | None:
    """从 gold.json 取"提交时的文件名"（评测目录里的文件名叫 submission.md，不是真实文件名）。"""
    gold_path = case_dir / "gold.json"
    if not gold_path.exists():
        return None
    try:
        data = json.loads(gold_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    name = str(data.get("submission_name") or "").strip()
    return name or None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="作业要求检查 CLI")
    parser.add_argument("--case-dir", help="包含多个 case 子目录的目录")
    parser.add_argument("--requirement", help="单个要求文件")
    parser.add_argument("--submission", help="单个稿件文件")
    parser.add_argument("--out", help="结果写入的 json 路径")
    parser.add_argument("--print", action="store_true", help="打印报告正文")
    parser.add_argument("--limit", type=int, default=None, help="只跑前 N 个 case")
    parser.add_argument(
        "--mode",
        choices=("two-stage", "baseline"),
        default="two-stage",
        help="two-stage=抽取/定位/判定三段式；baseline=单段 prompt 对照",
    )
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )

    if args.case_dir:
        runs = asyncio.run(
            run_case_dir(pathlib.Path(args.case_dir), limit=args.limit, mode=args.mode)
        )
    elif args.requirement and args.submission:
        runs = [
            asyncio.run(
                run_one(
                    pathlib.Path(args.requirement),
                    pathlib.Path(args.submission),
                    mode=args.mode,
                )
            )
        ]
    else:
        parser.error("需要 --case-dir，或同时提供 --requirement 与 --submission")

    if args.print:
        for run in runs:
            print(f"\n===== {run.get('case_id')} =====")
            for row in run.get("rows") or []:
                print(f"{row['item_id']}: {row['verdict']}（{row['coverage']}）{row['desc']}")

    if args.out:
        out_path = pathlib.Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(runs, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已写入 {out_path}（{len(runs)} 个 case）")

    return 0


if __name__ == "__main__":
    sys.exit(main())
