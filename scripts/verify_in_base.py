"""在 DeepTutor 基座环境里验证我们的扩展能跑通。

用法（在基座仓库根目录，用基座的 venv）：
    .venv\\Scripts\\python D:\\...\\verify_in_base.py

它做三件事：
1. 导入基座的 `deeptutor.services.llm`，证明基座服务可用；
2. 导入我们的 `deeptutor.assignment`（已提交进基座仓库），证明扩展可加载；
3. 用基座里的 evals 数据跑一个案例，证明整条链路在基座环境下可执行。
"""

from __future__ import annotations

import asyncio
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent
BASE = pathlib.Path(r"D:\Backup\Documents\deepseek-harness\deeptutor")
CASE = BASE / "evals" / "data_real" / "real-02-law-case"


async def main() -> int:
    print("1) 基座 LLM 服务：", end="")
    from deeptutor.services.llm import complete  # noqa: F401

    print("OK")

    print("2) 我们的扩展包：", end="")
    from deeptutor.assignment import run_check

    print("OK")

    print("3) 跑一个案例：", end="", flush=True)
    requirement = (CASE / "requirement.md").read_text(encoding="utf-8")
    submission = (CASE / "submission.md").read_text(encoding="utf-8")
    result = await run_check(
        requirement, submission, submission_name="案例分析报告_终稿.docx", assignment_id="real-02"
    )
    rows = result.to_dict()["rows"]
    missing = [r["item_id"] for r in rows if r["verdict"] == "缺失"]
    print(f"OK（{len(rows)} 条要求，缺失 {len(missing)} 条：{missing[:5]}）")
    print("\n报告前 6 行：")
    for line in result.markdown.splitlines()[:6]:
        print("  ", line)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
