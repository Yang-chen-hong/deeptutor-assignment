# DeepTutor 扩展：作业要求检查（Assignment Checker）

在 [HKUDS/DeepTutor](https://github.com/HKUDS/DeepTutor) 基座上新增一条能力线：
**上传「老师的要求 + 我的完成稿」，逐条核对是否达标，输出带原文定位的检查报告**，
并把结果接回基座的记忆、出题、复习与提醒。

- 不改基座核心：新增代码全在 `deeptutor/assignment/` 子包 + 一个 `SKILL.md`
- 复用基座能力：LLM 走 `services/llm.complete`，调度走 `services/cron`，推送走 `partners/channels`
- 不引入新依赖：只用基座已有的 `pydantic`、`python-docx`、`pypdf`
- 全部中文：代码注释、日志、界面文案

## 目录

```
deeptutor-assignment/
├── extension/                      # 要拷进基座仓库的内容
│   ├── deeptutor/assignment/       # 新子包（8 个模块）
│   │   ├── schemas.py              # 数据结构 + 防幻觉校验
│   │   ├── requirement_extractor.py# 要求抽取（prompt 1）
│   │   ├── evidence_locator.py     # 证据定位（prompt 2）
│   │   ├── judge.py                # 逐条判定（prompt 3）
│   │   ├── report.py               # 三段式报告渲染
│   │   ├── pipeline.py             # 解析→抽取→定位→判定→报告
│   │   ├── intent.py               # 入口意图三分类
│   │   ├── learning_loop.py        # 记忆写入 + 补练 + 1/3/7 队列
│   │   └── reminders.py            # 截止提醒（基座 cron）
│   ├── deeptutor/skills/builtin/assignment-checker/SKILL.md
│   └── assignment_cli.py           # 命令行入口
├── docs/
│   ├── 01-方案书.md
│   └── 02-答辩预演.md
└── evals/
    ├── build_cases.py
    ├── compute_metrics.py
    ├── README.md
    └── data/{case-01,case-02,case-03}/
```

## 安装

```bash
# 1) 准备基座
git clone https://github.com/HKUDS/DeepTutor.git
cd DeepTutor
python -m venv .venv && .venv\Scripts\activate      # Windows
pip install -r requirements.txt

# 2) 把扩展拷进去（只新增文件，不覆盖任何基座文件）
xcopy /E /I ..\deeptutor-assignment\extension\deeptutor\assignment deeptutor\assignment
xcopy /E /I ..\deeptutor-assignment\extension\deeptutor\skills\builtin\assignment-checker deeptutor\skills\builtin\assignment-checker
copy ..\deeptutor-assignment\extension\assignment_cli.py .

# 3) 确认技能被基座识别
python -c "import pathlib; print([p.name for p in pathlib.Path('deeptutor/skills/builtin').iterdir()])"
# 期望能看到 assignment-checker
```

## 配置

沿用基座已有的 provider 配置，**不需要新增任何环境变量**：

```bash
# 基座原有的 .env（示例见 .env.example）
DEEPTUTOR_PROVIDER=deepseek
DEEPTUTOR_API_KEY=sk-xxxx
DEEPTUTOR_MODEL=deepseek-chat
```

作业检查会调用三次 `services/llm.complete`（抽取 / 定位 / 判定），模型与基座其余功能一致。

## 跑通最小流程

```bash
# A. 单份检查（会打印逐条结论）
python assignment_cli.py ^
  --requirement evals/data/case-01-missing-section/requirement.md ^
  --submission  evals/data/case-01-missing-section/submission.md ^
  --print

# B. 一批 case 跑成评测输入
python assignment_cli.py --case-dir evals/data --out evals/out/run_improved.json

# C. 算指标（对比 baseline 与 improved）
python evals/compute_metrics.py ^
  --baseline evals/out/run_baseline.json ^
  --improved evals/out/run_improved.json
# 产出 evals/out/metrics.json 与 evals/out/metrics_table.md
```

在对话里触发（基座 Web / IM 均可）：

> 用户：这是老师的要求（附 requirement.pdf），这是我的报告（附 report.docx），帮我看看还差什么。
>
> 助手：共 8 条要求，达标 4 条（50%）。有 3 条硬性要求缺失（R1、R2、R7），建议先补这些。完整报告见附件。

## 基座接口确认状态

标「需确认」的接口都做了本地兜底，未确认也能跑通，只是少一层基座集成：

| 接口 | 状态 | 确认方法 |
|---|---|---|
| `services/llm.complete` | ✅ 已确认 | `deeptutor/services/llm/__init__.py` 顶部用法示例 |
| `services/cron`: `get_cron_service` / `CronService.add_job` / `CronSchedule` / `CronOwner` | ✅ 已确认 | `deeptutor/services/cron/service.py:235`、`:454` |
| 技能目录 `skills/builtin/<name>/SKILL.md` | ✅ 已确认 | `deeptutor/skills/builtin/skill-creator/SKILL.md` |
| `tools/partner_memory.py::PartnerMemorizeTool` 调用参数 | ⚠️ 需确认 | 读该类的 `run`/`__call__` 签名；当前用本地 JSON 兜底 |
| `learning/scheduler.py::SpacedRepetitionScheduler.schedule_review` 入参 | ⚠️ 需确认 | 读该方法签名（需 `RepetitionState` 还是 `LearningProgress`） |
| `capabilities/ask_questions` 最小调用入口 | ⚠️ 需确认 | 它是 `TurnCapability`，需确认能否脱离对话回合直接驱动 |

## 实测结果（deepseek-chat）

| 数据集 | run | Recall | Miss_mandatory | Agreement | kappa | Hallucination |
|---|---|---|---|---|---|---|
| v1（3 份，数据库课设） | baseline | 100.0% | 0.0% | 66.7% | 0.519 | 0.0%* |
| v1（3 份） | two-stage | 100.0% | 0.0% | **79.2%** | **0.690** | 0.0% |
| v2（12 份，12 个专业） | baseline | 82.8% | 5.2% | 57.3% | 0.347 | 0.0%* |
| v2（12 份） | **two-stage** | **88.8%** | **2.6%** | **75.7%** | **0.596** | 0.0% |

\* baseline 不产出引文，其幻觉率不可比。两组数据的结构与逐 case 分析见
`docs/03-实验结果.md` 与 `docs/05-构造集v2评测.md`。

## 与基座的关系（一句话）

基座判"答案对不对"，本扩展判"作业达不达标"——输入从标准答案变成要求文档，
输出从对错变成逐条覆盖度与可定位证据，其余全部复用基座。

改动清单与验证步骤见 `docs/04-集成说明.md`；实测数据见 `docs/03-实验结果.md`。
