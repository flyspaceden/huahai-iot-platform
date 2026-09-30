"""Reusable, deterministic TEST_ONLY simulator for admin routes and local demo."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from .disease_demo_domain import (
    Reading,
    evaluate_aquaculture_rules,
    evaluate_aquaculture_signals,
    evaluate_plant_rules,
    evaluate_plant_signals,
)
from .disease_demo_scenarios import MAX_STEP, METRICS, SCENARIO_BY_ID, sample


class DemoRun:
    def __init__(self, scenario_id: str = "water_baseline", seed: int = 42, run_id: str | None = None):
        if scenario_id not in SCENARIO_BY_ID:
            raise ValueError("unknown scenario")
        self.run_id = run_id or uuid4().hex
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
                severity = (
                    "严重预警"
                    if rule["id"] == "gb_do_24h" and rule["evidence"].get("minimum", 3) < 3
                    else "标准条款不符合"
                )
                self._event(
                    *identity,
                    rule["label"],
                    severity,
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


def restore_demo_run(payload: dict) -> DemoRun:
    """Replay a stored TEST_ONLY run and retain operator-only demo notes."""
    if (
        not isinstance(payload, dict)
        or payload.get("source_type") != "TEST_GENERATOR"
        or payload.get("data_truth") != "TEST_ONLY"
        or not isinstance(payload.get("scenario"), dict)
        or not isinstance(payload.get("scenario", {}).get("id"), str)
        or not isinstance(payload.get("run_id"), str)
        or not isinstance(payload.get("seed"), int)
        or isinstance(payload.get("seed"), bool)
        or not isinstance(payload.get("step"), int)
        or isinstance(payload.get("step"), bool)
    ):
        raise ValueError("invalid demo snapshot")
    run = DemoRun(payload["scenario"]["id"], payload["seed"], payload["run_id"])
    if payload["step"] < 0 or payload["step"] > MAX_STEP:
        raise ValueError("invalid demo step")
    run.advance(payload["step"]) if payload["step"] else None
    stored_events = {item.get("id"): item for item in payload.get("events", []) if isinstance(item, dict)}
    for event in run.events:
        stored = stored_events.get(event["id"])
        if stored and stored.get("ack") is not None:
            event["ack"] = stored["ack"]
    stored_tasks = {item.get("id"): item for item in payload.get("tasks", []) if isinstance(item, dict)}
    for task in run.tasks:
        stored = stored_tasks.get(task["id"])
        if stored and stored.get("status") == "DONE":
            task.update(
                status="DONE",
                completed_at=stored.get("completed_at"),
                note=stored.get("note", ""),
            )
    lifecycle_audit = [
        item for item in payload.get("audit", [])
        if isinstance(item, dict) and item.get("type") in {"event_acknowledged", "task_completed"}
    ]
    run.audit.extend(lifecycle_audit)
    return run
