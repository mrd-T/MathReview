"""FastAPI backend for MathReview 2.0 Teacher Workbench Demo."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from utils.config import is_llm_mock, is_ocr_mock
from workbench import db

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
