"""Real worker/provider protocol, scripted transaction replies, no DB or outbound HTTP.

_prepare/_authorize/_auto_item and item_rows are explicit boundary substitutes here.
These tests prove transaction/call sequencing, not SQL claim eligibility, IAM/RLS or
unit creation/CAS; those remain the separate PostgreSQL rehearsal's responsibility.
"""

import base64
import hashlib
import json
from collections import deque
from copy import deepcopy
from dataclasses import dataclass, replace
from types import SimpleNamespace
from uuid import uuid4

import pytest
from billing_fakes import Recorder

from huahai_billing import meter
from huahai_billing.client import CallKey
from huahai_iot_farm import pond_map_worker as worker
from huahai_iot_farm.billing_meter import farm_usage
from huahai_iot_farm.pond_map_provider import PROCESSING_VERSION, PondMapVisionProvider
from huahai_iot_farm.repository import FarmError, serializable


@pytest.mark.parametrize(
    "provider_code", ["POND_MAP_BAILIAN_V1", "POND_MAP_RESPONSES_V1", "SYNTHETIC_POND_ONLY"]
)
@pytest.mark.parametrize("existing_area", [None, "18", "16"])
def test_every_provider_requires_human_confirmation_even_for_clear_saved_result(
    monkeypatch, existing_area, provider_code
):
    item = {"state": "NEEDS_REVIEW", "normalized_code": "143", "reason_codes": [],
            "area_value": "18", "area_unit": "亩", "version": 1}
    existing = ({"unit_id": "existing", "unit_type": "POND", "area_value": existing_area,
                 "area_unit": "亩"} if existing_area else None)
    updates, decisions = [], []

    def one(sql, parameters):
        if sql.startswith("SELECT * FROM farm.pond_map_items"):
            return item
        assert sql.startswith("UPDATE farm.pond_map_items")
        updates.append(parameters)
        return {**item, "state": parameters[0]}

    def execute(sql, _parameters):
        assert sql.startswith("SELECT pg_advisory_xact_lock"), "formal data writes are forbidden"

    tx = SimpleNamespace(org="company", actor="actor", one=one, execute=execute,
                         insert=lambda table, row: decisions.append((table, row)))
    monkeypatch.setattr(worker, "_authorize", lambda *_: {"station_id": "base", "default_group_id": "group"})
    monkeypatch.setattr(worker.maps, "matched_unit", lambda *_: existing)
    monkeypatch.setattr(worker.maps, "groups", lambda *_: pytest.fail("quality gate must precede create"))
    monkeypatch.setattr(worker.maps, "_new_unit", lambda *_: pytest.fail("must not create a unit"))
    worker._auto_item(tx, {"job_id": "job", "provider_code": provider_code}, "item")
    assert len(updates) == len(decisions) == 1
    assert updates[0][0] == "NEEDS_REVIEW"
    assert "USER_CONFIRMATION_REQUIRED" in updates[0][2].obj
    assert updates[0][1] == ("existing" if existing_area else None)
    assert ("AREA_CONFLICT" in updates[0][2].obj) is (existing_area == "16")
    assert decisions[0][1]["decision"] == "AUTO_EVALUATE"
    assert decisions[0][0] == "pond_map_decisions"


@pytest.mark.parametrize(
    "state", ["AUTO_CREATED", "MATCHED", "CREATED", "CORRECTED", "KEPT_EXISTING", "IGNORED"]
)
def test_saved_historical_decisions_are_not_rewritten_by_new_manual_policy(monkeypatch, state):
    tx = SimpleNamespace(org="company", one=lambda *_: {"state": state})
    monkeypatch.setattr(worker, "_authorize", lambda *_: {"station_id": "base"})
    monkeypatch.setattr(
        worker.maps, "matched_unit", lambda *_: pytest.fail("historical item must stay unchanged")
    )
    worker._auto_item(tx, {"job_id": "job", "provider_code": "POND_MAP_RESPONSES_V1"}, "item")


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jZQAAAABJRU5ErkJggg=="
)
SHA = hashlib.sha256(PNG).hexdigest()


class StopAfterWait:
    def __init__(self):
        self.stopped = False
        self.waits = []

    def is_set(self):
        return self.stopped

    def set(self):
        self.stopped = True

    def wait(self, seconds):
        self.waits.append(seconds)
        self.set()
        return True


def test_continuous_empty_queue_waits_and_stops_without_touching_signal_handlers(monkeypatch):
    stopping, calls = StopAfterWait(), []
    monkeypatch.setattr(worker, "run_once", lambda service: calls.append(service) or False)
    monkeypatch.setattr(worker.signal, "signal", lambda *_: pytest.fail("caller owns injected stop event"))
    service = SimpleNamespace(pond_map_provider=object())
    worker.run_forever(service, stop_event=stopping)
    assert calls == [service] and stopping.waits == [5]


def test_continuous_processed_task_continues_then_empty_queue_waits(monkeypatch, caplog):
    stopping, outcomes, calls = StopAfterWait(), deque([True, False]), []
    monkeypatch.setattr(worker, "run_once", lambda service: calls.append(service) or outcomes.popleft())
    service = SimpleNamespace(pond_map_provider=object())
    with caplog.at_level("INFO", logger=worker.__name__):
        worker.run_forever(service, stop_event=stopping)
    assert calls == [service, service] and stopping.waits == [5]
    assert "已处理" in caplog.text and "识别成功" not in caplog.text


def test_continuous_exception_is_redacted_and_wait_can_stop(monkeypatch, caplog):
    stopping, calls = StopAfterWait(), []

    def fail(_service):
        calls.append(1)
        raise RuntimeError("synthetic-secret-dsn-and-provider-key")

    monkeypatch.setattr(worker, "run_once", fail)
    worker.run_forever(SimpleNamespace(pond_map_provider=object()), stop_event=stopping)
    assert calls == [1] and stopping.waits == [5]
    assert "请检查任务状态" in caplog.text
    assert "synthetic-secret" not in caplog.text
    assert all(record.exc_info is None and record.stack_info is None for record in caplog.records)


def test_continuous_without_provider_never_claims_a_job_or_installs_signals(monkeypatch):
    monkeypatch.setattr(worker, "run_once", lambda *_: pytest.fail("must not touch repository"))
    monkeypatch.setattr(worker.signal, "signal", lambda *_: pytest.fail("must not install handlers"))
    with pytest.raises(RuntimeError, match="塘图识别服务未配置"):
        worker.run_forever(SimpleNamespace(pond_map_provider=None))


@pytest.mark.parametrize("stop_signal", [worker.signal.SIGTERM, worker.signal.SIGINT])
def test_continuous_signals_stop_after_current_step_and_restore_original_handlers(monkeypatch, stop_signal):
    previous = {sig: object() for sig in (worker.signal.SIGTERM, worker.signal.SIGINT)}
    current, installed, calls = dict(previous), [], []

    def install(sig, handler):
        installed.append((sig, handler))
        current[sig] = handler

    def step(_service):
        calls.append(1)
        current[stop_signal](stop_signal, None)
        return True

    monkeypatch.setattr(worker.signal, "getsignal", lambda sig: current[sig])
    monkeypatch.setattr(worker.signal, "signal", install)
    monkeypatch.setattr(worker, "run_once", step)
    worker.run_forever(SimpleNamespace(pond_map_provider=object()))
    assert calls == [1] and current == previous
    assert [sig for sig, _ in installed] == [worker.signal.SIGTERM, worker.signal.SIGINT] * 2


@dataclass
class Reply:
    operation: str
    value: object = None
    commit_error: bool = False
    committed: bool = True


class ScriptRepository:
    """Expected RPC replies only, not a reimplementation of transition SQL."""

    def __init__(self, replies):
        self.replies = deque(replies)
        self.runs, self.events, self.payloads, self.committed = [], [], [], []
        self.claimed = None
        self.claim_arguments = []
        self.claim_parameters = []

    def run(self, actor, organization_id, operation, **kwargs):
        self.runs.append((actor, organization_id, kwargs))
        tx = SimpleNamespace(actor=actor, org=organization_id, credentials=kwargs, reply=None)

        def one(sql, params=()):
            if "pond_map_claim(" in sql:
                assert len(params) in {1, 2} and type(params[0]) is bool
                self.claim_arguments.append(params[0])
                self.claim_parameters.append(params)
                name, body = "CLAIM", None
            else:
                assert "pond_map_transition(" in sql, "unexpected SQL outside scripted protocol"
                assert params[0] == self.claimed["job_id"] and params[1] == self.claimed["lease_token"]
                name = "STARTED" if "'STARTED'" in sql else params[2]
                body = None if name == "STARTED" else params[3].obj
            assert self.replies, "unexpected extra RPC: " + name
            reply = self.replies.popleft()
            assert name == reply.operation
            tx.reply = reply
            if name == "CLAIM" and reply.value is not None:
                self.claimed = deepcopy(reply.value)
            self.events.append("rpc:" + name)
            self.payloads.append((name, deepcopy(body)))
            return {"value": deepcopy(reply.value)}

        tx.one = one
        try:
            result = operation(tx)
        except Exception:
            self.events.append("rollback")
            raise
        reply = tx.reply
        if reply is not None:
            if reply.committed:
                self.events.append("commit:" + reply.operation)
                self.committed.append(reply.operation)
            if reply.commit_error:
                raise FarmError("RETRYABLE_UNAVAILABLE", "synthetic lost commit reply", 503)
        return serializable(result)

    def assert_complete(self):
        assert not self.replies, [reply.operation for reply in self.replies]


def setup(tmp_path, monkeypatch, *, origin="BUSINESS", transport_error=False, invalid_result=False):
    repo = ScriptRepository([])
    media = tmp_path / "private-media"
    media.mkdir()
    key = tmp_path / "synthetic-model-key"
    key.write_text("synthetic-worker-test-key-never-sent")
    key.chmod(0o600)
    content = {
        "items": [
            {
                "code_text": "0034",
                "area_text": "24亩",
                "area_value": "24",
                "area_unit": "亩",
                "bbox": [0.1, 0.2, 0.3, 0.4],
                "readable": True,
                "source_text": "0034 24亩",
                "uncertainties": [],
            }
        ],
        "uncertainties": [],
    }
    if invalid_result:
        content["items"][0]["area_value"] = 24

    def transport(_endpoint, _token, _body, _timeout):
        repo.events.append("outbound")
        assert "STARTED" in repo.committed, "durable marker must precede paid boundary"
        if transport_error:
            raise TimeoutError("synthetic uncertain provider response")
        return json.dumps(
            {
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": json.dumps(content)}],
                    }
                ],
            }
        ).encode()

    provider = PondMapVisionProvider(
        api="responses",
        endpoint="https://api.openai.com/v1/responses",
        allowed_origin="https://api.openai.com",
        model="explicit-synthetic-model",
        key_file=key,
        approved=True,
        transport=transport,
    )
    identifiers = {
        name: str(uuid4())
        for name in [
            "job_id",
            "organization_id",
            "map_id",
            "input_asset_id",
            "created_by",
            "admin_user_id",
            "lease_token",
            "station_id",
        ]
    }
    job = {
        **identifiers,
        "input_map_version": 1,
        "image_sha256": SHA,
        "auth_origin": origin,
        "provider_code": provider.provider_code,
        "model": provider.model,
        "provider_profile": provider.cache_profile,
        "processing_version": PROCESSING_VERSION,
        "state": "RUNNING",
        "result_json": None,
        "attempt_started_at": None,
        "lease_until": "2099-01-01T00:00:00+00:00",
    }
    # Even forged persisted flags must not become trusted repository kwargs.
    job.update(platform_super_admin=True, platform_permission_admin=True, owner_permission_admin=True)
    asset = {
        "asset_id": job["input_asset_id"],
        "sha256": SHA,
        "byte_size": len(PNG),
        "content_type": "image/png",
    }
    path = media / asset["asset_id"]
    path.write_bytes(PNG)
    path.chmod(0o600)
    service = SimpleNamespace(repository=repo, pond_map_provider=provider, private_storage_root=media)
    applied, prepared = [], []

    def authorize(tx, value):
        repo.events.append("authorize")
        assert tx.actor == job["created_by"] and tx.org == job["organization_id"]
        assert all(
            value[key] == job[key]
            for key in [
                "job_id",
                "organization_id",
                "map_id",
                "input_asset_id",
                "created_by",
                "admin_user_id",
                "image_sha256",
                "input_map_version",
                "auth_origin",
                "provider_profile",
            ]
        )
        return {
            "asset_id": job["input_asset_id"],
            "image_sha256": SHA,
            "version": 1,
            "station_id": job["station_id"],
        }

    def prepare(tx, value):
        authorize(tx, value)
        prepared.append(1)
        return asset

    def apply(tx, value, item_id):
        assert tx.actor == value["created_by"] and tx.org == value["organization_id"]
        applied.append(item_id)
        repo.events.append("apply:" + item_id)

    monkeypatch.setattr(worker, "_authorize", authorize)
    monkeypatch.setattr(worker, "_prepare", prepare)
    monkeypatch.setattr(worker, "_auto_item", apply)
    monkeypatch.setattr(
        worker.maps, "item_rows", lambda _tx, _job_id: [{"item_id": "one"}, {"item_id": "two"}]
    )
    return SimpleNamespace(
        service=service,
        repo=repo,
        job=job,
        path=path,
        applied=applied,
        prepared=prepared,
        authorize=authorize,
    )


def plan(h, *replies):
    h.repo.replies.extend(replies)


def started(job, **changes):
    return {**job, "attempt_started_at": "2026-10-18T00:00:00+00:00", **changes}


def saved(job):
    return started(job, result_json={"stored_candidate": "synthetic immutable extraction"}, state="SUCCEEDED")


def test_disabled_provider_requests_saved_only_claim_and_empty_reply_never_reads_media(tmp_path, monkeypatch):
    h = setup(tmp_path, monkeypatch)
    h.service.pond_map_provider = None
    plan(h, Reply("CLAIM", None))
    assert worker.run_once(h.service) is False
    assert h.repo.claim_arguments == [False] and h.prepared == [] and h.applied == []
    assert "outbound" not in h.repo.events
    h.repo.assert_complete()


def test_disabled_provider_can_finish_saved_paid_result_with_no_original_file(tmp_path, monkeypatch):
    h = setup(tmp_path, monkeypatch)
    h.job.update(saved(h.job))
    h.path.unlink()
    h.service.pond_map_provider = None
    plan(h, Reply("CLAIM", h.job), Reply("FINISH", h.job))
    assert worker.run_once(h.service) is True
    assert h.repo.claim_arguments == [False] and h.prepared == [] and h.applied == ["one", "two"]
    assert "outbound" not in h.repo.events
    h.repo.assert_complete()


def test_disabled_provider_rejects_an_unextracted_job_even_if_repository_returns_one(tmp_path, monkeypatch):
    h = setup(tmp_path, monkeypatch)
    h.service.pond_map_provider = None
    plan(h, Reply("CLAIM", h.job), Reply("READ", h.job), Reply("FAILED_BEFORE_ATTEMPT", h.job))
    assert worker.run_once(h.service) is True
    assert h.repo.claim_arguments == [False] and h.prepared == [] and h.applied == []
    assert "outbound" not in h.repo.events
    assert h.repo.payloads[-1] == (
        "FAILED_BEFORE_ATTEMPT",
        {"error_code": "POND_MAP_PROVIDER_NOT_CONFIGURED"},
    )
    h.repo.assert_complete()


def test_empty_claim_does_not_prepare_or_call_provider(tmp_path, monkeypatch):
    h = setup(tmp_path, monkeypatch)
    plan(h, Reply("CLAIM", None))
    assert worker.run_once(h.service) is False
    assert h.repo.events == ["rpc:CLAIM", "commit:CLAIM"] and h.prepared == []
    assert h.repo.claim_arguments == [True]
    h.repo.assert_complete()


@pytest.mark.parametrize("origin", ["BUSINESS", "IAM"])
def test_durable_attempt_then_save_then_each_apply_reenters_original_auth_chain(
    tmp_path, monkeypatch, origin
):
    h = setup(tmp_path, monkeypatch, origin=origin)
    plan(
        h,
        Reply("CLAIM", h.job),
        Reply("STARTED", started(h.job)),
        Reply("EXTRACTION", saved(h.job)),
        Reply("CLAIM", None),
        Reply("FINISH", saved(h.job)),
    )
    assert worker.run_once(h.service) is True
    assert h.repo.events.index("commit:STARTED") < h.repo.events.index("outbound")
    assert h.repo.events.index("commit:EXTRACTION") < h.repo.events.index("apply:one")
    assert h.applied == ["one", "two"] and h.repo.events.count("outbound") == 1
    assert h.repo.claim_parameters == [(True,), (False, h.job["job_id"])]
    creator_runs = [entry for entry in h.repo.runs if entry[0] is not None]
    assert (
        len(creator_runs) == 5
    )  # prepare, STARTED, saved-result access, and two independent apply transactions.
    expected_admin = h.job["admin_user_id"] if origin == "IAM" else None
    assert all(
        actor == h.job["created_by"]
        and org == h.job["organization_id"]
        and kwargs == {"admin_id": expected_admin}
        for actor, org, kwargs in creator_runs
    )
    result = next(body for op, body in h.repo.payloads if op == "EXTRACTION")
    assert result["image_sha256"] == SHA and result["processing_version"] == PROCESSING_VERSION
    assert result["items"][0]["code_text"] == "0034" and result["items"][0]["area_value"] == "24"
    h.repo.assert_complete()


def test_worker_persists_region_geometry_without_image_bytes(tmp_path, monkeypatch):
    h = setup(tmp_path, monkeypatch)
    manifest = {"original_size": [512, 400], "image_sha256": SHA,
                "views": [{"crop_id": 2, "bounds": [235, 0, 512, 217], "size": [3072, 2407],
                           "sha256": "b" * 64}]}
    report = {"expected_crop_ids": [1], "returned_crop_ids": [1], "all_regions_returned": True,
              "all_scans_complete": True, "scans": [{"crop_id": 1, "scan_status": "COMPLETE"}],
              "observations": [{"position": 0, "crop_id": 1, "local_bbox": [.1, .2, .3, .4],
                                "code_text": "0034#", "source_text": "0034# 24亩"}]}
    original = h.service.pond_map_provider.extract

    def extract_with_manifest(**kwargs):
        return replace(original(**kwargs), image_views=deepcopy(manifest), scan_report=deepcopy(report))

    monkeypatch.setattr(h.service.pond_map_provider, "extract", extract_with_manifest)
    plan(h, Reply("CLAIM", h.job), Reply("STARTED", started(h.job)),
         Reply("EXTRACTION", saved(h.job)), Reply("CLAIM", None), Reply("FINISH", saved(h.job)))
    assert worker.run_once(h.service) is True
    body = next(body for op, body in h.repo.payloads if op == "EXTRACTION")
    assert body["image_views"] == manifest and h.repo.events.count("outbound") == 1
    assert body["scan_report"] == report
    assert "content" not in json.dumps(body["image_views"])
    h.repo.assert_complete()


@pytest.mark.parametrize("targeted", [False, True])
def test_long_call_reclaims_only_its_saved_result_and_applies_with_new_lease_without_recharging(
    tmp_path, monkeypatch, targeted
):
    h = setup(tmp_path, monkeypatch)
    persisted = {**saved(h.job), "apply_state": "PENDING", "lease_until": "2026-10-18T00:00:00+00:00"}
    resumed = {**persisted, "lease_token": str(uuid4()), "lease_until": "2099-01-01T00:00:00+00:00"}

    def authorize(tx, job):
        if "EXTRACTION" in h.repo.committed:
            assert job["lease_token"] == resumed["lease_token"]
        return h.authorize(tx, job)

    monkeypatch.setattr(worker, "_authorize", authorize)
    plan(
        h,
        Reply("CLAIM", h.job),
        Reply("STARTED", started(h.job)),
        Reply("EXTRACTION", persisted),
        Reply("CLAIM", resumed),
        Reply("FINISH", resumed),
    )
    assert worker.run_once(h.service, job_id=h.job["job_id"] if targeted else None) is True
    first_claim = (True, h.job["job_id"]) if targeted else (True,)
    assert h.repo.claim_parameters == [first_claim, (False, h.job["job_id"])]
    assert h.repo.claim_arguments == [True, False]
    assert h.repo.events.count("outbound") == 1 and h.repo.committed.count("STARTED") == 1
    assert h.applied == ["one", "two"]
    assert h.repo.events.index("commit:EXTRACTION") < h.repo.events.index("apply:one")
    h.repo.assert_complete()


@pytest.mark.parametrize("durable", [False, True])
def test_failed_marker_never_calls_provider_and_durable_marker_wins_after_lost_reply(
    tmp_path, monkeypatch, durable
):
    h = setup(tmp_path, monkeypatch)
    current = started(h.job) if durable else h.job
    terminal = "UNKNOWN" if durable else "FAILED_BEFORE_ATTEMPT"
    plan(
        h,
        Reply("CLAIM", h.job),
        Reply("STARTED", current, commit_error=True, committed=durable),
        Reply("READ", current),
        Reply(terminal, current),
    )
    assert worker.run_once(h.service) is True
    assert "outbound" not in h.repo.events and h.applied == []
    assert h.repo.payloads[-1] == (terminal, {"error_code": "POND_MAP_ATTEMPT_NOT_RECORDED"})
    h.repo.assert_complete()


@pytest.mark.parametrize("kind", ["timeout", "invalid-result"])
def test_started_failure_is_unknown_and_next_empty_claim_does_not_recharge(tmp_path, monkeypatch, kind):
    h = setup(
        tmp_path, monkeypatch, transport_error=kind == "timeout", invalid_result=kind == "invalid-result"
    )
    plan(
        h,
        Reply("CLAIM", h.job),
        Reply("STARTED", started(h.job)),
        Reply("READ", started(h.job)),
        Reply("UNKNOWN", started(h.job)),
        Reply("CLAIM", None),
    )
    assert worker.run_once(h.service) is True
    assert worker.run_once(h.service) is False
    assert h.repo.events.count("outbound") == 1 and h.applied == []
    assert all(operation not in {"EXTRACTION", "FINISH"} for operation, _ in h.repo.payloads)
    assert h.repo.payloads[-2][0] == "UNKNOWN"
    expected_code = "POND_MAP_PROVIDER_TIMEOUT" if kind == "timeout" else "POND_MAP_RESULT_INVALID"
    assert h.repo.payloads[-2][1] == {"error_code": expected_code}
    h.repo.assert_complete()


def test_source_hash_mismatch_never_starts_paid_work(tmp_path, monkeypatch):
    h = setup(tmp_path, monkeypatch)
    h.path.write_bytes(b"x" * len(PNG))
    plan(h, Reply("CLAIM", h.job), Reply("READ", h.job), Reply("FAILED_BEFORE_ATTEMPT", h.job))
    assert worker.run_once(h.service) is True
    assert "outbound" not in h.repo.events and all(op != "STARTED" for op, _ in h.repo.payloads)
    assert h.repo.payloads[-1][1] == {"error_code": "POND_MAP_INPUT_INVALID"}
    h.repo.assert_complete()


def test_changed_provider_profile_stops_before_private_read_or_charge(tmp_path, monkeypatch):
    h = setup(tmp_path, monkeypatch)
    h.job["provider_profile"] = "changed-profile"
    plan(h, Reply("CLAIM", h.job), Reply("READ", h.job), Reply("FAILED_BEFORE_ATTEMPT", h.job))
    assert worker.run_once(h.service) is True
    assert h.prepared == [] and "outbound" not in h.repo.events and h.applied == []
    assert h.repo.payloads[-1][1] == {"error_code": "POND_MAP_PROVIDER_CHANGED"}
    h.repo.assert_complete()


def test_result_saved_before_revocation_is_held_without_any_apply(tmp_path, monkeypatch):
    h = setup(tmp_path, monkeypatch)

    def authorize(tx, job):
        if "EXTRACTION" in h.repo.committed:
            raise FarmError("SCOPE_FORBIDDEN", "synthetic current creator lost authority", 403)
        return h.authorize(tx, job)

    monkeypatch.setattr(worker, "_authorize", authorize)
    plan(
        h,
        Reply("CLAIM", h.job),
        Reply("STARTED", started(h.job)),
        Reply("EXTRACTION", saved(h.job)),
        Reply("CLAIM", None),
        Reply("HELD_PERMISSION", saved(h.job)),
    )
    assert worker.run_once(h.service) is True
    assert "EXTRACTION" in h.repo.committed and h.applied == []
    assert h.repo.payloads[-1] == ("HELD_PERMISSION", {})
    h.repo.assert_complete()


def test_apply_only_claim_does_not_read_original_file_or_touch_provider(tmp_path, monkeypatch):
    h = setup(tmp_path, monkeypatch)
    h.job.update(saved(h.job))
    h.path.unlink()
    h.service.pond_map_provider = (
        object()
    )  # No extract/model/profile interface is needed after result persistence.
    plan(h, Reply("CLAIM", h.job), Reply("FINISH", h.job))
    assert worker.run_once(h.service) is True
    assert h.prepared == [] and h.applied == ["one", "two"] and "outbound" not in h.repo.events
    h.repo.assert_complete()


def test_lost_saved_result_reply_resumes_apply_only_without_second_provider_call(tmp_path, monkeypatch):
    h = setup(tmp_path, monkeypatch)
    persisted = saved(h.job)
    resumed = {**persisted, "lease_token": str(uuid4())}
    plan(
        h,
        Reply("CLAIM", h.job),
        Reply("STARTED", started(h.job)),
        Reply("EXTRACTION", persisted, commit_error=True),
        Reply("READ", persisted),
        Reply("CLAIM", resumed),
        Reply("FINISH", resumed),
    )
    assert worker.run_once(h.service) is True
    assert h.applied == [] and h.repo.events.count("outbound") == 1
    assert worker.run_once(h.service) is True
    assert h.applied == ["one", "two"] and h.repo.events.count("outbound") == 1
    h.repo.assert_complete()


@pytest.mark.parametrize("status", [403, 404])
def test_current_per_item_apply_denial_preserves_paid_result_without_unit_write(
    tmp_path, monkeypatch, status
):
    h = setup(tmp_path, monkeypatch)
    h.job.update(saved(h.job))

    def denied(tx, job, _item_id):
        assert tx.actor == job["created_by"] and tx.org == job["organization_id"]
        raise FarmError("SCOPE_FORBIDDEN", "synthetic item boundary lost current authority", status)

    monkeypatch.setattr(worker, "_auto_item", denied)
    plan(h, Reply("CLAIM", h.job), Reply("HELD_PERMISSION", h.job))
    assert worker.run_once(h.service) is True
    assert h.applied == [] and "outbound" not in h.repo.events and h.job["result_json"] is not None
    assert h.repo.payloads[-1] == ("HELD_PERMISSION", {})
    h.repo.assert_complete()


def test_derived_payload_budget_is_checked_before_sql_without_retry_or_truncation(tmp_path, monkeypatch):
    h = setup(tmp_path, monkeypatch)
    original = h.service.pond_map_provider.extract

    def huge_result(**kwargs):
        return replace(original(**kwargs), scan_report={"retained_source": "x" * 1_000_001})

    monkeypatch.setattr(h.service.pond_map_provider, "extract", huge_result)
    plan(h, Reply("CLAIM", h.job), Reply("STARTED", started(h.job)),
         Reply("READ", started(h.job)), Reply("UNKNOWN", started(h.job)), Reply("CLAIM", None))
    assert worker.run_once(h.service) is True and worker.run_once(h.service) is False
    assert h.repo.events.count("outbound") == 1 and h.applied == []
    assert h.repo.payloads[-2] == ("UNKNOWN", {"error_code": "POND_MAP_RESULT_TOO_LARGE"})
    assert not any(op == "EXTRACTION" for op, _ in h.repo.payloads)
    h.repo.assert_complete()


def test_pond_map_metered(tmp_path, monkeypatch):
    h = setup(tmp_path, monkeypatch)
    provider = h.service.pond_map_provider
    provider.transport = meter.metered_transport(provider.transport, read_usage=farm_usage)
    h.job["attempts"] = 1
    plan(
        h,
        Reply("CLAIM", h.job),
        Reply("STARTED", started(h.job)),
        Reply("EXTRACTION", saved(h.job)),
        Reply("CLAIM", None),
        Reply("FINISH", saved(h.job)),
    )
    recorder = Recorder()
    meter.configure(recorder)
    try:
        assert worker.run_once(h.service) is True
    finally:
        meter.configure(None)
    key = CallKey("IOT", "POND_MAP", h.job["job_id"], 1, 1)
    [authorized] = recorder.authorize_calls
    assert authorized["key"] == key and authorized["object_ids"] == []
    assert authorized["tenant_id"] == h.job["organization_id"]
    assert [(r["key"], r["outcome"]) for r in recorder.report_calls] == [(key, "SUCCEEDED")]
    h.repo.assert_complete()
