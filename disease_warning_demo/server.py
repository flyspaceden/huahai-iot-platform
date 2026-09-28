"""Loopback-only FastAPI server for an isolated, reproducible local warning demo."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from .domain import (
    Reading,
    evaluate_aquaculture_rules,
    evaluate_aquaculture_signals,
    evaluate_plant_rules,
    evaluate_plant_signals,
)
from .simulation import MAX_STEP, METRICS, SCENARIO_BY_ID, SCENARIOS, sample

STATIC = Path(__file__).parent / "static"
SCREEN_STATIC = Path(__file__).resolve().parents[1] / "dashboard" / "screen-aquaculture"


class ResetRequest(BaseModel):
    scenario_id: str
    seed: int = Field(default=42, ge=0, le=1_000_000)


class AdvanceRequest(BaseModel):
    steps: int = Field(default=1, ge=1, le=MAX_STEP)


class NoteRequest(BaseModel):
    note: str = Field(min_length=2, max_length=500)


class DemoRun:
    def __init__(self, scenario_id: str = "water_baseline", seed: int = 42):
        if scenario_id not in SCENARIO_BY_ID:
            raise ValueError("unknown scenario")
        self.run_id = uuid4().hex
        self.scenario_id = scenario_id
        self.scenario = SCENARIO_BY_ID[scenario_id]
        self.sector = self.scenario["sector"]
        self.seed = seed
        self.step = 0
        self.history: list[Reading] = []
        self.events: list[dict] = []
        self.tasks: list[dict] = []
        self.audit: list[dict] = []
        self.rules: list[dict] = []
        self.signals: list[dict] = []
        self.evidence = "unknown"
        self.parasite_evidence = "unknown"
        for tick in range(-23, 1):
            reading, self.evidence = sample(scenario_id, seed, tick)
            self.history.append(reading)
        self._evaluate()

    def _event(self, kind: str, key: str, label: str, severity: str, detail: str, task_text: str):
        active = next(
            (
                item
                for item in self.events
                if item["kind"] == kind and item["key"] == key and item["status"] == "OPEN"
            ),
            None,
        )
        now = self.history[-1].at.isoformat()
        if active:
            active["last_seen_at"] = now
            active["detail"] = detail
            return
        event_id = f"{self.run_id[:8]}-{len(self.events) + 1:03d}"
        event = {
            "id": event_id,
            "kind": kind,
            "key": key,
            "label": label,
            "severity": severity,
            "status": "OPEN",
            "first_seen_at": now,
            "last_seen_at": now,
            "detail": detail,
            "ack": None,
            "resolved_at": None,
        }
        self.events.append(event)
        self.audit.append({"at": now, "type": "event_opened", "event_id": event_id, "label": label})
        self.tasks.append(
            {
                "id": f"task-{event_id}",
                "event_id": event_id,
                "text": task_text,
                "status": "OPEN",
                "created_at": now,
                "completed_at": None,
            }
        )

    def _resolve_absent(self, present: set[tuple[str, str]], insufficient: set[tuple[str, str]]):
        now = self.history[-1].at.isoformat()
        for event in self.events:
            identity = event["kind"], event["key"]
            if event["status"] == "OPEN" and identity not in present and identity not in insufficient:
                event["status"] = "RESOLVED"
                event["resolved_at"] = now
                self.audit.append({"at": now, "type": "event_resolved", "event_id": event["id"]})

    def _evaluate(self):
        reading = self.history[-1]
        self.parasite_evidence = (
            "detected" if self.scenario_id == "water_parasite" and self.step >= 2 else "unknown"
        )
        self.rules = (
            evaluate_aquaculture_rules(self.history)
            if self.sector == "aquaculture"
            else evaluate_plant_rules(reading)
        )
        self.signals = (
            evaluate_aquaculture_signals(reading, self.evidence, self.parasite_evidence)
            if self.sector == "aquaculture"
            else evaluate_plant_signals(reading, self.evidence)
        )
        present: set[tuple[str, str]] = set()
        insufficient: set[tuple[str, str]] = set()
        for rule in self.rules:
            identity = "STANDARD", rule["id"]
            if rule["status"] == "breach":
                present.add(identity)
                self._event(
                    *identity,
                    rule["label"],
                    "标准条款不符合",
                    rule["detail"],
                    f"复核{rule['label']}的原始测量和采样条件",
                )
            elif rule["status"] == "insufficient":
                insufficient.add(identity)
        for signal in self.signals:
            identity = "MODEL", signal["id"]
            if signal["level"] == "high":
                present.add(identity)
                self._event(*identity, signal["title"], "调查建议", signal["reason"], signal["task"])
            elif signal["level"] == "insufficient":
                insufficient.add(identity)
            elif (self.evidence == "detected" and signal["id"] in {"khv", "tylcv"}) or (
                self.parasite_evidence == "detected" and signal["id"] == "parasite"
            ):
                # A later environmental improvement does not clear a positive test.
                present.add(identity)
        for key, quality in (reading.quality or {}).items():
            if quality != "GOOD":
                identity = "QUALITY", key
                present.add(identity)
                label = next((row[1] for row in METRICS[self.sector] if row[0] == key), key)
                self._event(
                    *identity,
                    f"{label}数据质量异常",
                    "数据待复核",
                    f"第{self.step}小时的模拟读数质量标记为{quality}，不参与正常或恢复判定。",
                    f"检查{label}传感器并重新采样",
                )
        self._resolve_absent(present, insufficient)

    def advance(self, steps: int):
        if self.step + steps > MAX_STEP:
            raise ValueError("scenario end")
        for _ in range(steps):
            self.step += 1
            reading, self.evidence = sample(self.scenario_id, self.seed, self.step)
            self.history.append(reading)
            self._evaluate()

    def acknowledge(self, event_id: str, note: str):
        event = next((item for item in self.events if item["id"] == event_id), None)
        if event is None:
            raise KeyError("unknown event")
        if event["ack"]:
            raise ValueError("already acknowledged")
        event["ack"] = {"at": datetime.now(UTC).isoformat(), "note": note}
        self.audit.append(
            {"at": event["ack"]["at"], "type": "event_acknowledged", "event_id": event_id, "note": note}
        )

    def complete_task(self, task_id: str, note: str):
        task = next((item for item in self.tasks if item["id"] == task_id), None)
        if task is None:
            raise KeyError("unknown task")
        if task["status"] == "DONE":
            raise ValueError("task already complete")
        task["status"] = "DONE"
        task["completed_at"] = datetime.now(UTC).isoformat()
        task["note"] = note
        self.audit.append(
            {"at": task["completed_at"], "type": "task_completed", "task_id": task_id, "note": note}
        )

    def payload(self) -> dict:
        current = self.history[-1]
        return {
            "run_id": self.run_id,
            "scenario": self.scenario,
            "seed": self.seed,
            "sector": self.sector,
            "step": self.step,
            "max_step": MAX_STEP,
            "observed_at": current.at.isoformat(),
            "source_type": "TEST_GENERATOR",
            "data_truth": "TEST_ONLY",
            "pathogen_evidence": self.evidence,
            "parasite_evidence": self.parasite_evidence,
            "host": "鲤鱼" if self.sector == "aquaculture" else "番茄",
            "unit": "演示池塘 1" if self.sector == "aquaculture" else "演示温室 1",
            "metrics": [
                {
                    "key": key,
                    "label": label,
                    "unit": unit,
                    "value": current.value(key),
                    "quality": (current.quality or {}).get(key, "GOOD"),
                }
                for key, label, unit in METRICS[self.sector]
            ],
            "rules": self.rules,
            "signals": self.signals,
            "events": self.events,
            "tasks": self.tasks,
            "trace": [
                {"at": item.at.isoformat(), "values": item.values, "quality": item.quality or {}}
                for item in self.history[-30:]
            ],
            "audit": self.audit,
            "scope_note": "仅展示已核对的首批标准条款，不构成该标准全部项目符合性结论。",
            "simulation_note": "每个演示采样代表随后一小时恒定状态；真实按小时采样不能证明连续24小时合规。",
        }


_lock = threading.RLock()
_run = DemoRun()
app = FastAPI(title="华海病害预警本地演示", docs_url=None, redoc_url=None)


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/assets/{filename}")
def asset(filename: str):
    if filename not in {"app.js", "styles.css"}:
        raise HTTPException(404)
    return FileResponse(STATIC / filename)


@app.get("/screen/")
def dashboard_preview():
    return FileResponse(SCREEN_STATIC / "index.html")


@app.get("/screen/{filename}")
def dashboard_asset(filename: str):
    path = SCREEN_STATIC / filename
    if (
        filename not in {entry.name for entry in SCREEN_STATIC.iterdir() if entry.is_file()}
        or not path.is_file()
    ):
        raise HTTPException(404)
    return FileResponse(path)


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
