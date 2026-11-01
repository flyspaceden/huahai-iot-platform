"""显式克隆库：照片内部归档与正常结批均能登记报告更新，不调用模型或出件。"""

import os
from datetime import UTC, datetime

import psycopg
import pytest
from test_photo_capture_dates import scene as isolated_scene  # noqa: F401


@pytest.fixture
def report_scene(request):
    if not all(
        os.environ.get(k)
        for k in ("HUAI_FARM_REHEARSAL_OWNER_DSN_FILE", "HUAI_FARM_REHEARSAL_RUNTIME_DSN_FILE")
    ):
        pytest.skip("只连接显式指定的临时审计克隆库")
    s = request.getfixturevalue("isolated_scene")
    ids, owner_file, _, _, _, post, _ = s
    with psycopg.connect(owner_file.read_text().strip()) as c:
        c.execute(
            "INSERT INTO farm.member_permission_overrides "
            "(organization_id,membership_id,permission_code,allowed,updated_by) "
            "SELECT organization_id,membership_id,'reports.generate',true,user_id "
            "FROM farm.company_memberships WHERE organization_id=%s AND user_id=%s",
            (ids["org"], ids["user"]),
        )
    post("/quality-reports", {"unit_id": ids["ua"], "date_from": "2026-01-01", "date_to": "2026-01-02"}, 202)
    return s


def test_photo_date_owner_can_queue_report_without_receiving_report_table_rights(report_scene):
    ids, owner_file, _, clients, base, _, photo = report_scene
    with psycopg.connect(owner_file.read_text().strip()) as c:
        before = c.execute(
            "SELECT expected_generation FROM farm.quality_reports WHERE organization_id=%s", (ids["org"],)
        ).fetchone()[0]
    pid = photo(datetime.now(UTC).isoformat(), base_key="a")
    response = clients[0].get(base + "/photos/" + pid)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["capture_local_date"], "内部归档日期仍须成功写入"
    with psycopg.connect(owner_file.read_text().strip()) as c:
        after = c.execute(
            "SELECT expected_generation,pending_update FROM farm.quality_reports WHERE organization_id=%s",
            (ids["org"],),
        ).fetchone()
        assert after[0] > before and after[1]
        assert (
            c.execute(
                "SELECT count(*) FROM farm.quality_report_jobs WHERE organization_id=%s AND status='PENDING'",
                (ids["org"],),
            ).fetchone()[0]
            == 1
        )
        assert not c.execute(
            "SELECT has_table_privilege('huahai_farm_photo_date_owner','farm.quality_reports','SELECT')"
        ).fetchone()[0]


def test_batch_end_trigger_keeps_automatic_report_creation_with_internal_identity(report_scene):
    ids, owner_file, _, _, _, post, _ = report_scene
    with psycopg.connect(owner_file.read_text().strip()) as c:
        cycle = str(
            c.execute(
                "SELECT cycle_id FROM farm.unit_cycles "
                "WHERE organization_id=%s AND unit_id=%s AND state='OPEN'",
                (ids["org"], ids["ua"]),
            ).fetchone()[0]
        )
    post(
        "/production/events",
        {
            "event_type": "CLOSE_CYCLE",
            "unit_id": ids["ua"],
            "cycle_id": cycle,
            "occurred_at": datetime.now(UTC).isoformat(),
        },
    )
    with psycopg.connect(owner_file.read_text().strip()) as c:
        row = c.execute(
            "SELECT report_id,expected_generation,pending_update FROM farm.quality_reports "
            "WHERE organization_id=%s AND report_type='BATCH'",
            (ids["org"],),
        ).fetchone()
        assert row and row[1] > 0 and row[2]
        assert (
            c.execute(
                "SELECT count(*) FROM farm.quality_report_jobs "
                "WHERE organization_id=%s AND report_id=%s AND status='PENDING'",
                (ids["org"], row[0]),
            ).fetchone()[0]
            == 1
        )
        attrs = c.execute(
            "SELECT pg_get_userbyid(proowner),prosecdef,proconfig,"
            "has_function_privilege('huahai_farm_runtime',oid,'EXECUTE') "
            "FROM pg_proc WHERE oid='farm.invalidate_quality_reports()'::regprocedure"
        ).fetchone()
        assert attrs == ("huahai_farm_iot_read_owner", True, ["search_path=pg_catalog, pg_temp"], False)
