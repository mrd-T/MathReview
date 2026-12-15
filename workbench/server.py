"""FastAPI backend for MathReview 2.0 Teacher Workbench Demo."""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel, Field

from utils.config import is_llm_mock, is_ocr_mock
from workbench import db, grading, reports

STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(title="MathReview 2.0 Teacher Workbench", version="0.2.0")


class Stroke(BaseModel):
    color: str = "#d04431"
    pts: list[list[float]] = Field(default_factory=list)


class ReviewUpdateRequest(BaseModel):
    step_scores: list[int]
    comment: str = ""
    ink: list[Stroke] = Field(default_factory=list)
    expected_version: int = 1
    operator: str = "teacher"


@app.on_event("startup")
def _startup() -> None:
    db.init_db()


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    html_path = STATIC_DIR / "index.html"
    return HTMLResponse(html_path.read_text(encoding="utf-8"))


@app.get("/api/health")
def health() -> dict[str, Any]:
    has_deepseek = bool(os.getenv("DEEPSEEK_API_KEY"))
    has_doubao = bool(os.getenv("DOUBAO_API_KEY"))
    ocr_mock = is_ocr_mock()
    llm_mock = is_llm_mock()
    llm_provider = "deepseek" if has_deepseek else ("doubao" if has_doubao else "offline")
    llm_model = (
        (os.getenv("DEEPSEEK_MODEL") or "deepseek-flash")
        if has_deepseek
        else (os.getenv("DOUBAO_MODEL") or "doubao-pro-4k" if has_doubao else "mock")
    )
    return {
        "status": "ok",
        "live_available": not (ocr_mock or llm_mock),
        "ocr_configured": not ocr_mock,
        "llm_configured": not llm_mock,
        "llm_provider": llm_provider,
        "llm_model": llm_model,
    }


@app.get("/api/assignments/{assignment_id}")
def get_assignment(assignment_id: str) -> dict[str, Any]:
    db.init_db()
    try:
        return db.get_assignment_bundle(assignment_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/submissions/{submission_id}")
def get_submission(submission_id: int) -> dict[str, Any]:
    db.init_db()
    try:
        return db.get_submission(submission_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.patch("/api/submissions/{submission_id}/review")
def patch_review(submission_id: int, req: ReviewUpdateRequest) -> dict[str, Any]:
    db.init_db()
    try:
        sub = db.save_review(
            submission_id,
            step_scores=req.step_scores,
            comment=req.comment,
            ink=[s.model_dump() for s in req.ink],
            expected_version=req.expected_version,
            operator=req.operator,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except db.VersionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    bundle = db.get_assignment_bundle(sub["assignment_id"])
    return {"submission": sub, "bundle": bundle}


@app.post("/api/assignments/{assignment_id}/reports/generate")
def post_generate_reports(assignment_id: str) -> dict[str, Any]:
    db.init_db()
    try:
        return db.generate_reports(assignment_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/assignments/{assignment_id}/reset")
def post_reset_demo(assignment_id: str) -> dict[str, Any]:
    db.init_db()
    if assignment_id != "hw-06":
        raise HTTPException(status_code=404, detail="Only demo assignment hw-06 can be reset")
    return db.reset_demo_data()


@app.post("/api/assignments/{assignment_id}/grade")
async def post_grade_submission(
    assignment_id: str,
    file: UploadFile = File(...),
    student_code: str = Form("07"),
    student_name: str = Form(""),
    base_score: int = Form(72),
    mode: str = Form("auto"),
) -> dict[str, Any]:
    db.init_db()
    try:
        bundle = db.get_assignment_bundle(assignment_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    orig_name = file.filename or "upload.txt"
    ext = Path(orig_name).suffix.lower() or ".txt"
    if ext not in {".png", ".jpg", ".jpeg", ".webp", ".txt"}:
        raise HTTPException(status_code=400, detail=f"暂不支持的文件类型：{ext}（请上传 PNG/JPG/WEBP 图片或 TXT 文本）")

    db.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    saved_name = f"{assignment_id}_{uuid.uuid4().hex[:10]}{ext}"
    saved_path = db.UPLOAD_DIR / saved_name
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="上传文件为空")
    saved_path.write_bytes(content)

    try:
        result = grading.grade_uploaded_submission(
            bundle["assignment"],
            saved_path,
            orig_name,
            mode=mode,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"批改失败：{exc}") from exc

    code = student_code.strip() or "07"
    name = student_name.strip() or f"{code} 号（现场上传）"
    clamped_base = max(0, min(int(bundle["assignment"]["base_full_score"]), int(base_score)))

    sub = db.create_or_update_graded_submission(
        assignment_id=assignment_id,
        student_code=code,
        student_name=name,
        base_score=clamped_base,
        step_scores=result["step_scores"],
        step_lines=result["step_lines"],
        step_statuses=result["step_statuses"],
        comment=result["comment"],
        image_path=str(saved_path) if ext in grading.IMAGE_EXTS else "",
        ocr_text=result["ocr_text"],
        grading_mode=result["grading_mode"],
        grading_meta=result["grading_meta"],
    )
    updated_bundle = db.get_assignment_bundle(assignment_id)
    return {"submission": sub, "bundle": updated_bundle}


@app.get("/api/assignments/{assignment_id}/export.csv")
def export_class_csv(assignment_id: str) -> Response:
    db.init_db()
    try:
        bundle = db.get_assignment_bundle(assignment_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    csv_text = reports.build_class_csv(bundle)
    return Response(
        content=csv_text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="MathReview_{assignment_id}_scores.csv"'},
    )


@app.get("/api/submissions/{submission_id}/report.html", response_class=HTMLResponse)
def get_student_report_html(submission_id: int) -> HTMLResponse:
    db.init_db()
    try:
        sub = db.get_submission(submission_id)
        bundle = db.get_assignment_bundle(sub["assignment_id"])
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    if not sub["report_ready"]:
        reason = (
            f"该生终分已更新至 v{sub['version']}，原报告（v{sub['report_version']}）已自动失效。请返回工作台重新点击「按确认分生成报告」。"
            if sub["report_stale"]
            else "该生答卷尚未确认或尚未生成报告，暂不对外展示。"
        )
        return HTMLResponse(
            content=f"<!doctype html><html lang='zh-CN'><meta charset='utf-8'><body style='font-family:sans-serif;padding:40px'><h2>报告暂不可用</h2><p>{reason}</p></body></html>",
            status_code=409,
        )

    return HTMLResponse(reports.build_student_report_html(bundle["assignment"], sub))


@app.get("/api/uploads/{filename}")
def get_upload(filename: str) -> FileResponse:
    safe_name = Path(filename).name
    target = db.UPLOAD_DIR / safe_name
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Uploaded file not found")
    return FileResponse(target)


if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("MATHREVIEW_WORKBENCH_PORT", "7865"))
    uvicorn.run("workbench.server:app", host="127.0.0.1", port=port, reload=False)
