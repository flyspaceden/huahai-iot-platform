"""收费客户端的测试替身：计量、农事、后台的测试共用。"""

from __future__ import annotations

import threading

from huahai_billing.client import Decision


class Recorder:
    """记下每一次 authorize / report 的全部参数，authorize 永远放行。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.authorized: list[tuple] = []
        self.authorize_calls: list[dict] = []
        self.reports: list[tuple] = []
        self.report_calls: list[dict] = []

    def authorize(self, key, *, tenant_id, object_ids, model) -> Decision:
        with self._lock:
            self.authorized.append((key, tenant_id, list(object_ids), model))
            self.authorize_calls.append(
                {"key": key, "tenant_id": tenant_id, "object_ids": list(object_ids), "model": model}
            )
        return Decision(True, "METER_ONLY", None, True)

    def report(self, key, *, tenant_id, object_ids, model, outcome, usage, occurred_at=None) -> bool:
        with self._lock:
            self.reports.append((key, outcome, usage))
            self.report_calls.append(
                {
                    "key": key,
                    "tenant_id": tenant_id,
                    "object_ids": list(object_ids),
                    "model": model,
                    "outcome": outcome,
                    "usage": usage,
                    "occurred_at": occurred_at,
                }
            )
        return True


class Exploding:
    """authorize / report 都抛异常，用来证明计量故障不影响模型调用。"""

    def authorize(self, *args, **kwargs):
        raise RuntimeError("billing authorize exploded")

    def report(self, *args, **kwargs):
        raise RuntimeError("billing report exploded")
