"""指标计算：对一次检查结果算 4 个指标，并支持两次运行对比。

用法：
    # 单次运行
    python evals/compute_metrics.py --runs run_baseline.json

    # 两次对比（改进前 / 改进后）
    python evals/compute_metrics.py --baseline run_baseline.json --improved run_improved.json

输入 `run_*.json` 的结构与 `CheckResult.to_dict()` 一致：
    {"assignment_id": "...", "rows": [{item_id, source_quote, desc, verdict, evidence_quote, mandatory, ...}]}

输出：
    evals/out/metrics.json
    evals/out/metrics_table.md   （可直接贴进报告）
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
from dataclasses import dataclass, field
from typing import Any, Iterable

ROOT = pathlib.Path(__file__).resolve().parent
OUT_DIR = ROOT / "out"
VERDICTS = ("达标", "部分达标", "缺失", "不适用")


@dataclass
class CaseMetrics:
    case_id: str
    gold_total: int = 0
    predicted_total: int = 0
    matched: int = 0
    correct_verdict: int = 0
    mandatory_total: int = 0
    mandatory_missed: int = 0
    quotes_total: int = 0
    quotes_fabricated: int = 0
    details: list[dict[str, Any]] = field(default_factory=list)

    @property
    def recall(self) -> float:
        return self.matched / self.gold_total if self.gold_total else 0.0

    @property
    def miss_mandatory(self) -> float:
        return self.mandatory_missed / self.mandatory_total if self.mandatory_total else 0.0

    @property
    def agreement(self) -> float:
        return self.correct_verdict / self.matched if self.matched else 0.0

    @property
    def hallucination(self) -> float:
        return self.quotes_fabricated / self.quotes_total if self.quotes_total else 0.0


def normalize(text: str) -> str:
    """归一化：全半角统一、去空白与中文引号书名号（要求原文与 gold key 的写法常不一致）。"""
    lowered = (text or "").lower()
    pairs = (
        ("，", ","), ("。", "."), ("：", ":"), ("（", "("), ("）", ")"),
        ("「", ""), ("」", ""), ("《", ""), ("》", ""), ('"', ""), ("'", ""),
    )
    for src, dst in pairs:
        lowered = lowered.replace(src, dst)
    return re.sub(r"\s+", "", lowered)


def match_gold(predicted: list[dict], gold: list[dict]) -> dict[str, dict]:
    """把预测条目匹配到 gold 条目。

    优先按 source_quote 的包含关系匹配（要求的原文是固定的，最可靠）；
    退化为 desc 关键词匹配（gold 的 key 里出现的实词）。
    """
    mapping: dict[str, dict] = {}
    used: set[int] = set()

    for pred in predicted:
        quote = normalize(pred.get("source_quote", ""))
        for index, item in enumerate(gold):
            if index in used:
                continue
            gold_key = normalize(item.get("key", ""))
            if quote and gold_key and (gold_key in quote or quote in gold_key):
                mapping[pred["item_id"]] = item
                used.add(index)
                break

    for pred in predicted:
        if pred["item_id"] in mapping:
            continue
        desc = normalize(pred.get("desc", ""))
        quote = normalize(pred.get("source_quote", ""))
        for index, item in enumerate(gold):
            if index in used:
                continue
            keywords = [token for token in re.split(r"[、,，/]", item.get("key", "")) if len(token) >= 2]
            if any(normalize(token) and normalize(token) in desc for token in keywords):
                mapping[pred["item_id"]] = item
                used.add(index)
                break
            if any(normalize(token) and normalize(token) in quote for token in keywords):
                mapping[pred["item_id"]] = item
                used.add(index)
                break

    # 第三层：字符二元组重叠度（中文要求改写后整串匹配会失败，用 Dice 兜底）
    for pred in predicted:
        if pred["item_id"] in mapping:
            continue
        pred_text = normalize(pred.get("desc", "")) + normalize(pred.get("source_quote", ""))
        best_index, best_score = None, 0.0
        for index, item in enumerate(gold):
            if index in used:
                continue
            score = _dice(pred_text, normalize(item.get("key", "")))
            if score > best_score:
                best_index, best_score = index, score
        if best_index is not None and best_score >= 0.45:
            mapping[pred["item_id"]] = gold[best_index]
            used.add(best_index)

    return mapping


def _bigrams(text: str) -> set[str]:
    return {text[i : i + 2] for i in range(len(text) - 1)}


def _dice(left: str, right: str) -> float:
    """Dice 系数：2|A∩B| / (|A|+|B|)。用于衡量两段中文的用词重叠。"""
    a, b = _bigrams(left), _bigrams(right)
    if not a or not b:
        return 0.0
    return 2 * len(a & b) / (len(a) + len(b))


def evaluate(case_dir: pathlib.Path, run: dict) -> CaseMetrics:
    case_id = case_dir.name
    gold = json.loads((case_dir / "gold.json").read_text(encoding="utf-8"))
    submission = (case_dir / "submission.md").read_text(encoding="utf-8")
    # 与 pipeline 保持一致：系统看到的是「文件信息行 + 正文」，
    # 引文校验必须用同一份上下文，否则文件信息行里的引文会被误判为幻觉。
    submission_name = gold.get("submission_name", "submission.md")
    chars = len(re.sub(r"\s+", "", submission))
    context = f"【提交文件信息】文件名：{submission_name}；正文约 {chars} 字\n\n{submission}"
    normalized_submission = normalize(context)

    predicted = run.get("rows") or []
    metrics = CaseMetrics(case_id=case_id, gold_total=len(gold["items"]), predicted_total=len(predicted))

    mapping = match_gold(predicted, gold["items"])
    metrics.matched = len(mapping)

    for pred in predicted:
        gold_item = mapping.get(pred["item_id"])
        if gold_item is not None:
            if pred.get("verdict") == gold_item["verdict"]:
                metrics.correct_verdict += 1
            else:
                metrics.details.append(
                    {
                        "item_id": pred["item_id"],
                        "gold": gold_item["verdict"],
                        "pred": pred.get("verdict"),
                        "desc": pred.get("desc", "")[:40],
                    }
                )

        # 幻觉：给出的引文在稿件里找不到
        quote = normalize(pred.get("evidence_quote", ""))
        if quote:
            metrics.quotes_total += 1
            if quote not in normalized_submission:
                metrics.quotes_fabricated += 1

    for gold_item in gold["items"]:
        if gold_item.get("mandatory"):
            metrics.mandatory_total += 1
            hit = any(
                mapping.get(pred["item_id"]) is gold_item and pred.get("verdict") == "缺失"
                for pred in predicted
            )
            if gold_item["verdict"] == "缺失" and not hit:
                metrics.mandatory_missed += 1

    return metrics


def cohen_kappa(pairs: Iterable[tuple[str, str]], labels: tuple[str, ...] = VERDICTS) -> float:
    """Cohen's kappa：κ = (po - pe) / (1 - pe)。pairs 为 (gold, pred)。"""
    pairs = list(pairs)
    if not pairs:
        return 0.0
    total = len(pairs)
    observed = sum(1 for gold, pred in pairs if gold == pred) / total
    expected = 0.0
    for label in labels:
        gold_rate = sum(1 for gold, _ in pairs if gold == label) / total
        pred_rate = sum(1 for _, pred in pairs if pred == label) / total
        expected += gold_rate * pred_rate
    if expected >= 1.0:
        return 1.0
    return (observed - expected) / (1 - expected)


def aggregate(results: list[CaseMetrics], kappa: float) -> dict[str, float]:
    gold_total = sum(r.gold_total for r in results)
    matched = sum(r.matched for r in results)
    mand_total = sum(r.mandatory_total for r in results)
    mand_missed = sum(r.mandatory_missed for r in results)
    corrected = sum(r.correct_verdict for r in results)
    quotes = sum(r.quotes_total for r in results)
    fake = sum(r.quotes_fabricated for r in results)
    return {
        "cases": len(results),
        "recall": matched / gold_total if gold_total else 0.0,
        "miss_mandatory": mand_missed / mand_total if mand_total else 0.0,
        "agreement": corrected / matched if matched else 0.0,
        "kappa": kappa,
        "hallucination": fake / quotes if quotes else 0.0,
        "quotes": quotes,
        "gold_total": gold_total,
    }


def load_runs(spec: str) -> list[tuple[pathlib.Path, dict]]:
    """一个 spec 可以是一个 json 文件，也可以是「case 目录 => run.json 的列表」。"""
    path = pathlib.Path(spec)
    if path.is_dir():
        return [(path, json.loads(item.read_text(encoding="utf-8"))) for item in sorted(path.glob("*.json"))]
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return [(pathlib.Path(entry["case_id"]), entry) for entry in data]
    return [(path, data)]


def evaluate_all(spec: str) -> tuple[dict[str, float], list[CaseMetrics], list[tuple[str, str]]]:
    results: list[CaseMetrics] = []
    verdict_pairs: list[tuple[str, str]] = []

    for path, run in load_runs(spec):
        case_dir = path if path.is_dir() else (DATA_DIR / run.get("case_id", ""))
        if not (case_dir / "gold.json").exists():
            print(f"跳过 {case_dir}（没有 gold.json）", file=sys.stderr)
            continue
        metrics = evaluate(case_dir, run)
        results.append(metrics)
        gold = json.loads((case_dir / "gold.json").read_text(encoding="utf-8"))
        mapping = match_gold(run.get("rows") or [], gold["items"])
        for row in run.get("rows") or []:
            gold_item = mapping.get(row["item_id"])
            if gold_item:
                verdict_pairs.append((gold_item["verdict"], row.get("verdict", "")))

    return aggregate(results, cohen_kappa(verdict_pairs)), results, verdict_pairs


def markdown_table(rows: list[dict[str, Any]]) -> str:
    header = "| run | cases | Recall | Miss_mandatory | Agreement | kappa | Hallucination |"
    sep = "|---|---|---|---|---|---|---|"
    lines = [header, sep]
    for row in rows:
        lines.append(
            f"| {row['run']} | {row['cases']} | {row['recall']:.1%} | {row['miss_mandatory']:.1%} "
            f"| {row['agreement']:.1%} | {row['kappa']:.3f} | {row['hallucination']:.1%} |"
        )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="计算作业检查的四个指标")
    parser.add_argument("--runs", help="单次运行目录或 json")
    parser.add_argument("--baseline", help="改进前运行")
    parser.add_argument("--improved", help="改进后运行")
    args = parser.parse_args()

    if not args.runs and not (args.baseline and args.improved):
        parser.error("需要 --runs，或同时给 --baseline 与 --improved")

    rows: list[dict[str, Any]] = []
    details: dict[str, Any] = {}

    if args.runs:
        agg, results, _pairs = evaluate_all(args.runs)
        rows.append({"run": pathlib.Path(args.runs).name, **agg})
        details[pathlib.Path(args.runs).name] = [
            {
                "case_id": r.case_id,
                "recall": r.recall,
                "agreement": r.agreement,
                "hallucination": r.hallucination,
                "mismatches": r.details,
            }
            for r in results
        ]

    if args.baseline and args.improved:
        for label, spec in (("baseline", args.baseline), ("improved", args.improved)):
            agg, results, _pairs = evaluate_all(spec)
            rows.append({"run": label, **agg})
            details[label] = [
                {
                    "case_id": r.case_id,
                    "recall": r.recall,
                    "agreement": r.agreement,
                    "hallucination": r.hallucination,
                    "mismatches": r.details,
                }
                for r in results
            ]

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "metrics.json").write_text(
        json.dumps({"summary": rows, "per_case": details}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    table = markdown_table(rows)
    (OUT_DIR / "metrics_table.md").write_text(table + "\n", encoding="utf-8")
    print(table)
    print(f"\n已写入 {OUT_DIR / 'metrics.json'} 与 {OUT_DIR / 'metrics_table.md'}")
    return 0


DATA_DIR = ROOT / "data"

if __name__ == "__main__":
    raise SystemExit(main())
