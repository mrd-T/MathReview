"""朱批 ZhuPi · CLI 入口（异步版本）

三种使用方式：

1) 一步到位单卷（旧路径，依赖同名 sidecar JSON）
    python main.py --input data/samples/sample01.txt

2) 两段式：用预先确认的题目集批改 1 份学生卷
    python main.py --answers-json data/samples/sample01_answer.json \
                   --input data/samples/sample01_student.txt

3) 批量并发：1 套答案 + N 份学生卷
    python main.py --answers-json data/samples/sample01_answer.json \
                   --input data/samples/sample01_student.txt \
                   --input data/samples/sample02_student.txt
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from flow import create_batch_grade_flow, create_flow
from utils.config import OUTPUT_DIR, SAMPLES_DIR

async def run_single(input_path: str | Path) -> dict:
    """单卷一步到位（依赖 sidecar JSON 提供答案）"""
    flow = create_flow()
    shared: dict = {"input_path": str(input_path)}
    await flow.run_async(shared)
    return shared.get("final_output", {})


async def run_batch(answers_json: str | Path, student_paths: list[str]) -> dict[int, dict]:
    """批量批改：N 份学生卷并发"""
    template_data = json.loads(Path(answers_json).read_text(encoding="utf-8"))
    answers_template = template_data.get("questions", [])
    if not answers_template:
        raise ValueError(f"答案模板 JSON 中未找到 questions 字段：{answers_json}")

    flow = create_batch_grade_flow()
    shared: dict = {
        "answers_template": answers_template,
        "student_paths": [str(p) for p in student_paths],
        "_zhupi_batch_log_source": "cli",
    }
    await flow.run_async(shared)

    # 把 batch_results 中每份的 final_output 收齐
    batch_results: dict = shared.get("batch_results", {})
    return {idx: ctx.get("final_output", {}) for idx, ctx in batch_results.items()}


# ---------- 打印 ----------

def _print_one(label: str, result: dict) -> None:
    """以人类友好格式打印单份卷子的批改摘要"""
    print("\n" + "=" * 60)
    print(f" {label}")
    print("=" * 60)

    grade_results = result.get("grade_results", [])
    print(f"\n共 {len(grade_results)} 道题")
    for r in grade_results:
        flag = "[√]" if r.get("is_correct") else "[X]"
        print(
            f"  {flag} Q{r.get('qid')} [{r.get('type')}] "
            f"{r.get('score')}/{r.get('full_score')}  "
            f"conf={r.get('confidence')}  method={r.get('method')}"
        )

    review = result.get("review_queue", [])
    if review:
        print(f"\n人工复核队列：{[r.get('qid') for r in review]}")

    summary = (result.get("analysis_report") or {}).get("summary", {})
    if summary:
        print(
            f"\n总分 {summary.get('total_score', 0):.1f} / "
            f"{summary.get('total_full', 0):.1f}    "
            f"正确率 {summary.get('accuracy', 0):.0%}"
        )

    pie = (result.get("analysis_report") or {}).get("pie_path")
    bar = (result.get("analysis_report") or {}).get("bar_path")
    if pie:
        print(f"知识点饼图：{pie}")
    if bar:
        print(f"题型柱状图：{bar}")

    if result.get("overall_comment"):
        print("\n--- 总体评语 ---")
        print(result["overall_comment"])
    print("=" * 60)


# ---------- 入口 ----------

def main() -> None:
    parser = argparse.ArgumentParser(description="朱批 ZhuPi · CLI")
    parser.add_argument(
        "--input", "-i",
        action="append", default=None,
        help="输入文件路径（可重复使用以批量批改多份学生卷）",
    )
    parser.add_argument(
        "--answers-json", "-a", default=None,
        help="预先准备好的题目集 JSON 路径；指定后走两段式批改",
    )
    parser.add_argument(
        "--save-json", action="store_true",
        help="把结果保存到 data/output/result.json",
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true", help="启用 DEBUG 日志",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    inputs = args.input or [str(SAMPLES_DIR / "sample01.txt")]
    for ip in inputs:
        if not Path(ip).exists():
            print(f"错误：输入文件不存在 {ip}", file=sys.stderr)
            sys.exit(1)

    # 分支：两段式批量 vs 单卷一步到位
    if args.answers_json:
        if not Path(args.answers_json).exists():
            print(f"错误：答案模板不存在 {args.answers_json}", file=sys.stderr)
            sys.exit(1)
        results = asyncio.run(run_batch(args.answers_json, inputs))
        for idx, result in sorted(results.items()):
            _print_one(f"学生卷 #{idx} : {Path(inputs[idx]).name}", result)
        if args.save_json:
            out_file = OUTPUT_DIR / "batch_results.json"
            out_file.write_text(
                json.dumps(results, ensure_ascii=False, indent=2, default=str),
                encoding="utf-8",
            )
            print(f"\n完整结果已写入 {out_file}")
    else:
        result = asyncio.run(run_single(inputs[0]))
        _print_one("朱批批改结果摘要", result)
        if args.save_json:
            out_file = OUTPUT_DIR / "result.json"
            out_file.write_text(
                json.dumps(result, ensure_ascii=False, indent=2, default=str),
                encoding="utf-8",
            )
            print(f"\n完整结果已写入 {out_file}")


if __name__ == "__main__":
    main()
