"""作业检查演示服务：单页上传/选例 → 出报告。

只依赖 FastAPI + markdown（不依赖基座那套 provider 栈），
通过环境变量复用 DeepSeek 的 key 做真实检查。

用法：
    set DEEPTUTOR_ASSIGNMENT_API_KEY=...
    set DEEPTUTOR_ASSIGNMENT_BASE_URL=https://api.deepseek.com/v1
    set DEEPTUTOR_ASSIGNMENT_MODEL=deepseek-chat
    python demo/server.py --port 8100
"""

from __future__ import annotations

import argparse
import html
import json
import pathlib
import re
import sys
import tempfile
import traceback
from typing import Any

from fastapi import FastAPI, File, Form, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse

PROJECT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT / "extension"))

from deeptutor.assignment import DocumentParseError, parse_document, run_check  # noqa: E402
from deeptutor.assignment.learning_loop import run_learning_loop  # noqa: E402
from deeptutor.assignment.reminders import parse_deadline  # noqa: E402

DATA_DIR = PROJECT / "evals" / "data_real"
FALLBACK_DIR = PROJECT / "evals" / "data"

app = FastAPI(title="作业要求检查演示")


def _markdown_to_html(text: str) -> str:
    """自带一个够用的 Markdown 渲染器（标题/表格/列表/引用/粗体）。

    不用第三方库的原因：演示环境装依赖经常失败，而这个报告的语法是我们自己生成的，
    只需要支持有限几种结构，自己渲染更可控。
    """
    lines = (text or "").splitlines()
    out: list[str] = []
    index = 0
    in_list = False

    def close_list() -> None:
        nonlocal in_list
        if in_list:
            out.append("</ul>")
            in_list = False

    while index < len(lines):
        line = lines[index].rstrip()

        if not line.strip():
            close_list()
            index += 1
            continue

        if line.startswith("|") and index + 1 < len(lines) and set(lines[index + 1].replace("|", "").strip()) <= {"-", " ", ":"}:
            close_list()
            header = [c.strip() for c in line.strip("|").split("|")]
            out.append("<table><thead><tr>" + "".join(f"<th>{_inline(c)}</th>" for c in header) + "</tr></thead><tbody>")
            index += 2
            while index < len(lines) and lines[index].strip().startswith("|"):
                cells = [c.strip() for c in lines[index].strip().strip("|").split("|")]
                out.append("<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in cells) + "</tr>")
                index += 1
            out.append("</tbody></table>")
            continue

        heading = re.match(r"^(#{1,6})\s+(.*)$", line)
        if heading:
            close_list()
            level = len(heading.group(1))
            out.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
            index += 1
            continue

        if line.startswith("> "):
            close_list()
            out.append(f"<blockquote>{_inline(line[2:])}</blockquote>")
            index += 1
            continue

        item = re.match(r"^\s*(?:[-*]|\d+\.)\s+(.*)$", line)
        if item:
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{_inline(item.group(1))}</li>")
            index += 1
            continue

        if line.strip() == "---":
            close_list()
            out.append("<hr>")
            index += 1
            continue

        close_list()
        out.append(f"<p>{_inline(line)}</p>")
        index += 1

    close_list()
    return "\n".join(out)


def _inline(text: str) -> str:
    """处理粗体、行内代码与 HTML 转义。"""
    escaped = html.escape(text)
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"`(.+?)`", r"<code>\1</code>", escaped)
    return escaped


def _resolve_case(case_id: str) -> pathlib.Path:
    """case_id 形如 data_real/xxx 或 data/xxx；也容忍只给目录名。"""
    if "/" in case_id:
        prefix, name = case_id.split("/", 1)
        root = DATA_DIR if prefix == "data_real" else FALLBACK_DIR
    else:
        name = case_id
        root = DATA_DIR if (DATA_DIR / name).is_dir() else FALLBACK_DIR
    target = root / name
    if not (target / "gold.json").exists():
        raise FileNotFoundError(f"找不到案例：{case_id}")
    return target


def _list_cases() -> list[dict[str, str]]:
    cases: list[dict[str, str]] = []
    for root in (DATA_DIR, FALLBACK_DIR):
        if not root.is_dir():
            continue
        for case_dir in sorted(p for p in root.iterdir() if p.is_dir()):
            gold_path = case_dir / "gold.json"
            if not gold_path.exists():
                continue
            try:
                gold = json.loads(gold_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                continue
            cases.append(
                {
                    "id": f"{root.name}/{case_dir.name}",
                    "label": f"{gold.get('major') or '示例'} · {case_dir.name}",
                    "count": str(len(gold.get("items", []))),
                }
            )
    return cases


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return PAGE


@app.get("/api/cases")
def api_cases() -> dict[str, Any]:
    return {"cases": _list_cases()}


@app.post("/api/check")
async def api_check(
    case_id: str = Form(""),
    with_learning: str = Form("true"),
    requirement: UploadFile | None = File(None),
    submission: UploadFile | None = File(None),
) -> JSONResponse:
    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="demo-"))
    try:
        if case_id:
            base = _resolve_case(case_id)
            requirement_text = (base / "requirement.md").read_text(encoding="utf-8")
            submission_text = (base / "submission.md").read_text(encoding="utf-8")
            gold = json.loads((base / "gold.json").read_text(encoding="utf-8"))
            submission_name = gold.get("submission_name") or "submission.md"
            source = case_id
        else:
            if requirement is None or submission is None:
                return JSONResponse({"ok": False, "error": "请选择示例案例，或同时上传要求与稿件"}, status_code=400)
            requirement_text = _save_and_parse(requirement, tmpdir)
            submission_text = _save_and_parse(submission, tmpdir)
            submission_name = submission.filename or "submission"
            source = "上传文件"

        result = await run_check(
            requirement_text,
            submission_text,
            submission_name=submission_name,
            assignment_id=pathlib.Path(case_id).name or "upload",
        )
        payload = result.to_dict()
        rows = payload["rows"]
        missing_mandatory = [r for r in rows if r["verdict"] == "缺失" and r["mandatory"]]
        passed = [r for r in rows if r["verdict"] == "达标"]
        total = len(rows)

        body: dict[str, Any] = {
            "ok": True,
            "source": source,
            "summary": {
                "total": total,
                "pass_rate": round(len(passed) / total, 3) if total else 0,
                "missing_mandatory": len(missing_mandatory),
                "risk": "高" if missing_mandatory else ("中" if len(rows) - len(passed) >= 2 else "低"),
                "deadline": result.rubric.deadline,
            },
            "html": _markdown_to_html(result.markdown),
            "markdown": result.markdown,
            "rows": rows,
        }

        if with_learning == "true":
            try:
                loop = await run_learning_loop(result.report, user_id="demo")
                body["learning"] = loop.to_dict()
            except Exception as exc:  # noqa: BLE001
                body["learning"] = {"error": str(exc)}

        if result.rubric.deadline:
            due = parse_deadline(result.rubric.deadline)
            body["reminder"] = {
                "deadline": result.rubric.deadline,
                "parsed": due.strftime("%Y-%m-%d %H:%M") if due else None,
            }
        return JSONResponse(body)
    except DocumentParseError as exc:
        return JSONResponse({"ok": False, "error": f"文档解析失败：{exc}"}, status_code=400)
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        return JSONResponse({"ok": False, "error": f"检查失败：{exc}"}, status_code=500)
    finally:
        # 清理是尽力而为：Windows 上临时目录偶发被占用，不能让它盖掉真实报错
        try:
            for item in tmpdir.glob("*"):
                item.unlink(missing_ok=True)
            tmpdir.rmdir()
        except OSError:
            pass


def _save_and_parse(upload: UploadFile, tmpdir: pathlib.Path) -> str:
    suffix = pathlib.Path(upload.filename or "x.md").suffix or ".md"
    target = tmpdir / f"upload{suffix}"
    target.write_bytes(upload.file.read())
    return parse_document(target)


PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>作业要求检查 · 演示</title>
<style>
:root{--bg:#0f1115;--card:#181b22;--line:#2a2f3a;--fg:#e6e8ee;--dim:#9aa4b2;--ok:#3ddc84;--warn:#ffb020;--bad:#ff5c5c;--acc:#5b8cff}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.7 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
.wrap{max-width:1100px;margin:0 auto;padding:32px 20px 80px}
h1{font-size:24px;margin:0 0 6px}
.sub{color:var(--dim);font-size:13px;margin-bottom:24px}
.panel{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:20px}
.row{display:flex;gap:14px;flex-wrap:wrap;align-items:flex-end}
label{display:block;font-size:12px;color:var(--dim);margin-bottom:6px}
select,input[type=file]{background:#0d0f13;color:var(--fg);border:1px solid var(--line);border-radius:9px;padding:9px 11px;font-size:13px;min-width:230px}
button{background:var(--acc);color:#fff;border:0;border-radius:9px;padding:11px 20px;font-size:14px;cursor:pointer}
button:disabled{opacity:.5;cursor:default}
.hint{color:var(--dim);font-size:12px;margin-top:10px}
.cards{display:flex;gap:12px;flex-wrap:wrap;margin:18px 0}
.card{flex:1;min-width:150px;background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px}
.card .k{font-size:12px;color:var(--dim)}
.card .v{font-size:24px;font-weight:600;margin-top:4px}
.report{background:#fff;color:#111;border-radius:12px;padding:26px 30px;margin-top:8px;overflow:auto}
.report table{border-collapse:collapse;width:100%;font-size:13px;margin:12px 0}
.report th,.report td{border:1px solid #d5d9e0;padding:7px 9px;text-align:left;vertical-align:top}
.report th{background:#f2f4f8}
.report h1{font-size:21px;color:#111}
.report h2{font-size:17px;margin-top:22px;border-bottom:1px solid #e3e6ec;padding-bottom:5px}
.report code{background:#f2f4f8;padding:1px 4px;border-radius:4px}
.err{color:var(--bad);white-space:pre-wrap}
.spin{display:inline-block;width:12px;height:12px;border:2px solid #fff6;border-top-color:#fff;border-radius:50%;animation:s .7s linear infinite;margin-right:6px}
@keyframes s{to{transform:rotate(360deg)}}
</style></head><body><div class="wrap">
<h1>作业要求检查</h1>
<div class="sub">上传「老师的要求 + 你的完成稿」，逐条对照，出带原文定位的检查报告</div>

<div class="panel">
  <div class="row">
    <div>
      <label>选择示例（12 个专业）</label>
      <select id="case"><option value="">— 不用示例，我自己上传 —</option></select>
    </div>
    <div>
      <label>要求文件（docx / pdf / md / txt）</label>
      <input type="file" id="req" accept=".docx,.pdf,.md,.txt">
    </div>
    <div>
      <label>我的稿件</label>
      <input type="file" id="sub" accept=".docx,.pdf,.md,.txt">
    </div>
    <button id="go">开始检查</button>
  </div>
  <div class="hint">示例案例自带人工标注真值，用来演示判定效果；上传模式会用真实文件名参与「命名规范」判定。</div>
</div>

<div id="status" class="hint"></div>
<div id="cards" class="cards"></div>
<div id="extra" class="panel" style="display:none;margin-bottom:16px"></div>
<div id="out" class="report" style="display:none"></div>
</div>
<script>
const $ = id => document.getElementById(id);
fetch('/api/cases').then(r=>r.json()).then(d=>{
  const sel=$('case');
  d.cases.forEach(c=>{const o=document.createElement('option');o.value=c.id;o.textContent=c.label+`（${c.count} 条要求）`;sel.appendChild(o);});
});
$('go').onclick = async () => {
  const btn=$('go'); btn.disabled=true; btn.innerHTML='<span class="spin"></span>检查中…';
  $('status').textContent='正在解析与判定，约 20–60 秒…';
  $('out').style.display='none'; $('cards').innerHTML='';
  try{
    const fd=new FormData();
    fd.append('case_id',$('case').value);
    fd.append('with_learning','true');
    if($('req').files[0]) fd.append('requirement',$('req').files[0]);
    if($('sub').files[0]) fd.append('submission',$('sub').files[0]);
    const r=await fetch('/api/check',{method:'POST',body:fd});
    const j=await r.json();
    if(!j.ok){ $('status').innerHTML='<span class="err">'+j.error+'</span>'; return; }
    const s=j.summary;
    $('cards').innerHTML=`
      <div class="card"><div class="k">检查条目</div><div class="v">${s.total}</div></div>
      <div class="card"><div class="k">达标率</div><div class="v">${Math.round(s.pass_rate*100)}%</div></div>
      <div class="card"><div class="k">硬性要求缺失</div><div class="v" style="color:${s.missing_mandatory?'var(--bad)':'var(--ok)'}">${s.missing_mandatory}</div></div>
      <div class="card"><div class="k">风险等级</div><div class="v">${s.risk}</div></div>`;
    $('out').innerHTML=j.html; $('out').style.display='block';
    const L=j.learning||{};
    if((L.questions||[]).length){
      const qs=L.questions.map((q,i)=>`<li style="margin:8px 0"><b>补练 ${i+1}.</b> ${q.question}<div class="hint">参考答案要点：${q.answer_hint||'—'}　知识点：${q.knowledge_point||'—'}</div></li>`).join('');
      const days=[...new Set((L.review_queue||[]).map(r=>r.offset_days))].sort((a,b)=>a-b).join(' / ');
      $('extra').innerHTML=`<div style="font-size:13px;color:var(--dim);margin-bottom:8px">检查结果已接回学习闭环：${L.weak_points.length} 个薄弱项 → ${L.questions.length} 道补练题 → 复习队列（第 ${days} 天）</div><ul style="margin:0;padding-left:18px">${qs}</ul>`;
      $('extra').style.display='block';
    } else { $('extra').style.display='none'; }
    $('status').textContent='来源：'+j.source+(s.deadline?`　截止：${s.deadline}`:'');
  }catch(e){ $('status').innerHTML='<span class="err">'+e+'</span>'; }
  finally{ btn.disabled=false; btn.textContent='开始检查'; }
};
</script></body></html>"""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8100)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    import uvicorn

    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
