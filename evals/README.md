# 评测目录说明

## 目录结构

```
evals/
├── build_cases.py          生成 3 个示例 case（可重复运行）
├── compute_metrics.py      指标计算 + 两次运行对比
├── data/
│   └── {case_id}/
│       ├── requirement.md  老师的要求（纯文本，来自 docx/pdf 解析后的结果）
│       ├── submission.md   学生稿件
│       └── gold.json       人工标注真值：每条要求的正确判定
└── out/
    ├── metrics.json        指标明细（含逐条 mismatch）
    └── metrics_table.md    可直接贴进报告的 Markdown 表
```

`gold.json` 的字段：

```json
{
  "case_id": "case-01-missing-section",
  "description": "这份用例想测什么",
  "items": [
    {"item_id": "R7", "key": "测试与结果分析", "verdict": "缺失", "mandatory": true}
  ]
}
```

`key` 是匹配用的锚点：既可以是要求原文片段，也可以是要求的核心词。`compute_metrics.py` 先按
`source_quote` 包含关系匹配，匹配不到再用 `key` 里的实词匹配 `desc`。

## 三个示例 case

| case | 构造意图 | 期望系统表现 |
|---|---|---|
| case-01-missing-section | 没有「测试与结果分析」一节；参考文献只有 2 篇；文件名不合规 | 这几条判「缺失/部分达标」，其余达标 |
| case-02-format-violation | 文件名不含学号姓名；正文不足 2000 字；引用无正文标注 | 格式类判「缺失」，内容类达标 |
| case-03-compliant | 四章齐全、参考文献 3 篇、文件名规范 | 绝大多数达标；字数不足判「部分达标」 |

## 跑一次评测

```bash
# 1) 用你的检查入口跑 3 个 case，把结果存成 run_xxx.json（结构见下）
python -m assignment_cli --case-dir evals/data --out evals/out/run_baseline.json

# 2) 改进判定流程后，再跑一次
python -m assignment_cli --case-dir evals/data --out evals/out/run_improved.json

# 3) 对比两次运行
python evals/compute_metrics.py --baseline evals/out/run_baseline.json \
                                --improved evals/out/run_improved.json
```

`run_xxx.json` 的最小结构（`CheckResult.to_dict()` 的超集）：

```json
{"case_id": "case-03-compliant",
 "rows": [{"item_id": "R7", "desc": "测试与结果分析", "source_quote": "报告需包含「测试与结果分析」一节",
           "verdict": "达标", "mandatory": true, "evidence_quote": "## 测试与结果分析"}]}
```

## 指标解读模板（每个 200 字以内，可直接贴进报告）

**条目抽取召回率 Recall = |P ∩ G| / |G|**
> 衡量"老师写的要求，被系统拆出来了几成"。低于 80% 说明抽取阶段漏了要求，典型原因是要求写在同一段里、没有编号，模型把两条并成一条。高于 95% 时仍要看不丢弃率：如果丢弃率同时很高，说明系统靠"大量丢弃"换来了高精度，实际漏检藏在了丢弃项里。

**硬性漏检率 Miss_mandatory**
> 只在 `mandatory=true` 的条目上算，比总召回更贴近实际后果——漏一条硬性要求，作业可能直接被退回。这个值高于 10% 就不能上线，因为它意味着"系统说你没问题，但老师会扣分"，是预检工具最不能犯的错。

**与人工标注一致率 Agreement 与 Cohen's kappa**
> 一致率只看"判定相同"，kappa 扣掉了"碰巧相同"的部分。一致率 85% 但 kappa 0.4，说明两个标注者/系统与人的分布差异大，一致性主要来自"大部分条目都达标"这个偏斜。kappa ≥ 0.6 才算实质一致，报告里两个数都要给。

**幻觉率 Hallucination**
> 引文无法在稿件原文中定位的比例，直接反映"模型编造证据"的程度。这个指标的分子由脚本做归一化子串校验得出，不依赖人工。高于 5% 时，报告里的"原文定位"就不可信了，用户会开始怀疑每一条证据——这是预检工具信誉的底线。
