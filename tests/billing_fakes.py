"""收费客户端的测试替身：计量、农事、后台的测试共用。"""

from __future__ import annotations

import threading

from huahai_billing.client import Decision


class Recorder:
    """记下每一次 authorize / check / report 的全部参数。

    authorize / check 默认放行；设了 deny（原因码）就按 ENFORCE 拒绝，拒绝对象为请求里的全部对象。
    """

    def __init__(self, deny: str | None = None) -> None:
        self.deny = deny
        self._lock = threading.Lock()
        self.authorized: list[tuple] = []
        self.authorize_calls: list[dict] = []
        self.check_calls: list[dict] = []
        self.reports: list[tuple] = []
        self.report_calls: list[dict] = []

    def authorize(self, key, *, tenant_id, object_ids, model) -> Decision:
        with self._lock:
            self.authorized.append((key, tenant_id, list(object_ids), model))
            self.authorize_calls.append(
                {"key": key, "tenant_id": tenant_id, "object_ids": list(object_ids), "model": model}
            )
        return self._decision(object_ids)

    def check(self, *, feature, tenant_id, object_ids, timeout=None, system="IOT") -> Decision:
        with self._lock:
            self.check_calls.append(
                {"feature": feature, "tenant_id": tenant_id, "object_ids": list(object_ids), "system": system}
            )
        return self._decision(object_ids)

    def _decision(self, object_ids) -> Decision:
        if self.deny is None:
            return Decision(True, "METER_ONLY", None, True)
        return Decision(False, "ENFORCE", self.deny, True, tuple(str(item) for item in object_ids))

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
    """authorize / check / report 都抛异常，用来证明计量故障不影响模型调用。"""

    def authorize(self, *args, **kwargs):
        raise RuntimeError("billing authorize exploded")

    def check(self, *args, **kwargs):
        raise RuntimeError("billing check exploded")

    def report(self, *args, **kwargs):
        raise RuntimeError("billing report exploded")
