"""用《判定细则》校验 gold 标注，把"人工可判"的部分机械化。

用法：
    python evals/label_policy.py --data evals/data_real
    python evals/label_policy.py --data evals/data --data evals/data_real

目前能机械判的两类（其余需要人工复查）：
1. 字数类：要求里写了"不少于 N 字"，按去空白字符数比对 50%/100% 两档阈值；
2. 命名类：要求里写了"文件名"，按 submission_name 里是否有 8 位以上学号判断。

输出格式：`case / item_id / 细则要求 / gold 现值 / 建议`，退出码 1 表示有不一致。
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent

WORD_RE = re.compile(r"(?:不少于|至少|不低于|大于等于)\s*(\d+)\s*字")
ID_RE = re.compile(r"\d{8,}")


def word_verdict(actual: int, required: int) -> str:
    if actual >= required:
        return "达标"
    if actual >= required * 0.5:
        return "部分达标"
    return "缺失"


def check_case(case_dir: pathlib.Path) -> list[dict]:
    gold_path = case_dir / "gold.json"
    if not gold_path.exists():
        return []
    gold = json.loads(gold_path.read_text(encoding="utf-8"))
    submission = (case_dir / "submission.md").read_text(encoding="utf-8")
    chars = len(re.sub(r"\s+", "", submission))
    name = gold.get("submission_name", "")

    issues: list[dict] = []
    for item in gold.get("items", []):
        key = item.get("key", "")

        match = WORD_RE.search(key)
        if match and _is_whole_document_scope(key):
            required = int(match.group(1))
            expected = word_verdict(chars, required)
            if expected != item["verdict"]:
                issues.append(
                    {
                        "case": case_dir.name,
                        "item_id": item["item_id"],
                        "rule": f"字数 {chars}/{required} 字",
                        "gold": item["verdict"],
                        "suggest": expected,
                    }
                )
            continue
        if match and not _is_whole_document_scope(key):
            # 只统计某一节的字数（译文、摘要、附录），机械校验不可靠，留人工
            continue

        if "文件名" in key:
            expected = "达标" if ID_RE.search(name) else "缺失"
            if expected != item["verdict"]:
                issues.append(
                    {
                        "case": case_dir.name,
                        "item_id": item["item_id"],
                        "rule": f"文件名 {name!r}",
                        "gold": item["verdict"],
                        "suggest": expected,
                    }
                )
    return issues


def _is_whole_document_scope(key: str) -> bool:
    """这条字数要求是针对整篇文档，还是只针对某一节。

    只针对某一节时（译文/摘要/附录/正文某段），全文统计没有意义，必须人工判。
    """
    section_words = ("译文", "摘要", "附录", "问卷", "正文中", "报告中的", "某一节")
    if any(word in key for word in section_words):
        return False
    return any(word in key for word in ("报告", "论文", "说明书", "字数", "全长", "全文", "正文不少于"))


def collect_dirs(specs: list[str]) -> list[pathlib.Path]:
    dirs: list[pathlib.Path] = []
    for spec in specs:
        root = pathlib.Path(spec)
        if not root.is_absolute():
            # 允许 "evals/data"（相对项目根）与 "data"（相对 evals/）两种写法
            root = root if root.exists() else (ROOT.parent / spec if spec.startswith("evals") else ROOT / spec)
        if not root.is_dir():
            print(f"跳过不存在的目录：{root}", file=sys.stderr)
            continue
        dirs.extend(sorted(p for p in root.iterdir() if p.is_dir() and (p / "gold.json").exists()))
    return dirs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="按判定细则校验 gold")
    parser.add_argument("--data", action="append", required=True, help="数据目录，可重复")
    args = parser.parse_args(argv)

    all_issues: list[dict] = []
    for case_dir in collect_dirs(args.data):
        all_issues.extend(check_case(case_dir))

    if not all_issues:
        print("全部与细则一致")
        return 0

    print(f"发现 {len(all_issues)} 条与细则不一致：\n")
    for issue in all_issues:
        print(
            f"  {issue['case']:26s} {issue['item_id']:5s} {issue['rule']:28s} "
            f"gold={issue['gold']:5s} → 建议={issue['suggest']}"
        )
    return 1


if __name__ == "__main__":
    sys.exit(main())
