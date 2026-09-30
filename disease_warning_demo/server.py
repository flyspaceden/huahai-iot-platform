"""Loopback-only FastAPI server for an isolated, reproducible local warning demo."""

from __future__ import annotations

import threading
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from huahai_iot_admin.disease_demo_engine import DemoRun

from .simulation import MAX_STEP, SCENARIO_BY_ID, SCENARIOS

STATIC = Path(__file__).parent / "static"


class ResetRequest(BaseModel):
    scenario_id: str
    seed: int = Field(default=42, ge=0, le=1_000_000)


class AdvanceRequest(BaseModel):
    steps: int = Field(default=1, ge=1, le=MAX_STEP)


class NoteRequest(BaseModel):
    note: str = Field(min_length=2, max_length=500)


_lock = threading.RLock()
_run = DemoRun()
app = FastAPI(title="华海病害预警本地演示", docs_url=None, redoc_url=None)


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/screen/")
def legacy_local_preview_redirect():
    return RedirectResponse("http://127.0.0.1:4174/command-preview.html?scope=base")


@app.get("/assets/{filename}")
def asset(filename: str):
    if filename not in {"app.js", "styles.css"}:
        raise HTTPException(404)
    return FileResponse(STATIC / filename)


@app.get("/health")
def health():
    return {"status": "ok", "source_type": "TEST_GENERATOR"}


@app.get("/api/scenarios")
def scenarios():
    return {"scenarios": SCENARIOS}


@app.get("/api/state")
def state():
    with _lock:
        return _run.payload()


@app.post("/api/reset")
def reset(body: ResetRequest):
    global _run
    if body.scenario_id not in SCENARIO_BY_ID:
        raise HTTPException(422, "unknown scenario")
    with _lock:
        _run = DemoRun(body.scenario_id, body.seed)
        return _run.payload()


@app.post("/api/advance")
def advance(body: AdvanceRequest):
    with _lock:
        try:
            _run.advance(body.steps)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return _run.payload()


@app.post("/api/events/{event_id}/ack")
def ack(event_id: str, body: NoteRequest):
    with _lock:
        try:
            _run.acknowledge(event_id, body.note.strip())
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return _run.payload()


@app.post("/api/tasks/{task_id}/complete")
def complete(task_id: str, body: NoteRequest):
    with _lock:
        try:
            _run.complete_task(task_id, body.note.strip())
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return _run.payload()


@app.get("/api/export")
def export():
    with _lock:
        payload = _run.payload()
        payload["all_readings"] = [
            {
                "at": row.at.isoformat(),
                "values": row.values,
                "quality": row.quality or {},
                "source_type": "TEST_GENERATOR",
                "data_truth": "TEST_ONLY",
            }
            for row in _run.history
        ]
        return JSONResponse(
            payload, headers={"Content-Disposition": 'attachment; filename="huahai-disease-demo.json"'}
        )
