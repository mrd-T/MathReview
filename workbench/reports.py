"""Class CSV export and printable student diagnostic report renderer."""

from __future__ import annotations

import csv
import html
import io
from typing import Any


def build_class_csv(bundle: dict[str, Any]) -> str:
    """Return UTF-8-BOM CSV string of class scores and review states."""
    assignment = bundle["assignment"]
    rubric = assignment["rubric"]
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf)

    headers = [
        "编号",
        "学生",
        "状态",
        "批改来源",
        "前10题",
        *[f"步骤{r['id']}:{r['label']}(/{r['max_score']})" for r in rubric],
        "第11题合计(/20)",
        f"总分(/{assignment['total_full_score']})",
        "复核版本",
        "报告状态",
        "订正建议",
    ]
    writer.writerow(headers)

    status_map = {"confirmed": "已确认", "pending_review": "待复核", "missing": "未交"}
    mode_map = {"live": "联网真批", "offline": "离线快演", "seed": "预设样卷"}

    for s in bundle["submissions"]:
        if s["status"] == "missing":
            writer.writerow(
                [s["student_code"], s["student_name"], "未交", "", "", *["" for _ in rubric], "", "", "", "未生成", ""]
            )
            continue
        rep_status = "已生成" if s["report_ready"] else ("已过期(需重生成)" if s["report_stale"] else "未生成")
        writer.writerow(
            [
                s["student_code"],
                s["student_name"],
                status_map.get(s["status"], s["status"]),
                mode_map.get(s["grading_mode"], s["grading_mode"]),
                s["base_score"],
                *s["step_scores"],
                s["step_total"],
                s["total_score"],
                f"v{s['version']}",
                rep_status,
                s["comment"],
            ]
        )
    return buf.getvalue()


def build_student_report_html(assignment: dict[str, Any], submission: dict[str, Any]) -> str:
    """Render an A4 print-ready personal diagnostic report for a confirmed submission."""
    e = html.escape
    rubric = assignment["rubric"]

    rows_html = "\n".join(
        f"""
        <tr>
          <td>0{r['id']} · {e(r['label'])}</td>
          <td>{e(submission['step_lines'][i])}</td>
          <td style="text-align:right;font-weight:700">{submission['step_scores'][i]} / {r['max_score']}</td>
        </tr>"""
        for i, r in enumerate(rubric)
    )

    img_block = (
        f'<div class="section"><h3>原卷留档</h3><img src="{e(submission["image_url"])}" alt="原卷图片"></div>'
        if submission.get("image_url")
        else ""
    )

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>{e(submission['student_name'])} · {e(assignment['title'])} 个人诊断报告</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; background: #eef3f5; color: #1a3040; font: 15px/1.65 "Microsoft YaHei", system-ui, sans-serif; }}
  .sheet {{ max-width: 820px; margin: 24px auto; background: #fff; padding: 36px 42px; border-radius: 12px; box-shadow: 0 4px 18px #102e3b14; }}
  .top {{ display: flex; justify-content: space-between; align-items: flex-start; border-bottom: 2px solid #102e3b; padding-bottom: 16px; }}
  .score {{ font: 700 40px Georgia, serif; color: #067868; }}
  .meta {{ color: #5b7284; font-size: 13px; }}
  .section {{ margin-top: 22px; }}
  h1 {{ font-size: 22px; margin: 4px 0; }}
  h3 {{ font-size: 16px; margin: 0 0 10px; color: #102e3b; }}
  table {{ width: 100%; border-collapse: collapse; }}
  th, td {{ border-bottom: 1px solid #dfe7ec; padding: 10px 8px; text-align: left; }}
  th {{ font-size: 13px; color: #5b7284; background: #f6fafb; }}
  aside {{ background: #f0f8f7; border-left: 4px solid #067868; padding: 12px 16px; border-radius: 4px; }}
  img {{ max-width: 100%; max-height: 420px; object-fit: contain; border: 1px solid #d9e2e7; border-radius: 6px; }}
  .actions {{ max-width: 820px; margin: 18px auto 0; display: flex; justify-content: flex-end; gap: 10px; }}
  button {{ border: 1px solid #067868; background: #067868; color: #fff; padding: 8px 16px; border-radius: 8px; cursor: pointer; font: inherit; }}
  @media print {{
    body {{ background: #fff; }}
    .actions {{ display: none; }}
    .sheet {{ margin: 0; box-shadow: none; border-radius: 0; padding: 12px 0; }}
  }}
</style>
</head>
<body>
  <div class="actions">
    <button onclick="window.print()">打印 / 另存为 PDF</button>
  </div>
  <div class="sheet">
    <div class="top">
      <div>
        <div class="meta">{e(assignment['class_name'])} · {e(assignment['subject'])}</div>
        <h1>{e(assignment['title'])} — 个人学情诊断报告</h1>
        <div class="meta">学生：{e(submission['student_name'])} · 终分锁定版本 v{submission['report_version']} · 更新于 {e(submission['updated_at'])}</div>
      </div>
      <div style="text-align:right">
        <div class="score">{submission['total_score']} <span style="font-size:18px;color:#607789">/ {assignment['total_full_score']}</span></div>
        <div class="meta">前 10 题 {submission['base_score']} 分 · 第 11 题 {submission['step_total']} / 20 分</div>
      </div>
    </div>

    <div class="section">
      <h3>第 11 题原题</h3>
      <p>{e(assignment['question_text'])}</p>
    </div>

    <div class="section">
      <h3>采分点得分明细</h3>
      <table>
        <thead><tr><th>采分点</th><th>学生作答摘录</th><th style="text-align:right">得分</th></tr></thead>
        <tbody>{rows_html}</tbody>
      </table>
    </div>

    <div class="section">
      <h3>教师订正建议</h3>
      <aside>{e(submission['comment'] or '请核对失分步骤并规范书写。')}</aside>
    </div>

    <div class="section">
      <h3>标准解析参考</h3>
      <p>{e(assignment['explain_text'])}</p>
    </div>

    {img_block}
  </div>
</body>
</html>
"""
