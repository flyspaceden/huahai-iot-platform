"""养殖连续操作：只在显式、精确双连接的本轮独立审计库写新UUID公司。"""

import os
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from test_photo_capture_dates import scene as isolated_scene  # noqa: F401


@pytest.fixture
def production_scene(request):
    names = ("HUAI_FARM_REHEARSAL_OWNER_DSN_FILE", "HUAI_FARM_REHEARSAL_RUNTIME_DSN_FILE")
    if not any(os.environ.get(name) for name in names):
        pytest.skip("仅在明确指定的本轮独立审计库运行")
    assert all(os.environ.get(name) for name in names), "必须同时明确两种连接文件"
    assert not os.environ.get("PGSERVICE"), "禁止环境服务配置改变连接目的"
    assert os.environ.get("PGHOSTADDR") in {None, "", "127.0.0.1"}, "禁止环境地址覆盖本机目的"
    assert not os.environ.get("PGOPTIONS"), "禁止额外数据库启动选项"
    assert os.environ.get("HUAI_FARM_REHEARSAL_PORT") == "53425", "禁止连接其他本地数据库"
    settings = [conninfo_to_dict(Path(os.environ[name]).read_text().strip()) for name in names]
    for setting in settings:
        assert setting.get("host") == "127.0.0.1" and setting.get("port") == "53425"
        assert setting.get("hostaddr") in {None, "", "127.0.0.1"}
        assert not setting.get("service") and not setting.get("options")
        assert setting.get("dbname") == "huahai_farm_audit_20261031_f8f0bead"
    assert settings[1].get("user") == "huahai_farm_runtime", "业务请求必须使用受限运行身份"
    ids, owner, _, clients, base, _, _ = request.getfixturevalue("isolated_scene")
    unit = str(uuid4())
    with psycopg.connect(owner.read_text().strip(), hostaddr="127.0.0.1") as connection:
        connection.execute(
            "INSERT INTO farm.production_units(unit_id,organization_id,station_id,group_id,unit_type,name) "
            "VALUES(%s,%s,%s,%s,'POND','生产连续场景审计塘')",
            (unit, ids["org"], ids["a"], ids["ga"]),
        )
    return Scene(clients[0], base, unit, ids["species"], ids["ga"])


class Scene:
    def __init__(self, client, base, unit, species, group):
        self.client, self.base, self.unit, self.species = client, base, unit, species
        self.group = group

    def add_unit(self):
        return self.expect(
            self.client.post(
                self.base + "/units",
                json={
                    "client_command_id": str(uuid4()),
                    "group_id": self.group,
                    "unit_type": "POND",
                    "name": "连续流程塘" + str(uuid4())[-8:],
                },
            ),
            201,
        )["unit_id"]

    def expect(self, response, status=200):
        assert response.status_code == status, response.text
        return response.json()["data"]

    def get(self, path):
        return self.expect(self.client.get(self.base + path))

    def event(self, kind, day, **values):
        body = {
            "client_command_id": str(uuid4()),
            "event_type": kind,
            "occurred_at": f"2026-10-{day:02}T08:00:00Z",
            "unit_id": self.unit,
            **values,
        }
        if kind == "STOCK":
            body = {"count": "100", "species_id": self.species, **body}
        created = self.expect(self.client.post(self.base + "/production/events", json=body), 201)
        return created, body

    def correct(self, original, body, **values):
        replacement = {**deepcopy(body), "client_command_id": str(uuid4()), **values}
        command = {
            "client_command_id": str(uuid4()),
            "expected_version": self.get("/records/" + original["record_id"])["record"]["current_version"],
            "reason": "核对实际作业时间和说明，保留原作业历史",
            "production": replacement,
        }
        result = self.expect(
            self.client.post(
                self.base + "/records/" + original["record_id"] + "/corrections",
                json=command,
            )
        )
        return result, command

    def cycles(self):
        return {row["cycle_id"]: row for row in self.get("/units/" + self.unit + "/cycles")["items"]}


@pytest.mark.parametrize("new_close_day", [9, 10, 11])
def test_historical_close_correction_after_next_round_keeps_both_rounds_and_replays_once(
    production_scene,
    new_close_day,
):
    scene = production_scene
    first, _ = scene.event("STOCK", 1)
    closed, original = scene.event("CLOSE_CYCLE", 10, cycle_id=first["cycle_id"])
    second, _ = scene.event("STOCK", 12)
    second_before = scene.cycles()[second["cycle_id"]]
    corrected, command = scene.correct(
        closed,
        original,
        occurred_at=f"2026-10-{new_close_day:02}T08:00:00Z",
        note="已核对清塘说明",
    )
    replay = scene.expect(
        scene.client.post(
            scene.base + "/records/" + closed["record_id"] + "/corrections",
            json=command,
        )
    )
    assert corrected["revision"] == replay["revision"] == 2
    assert corrected["revision_id"] == replay["revision_id"]
    cycles = scene.cycles()
    assert cycles[first["cycle_id"]]["state"] == "CLOSED"
    assert cycles[first["cycle_id"]]["close_record_id"] == closed["record_id"]
    assert cycles[first["cycle_id"]]["closed_at"] == f"2026-10-{new_close_day:02}T08:00:00+00:00"
    assert cycles[first["cycle_id"]]["date_issue_codes"] == []
    assert cycles[second["cycle_id"]] == second_before
    trace = scene.get("/batches/" + first["batch_id"])
    assert trace["batch"]["status"] == "COMPLETED"
    assert trace["batch"]["end_date"] == f"2026-10-{new_close_day:02}"
    revisions = scene.get("/records/" + closed["record_id"] + "/revisions")["items"]
    assert len(revisions) == 2
    assert next(row for row in revisions if row["revision_no"] == 1)["occurred_at"] == original[
        "occurred_at"
    ].replace("Z", "+00:00")


def test_close_correction_with_real_overlap_keeps_facts_and_marks_both_rounds(production_scene):
    scene = production_scene
    first, _ = scene.event("STOCK", 1)
    closed, original = scene.event("CLOSE_CYCLE", 10, cycle_id=first["cycle_id"])
    second, _ = scene.event("STOCK", 12)
    corrected, _ = scene.correct(closed, original, occurred_at="2026-10-13T08:00:00Z")
    cycles = scene.cycles()
    assert cycles[first["cycle_id"]]["state"] == "CLOSED"
    assert cycles[second["cycle_id"]]["state"] == "OPEN"
    assert all(cycles[key]["date_issue_codes"] == ["CYCLE_DATE_OVERLAP"] for key in cycles)
    assert {
        row["resource_id"] for row in corrected["discrepancies"] if row["reason_code"] == "CYCLE_DATE_OVERLAP"
    } == {first["cycle_id"], second["cycle_id"]}
    assert scene.get("/batches/" + first["batch_id"])["batch"]["status"] == "COMPLETED"
    scene.correct(closed, original)
    assert all(not row["date_issue_codes"] for row in scene.cycles().values())


def test_earlier_close_correction_keeps_already_recorded_harvest_and_marks_date_difference(production_scene):
    scene = production_scene
    first, _ = scene.event("STOCK", 1)
    harvested, harvest_body = scene.event("HARVEST", 9, cycle_id=first["cycle_id"], count="10")
    closed, original = scene.event("CLOSE_CYCLE", 10, cycle_id=first["cycle_id"])
    second, _ = scene.event("STOCK", 12)
    corrected, _ = scene.correct(closed, original, occurred_at="2026-10-08T08:00:00Z")
    cycles = scene.cycles()
    assert cycles[first["cycle_id"]]["state"] == "CLOSED"
    assert cycles[first["cycle_id"]]["date_issue_codes"] == ["EVENT_AFTER_CYCLE_END"]
    assert cycles[second["cycle_id"]]["state"] == "OPEN"
    assert any(row["reason_code"] == "EVENT_AFTER_CYCLE_END" for row in corrected["discrepancies"])
    retained = scene.get("/records/" + harvested["record_id"])
    assert retained["record"]["current_version"] == 1
    assert Decimal(retained["payload"]["count"]) == Decimal(harvest_body["count"])
    assert retained["current_revision"]["occurred_at"] == harvest_body["occurred_at"].replace("Z", "+00:00")


def test_void_historical_close_still_preserves_new_round_and_restores_conflict(production_scene):
    scene = production_scene
    first, _ = scene.event("STOCK", 1)
    closed, _ = scene.event("CLOSE_CYCLE", 10, cycle_id=first["cycle_id"])
    second, _ = scene.event("STOCK", 12)
    result = scene.expect(
        scene.client.post(
            scene.base + "/records/" + closed["record_id"] + "/voids",
            json={
                "client_command_id": str(uuid4()),
                "expected_version": 1,
                "reason": "清塘完全误填，保留新轮并交负责人核对",
            },
        )
    )
    cycles = scene.cycles()
    assert cycles[first["cycle_id"]]["state"] == "CONFLICT"
    assert cycles[second["cycle_id"]]["state"] == "OPEN"
    assert any(row["reason_code"] == "CLOSURE_CONFLICT" for row in result["discrepancies"])


def test_continuous_mixed_sources_split_harvest_mortality_closure_and_late_destination(production_scene):
    scene = production_scene
    a, b, c, d, e = scene.unit, *[scene.add_unit() for _ in range(4)]
    first, _ = scene.event("STOCK", 1, unit_id=a, supplier_name="首次甲", source_reference="甲原始来源")
    second, _ = scene.event(
        "STOCK", 2, unit_id=b, count="80", supplier_name="首次乙", source_reference="乙原始来源"
    )
    supplement, _ = scene.event(
        "SUPPLEMENT",
        2,
        cycle_id=first["cycle_id"],
        batch_id=first["batch_id"],
        count="20",
        occurred_at="2026-10-02T09:00:00Z",
        supplier_name="甲补苗",
        source_reference="甲后补来源",
    )
    scene.event(
        "TRANSFER",
        3,
        source={"cycle_id": first["cycle_id"], "count": "50"},
        destinations=[{"unit_id": c, "count": "30"}, {"unit_id": d, "count": "20"}],
    )
    scene.event(
        "TRANSFER",
        4,
        source={"cycle_id": second["cycle_id"], "count": "40"},
        destinations=[{"unit_id": c, "count": "40"}],
    )
    scene.event(
        "TRANSFER",
        4,
        occurred_at="2026-10-04T09:00:00Z",
        source={"cycle_id": first["cycle_id"], "count": "20"},
        destinations=[{"unit_id": d, "count": "20"}],
    )
    wc = scene.get("/units/" + c + "/workspace")
    wd = scene.get("/units/" + d + "/workspace")
    cc, cd = wc["current_cycle"]["cycle_id"], wd["current_cycle"]["cycle_id"]
    assert Decimal(wc["quantity"]["count"]) == 70
    assert Decimal(wd["quantity"]["count"]) == 40
    assert {row["batch_id"] for row in wc["source_batches"]} == {first["batch_id"], second["batch_id"]}
    # 两笔同一批次来源仍分开；混塘不以批次数量覆盖每次补苗日期/原数。
    assert {
        (row["source_reference"], row["arrival_business_date"], Decimal(row["initial_count"]))
        for row in wc["source_intakes"]
    } == {
        ("甲原始来源", "2026-10-01", Decimal(100)),
        ("乙原始来源", "2026-10-02", Decimal(80)),
        ("甲后补来源", "2026-10-02", Decimal(20)),
    }
    harvested, _ = scene.event("HARVEST", 5, unit_id=c, cycle_id=cc, count="10")
    mortality, mortality_body = scene.event(
        "MORTALITY", 6, unit_id=c, cycle_id=cc, count="5", measurement_basis="ESTIMATED"
    )
    scene.event(
        "TRANSFER", 7, source={"cycle_id": cc, "count": "15"}, destinations=[{"unit_id": d, "count": "15"}]
    )
    scene.event("HARVEST", 8, unit_id=c, cycle_id=cc, count="20")
    scene.correct(mortality, mortality_body, count="7")
    scene.expect(
        scene.client.post(
            scene.base + "/records/" + harvested["record_id"] + "/voids",
            json={
                "client_command_id": str(uuid4()),
                "expected_version": 1,
                "reason": "该笔捕捞误填，撤销但保留历史",
            },
        )
    )
    expected = {a: 50, b: 40, c: 28, d: 55}
    for unit, count in expected.items():
        workspace = scene.get("/units/" + unit + "/workspace")
        assert Decimal(workspace["quantity"]["count"]) == count
        assert workspace["quantity"]["source_precision"] == "UNIT_CYCLE_ONLY"
        if unit in {a, b}:
            assert not any(row["event_type"] in {"MORTALITY", "HARVEST"} for row in workspace["daily_totals"])
    for cycle, unit in [(first["cycle_id"], a), (second["cycle_id"], b), (cc, c)]:
        scene.event("CLOSE_CYCLE", 10, unit_id=unit, cycle_id=cycle)
    assert scene.get("/batches/" + first["batch_id"])["batch"]["status"] == "ACTIVE"
    scene.event("CLOSE_CYCLE", 10, unit_id=d, cycle_id=cd)
    for origin in [first, second]:
        assert scene.get("/batches/" + origin["batch_id"])["batch"]["status"] == "COMPLETED"
    # 普通历史补传更新历史存量，但不重开已经结束的轮次和来源批次。
    scene.event("MORTALITY", 9, unit_id=c, cycle_id=cc, count="3")
    assert Decimal(scene.get("/units/" + c + "/workspace")["quantity"]["count"]) == 25
    assert scene.get("/batches/" + first["batch_id"])["batch"]["status"] == "COMPLETED"
    # 后补转塘揭示仍在养新去向，两个原始批次都恢复，原C塘仍结束；命令重放不多记。
    late, late_body = scene.event(
        "TRANSFER",
        8,
        occurred_at="2026-10-08T09:00:00Z",
        source={"cycle_id": cc, "count": "5"},
        destinations=[{"unit_id": e, "count": "5"}],
    )
    replay = scene.expect(scene.client.post(scene.base + "/production/events", json=late_body), 201)
    assert replay["revision_id"] == late["revision_id"]
    assert any(row["reason_code"] == "LATE_DESTINATION_REOPENED" for row in late["discrepancies"])
    for origin in [first, second]:
        assert scene.get("/batches/" + origin["batch_id"])["batch"]["status"] == "ACTIVE"
        assert (
            next(
                row for row in scene.get("/batches/" + origin["batch_id"])["cycles"] if row["cycle_id"] == cc
            )["state"]
            == "CLOSED"
        )
    we = scene.get("/units/" + e + "/workspace")
    assert Decimal(we["quantity"]["count"]) == 5
    assert len(we["source_intakes"]) == 3
    scene.event("CLOSE_CYCLE", 14, unit_id=e, cycle_id=we["current_cycle"]["cycle_id"])
    assert all(
        scene.get("/batches/" + origin["batch_id"])["batch"]["status"] == "COMPLETED"
        for origin in [first, second]
    )
