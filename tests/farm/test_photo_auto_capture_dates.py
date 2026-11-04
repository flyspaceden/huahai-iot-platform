"""022只使用新UUID目录；从真实几何/生产API触发自动归档，不回填旧图。"""

from uuid import uuid4

import psycopg
from test_photo_capture_dates import scene as isolated_scene  # noqa: F401 -- shared isolated pytest fixture

AT = "2026-10-15T16:30:00.123456Z"


def geometry(post, unit, version, x=120, y=30):
    return post(
        "/units/" + unit + "/geometry-versions",
        {
            "expected_version": version,
            "coordinate_system": "WGS84",
            "polygon": [[x, y], [x + 0.002, y], [x + 0.002, y + 0.002], [x, y + 0.002], [x, y]],
            "valid_from": "2026-01-01T00:00:00Z" if version == 1 else f"2026-10-{version - 1:02d}T00:00:00Z",
            "accuracy_m": "1",
            "source": "独立合成AUTO跨基地日期证据",
        },
        200,
    )


def read(client, base, photo):
    response = client.get(base + "/photos/" + photo)
    assert response.status_code == 200, response.text
    return response.json()["data"]


def history(client, base, photo, kind):
    response = client.get(base + "/photos/" + photo + "/" + kind)
    assert response.status_code == 200, response.text
    return response.json()["data"]["items"]


def supplement(client, base, unit):
    response = client.get(base + "/units/" + unit + "/workspace")
    assert response.status_code == 200, response.text
    return {
        "client_command_id": str(uuid4()),
        "event_type": "SUPPLEMENT",
        "unit_id": unit,
        "batch_id": response.json()["data"]["source_batches"][0]["batch_id"],
        "count": "1",
        "occurred_at": "2026-10-16T08:00:00Z",
    }


def test_auto_cross_base_retries_version_correct_day_but_same_base_timezone_does_not_move_it(request):
    ids, _, _, clients, base, post, photo = request.getfixturevalue("isolated_scene")
    client = clients[0]
    geometry(post, ids["ua"], 1)
    geometry(post, ids["ub"], 1, 121, 31)
    pid = photo(AT, latitude=30.001, longitude=120.001, coordinate_system="WGS84", accuracy_m="1")
    first = read(client, base, pid)
    assert first["unit_id"] == ids["ua"] and first["capture_local_date"] == "2026-10-16"
    assert first["time_zone"] == "Asia/Shanghai" and first["date_version"] == 1
    geometry(post, ids["ua"], 2, 122, 32)
    geometry(post, ids["ub"], 2)
    command = supplement(client, base, ids["ub"])
    for _ in range(2):
        result = client.post(base + "/production/events", json=command)
        assert result.status_code == 201, result.text
    moved = read(client, base, pid)
    assert moved["unit_id"] == ids["ub"] and moved["capture_date_station_id"] == ids["b"]
    assert moved["capture_local_date"] == "2026-10-15" and moved["time_zone"] == "America/New_York"
    assert moved["current_version"] == first["current_version"] and moved["date_version"] == 2
    dates = sorted(
        history(client, base, pid, "capture-date-history"),
        key=lambda item: item["date_version"],
        reverse=True,
    )
    assert [(item["date_version"], item["station_id"], item["capture_local_date"]) for item in dates] == [
        (2, ids["b"], "2026-10-15"),
        (1, ids["a"], "2026-10-16"),
    ]
    assert dates[0]["cause"] == "AUTO_ASSIGN" and dates[0]["captured_at"].endswith(".123456+00:00")
    assignments = history(client, base, pid, "assignment-history")
    assert len(assignments) == 2 and {item["station_id"] for item in assignments} == {ids["a"], ids["b"]}
    changed = client.put(
        base + "/stations/" + ids["b"] + "/settings",
        json={"client_command_id": str(uuid4()), "expected_version": 1, "business_timezone": "Asia/Shanghai"},
    )
    assert changed.status_code == 200, changed.text
    geometry(post, ids["ub"], 3)
    post("/production/events", {**command, "client_command_id": str(uuid4())})
    final = read(client, base, pid)
    assert final["assignment_version"] == 3, "新的同基地几何确实触发了自动归档和窄函数"
    assert final["date_version"] == 2 and final["capture_local_date"] == "2026-10-15"
    assert final["time_zone"] == "America/New_York"
    assert (
        sorted(
            history(client, base, pid, "capture-date-history"),
            key=lambda item: item["date_version"],
            reverse=True,
        )
        == dates
    )


def test_auto_unknown_base_does_not_guess_and_legacy_stays_unconfirmed_through_real_retry(request):
    ids, owner_path, _, clients, base, post, photo = request.getfixturevalue("isolated_scene")
    client = clients[0]
    geometry(post, ids["ua"], 1)
    geometry(post, ids["ub"], 1, 121, 31)
    pid = photo(AT, latitude=30.001, longitude=120.001, coordinate_system="WGS84", accuracy_m="1")
    legacy, record, revision, assignment = [str(uuid4()) for _ in range(4)]
    with psycopg.connect(owner_path.read_text().strip()) as c:
        assert c.info.dbname == "huahai_farm_local_20261015" or c.info.dbname.startswith("huahai_farm_audit_")
        c.execute(
            "INSERT INTO farm.business_records(record_id,organization_id,record_kind,original_author_id,current_revision_id,current_version) VALUES(%s,%s,'PHOTO',%s,%s,1)",
            (record, ids["org"], ids["user"], revision),
        )
        c.execute(
            "INSERT INTO farm.record_revisions(revision_id,organization_id,record_id,revision_no,operation,occurred_at,submitted_by,payload_hash,review_requirement) VALUES(%s,%s,%s,1,'CREATE',%s,%s,'independent-auto-legacy','NONE')",
            (revision, ids["org"], record, AT, ids["user"]),
        )
        c.execute(
            "INSERT INTO farm.photo_records(photo_id,organization_id,asset_id,record_id,capture_kind,capture_at,time_source,latitude,longitude,coordinate_system,accuracy_m) SELECT %s,organization_id,asset_id,%s,capture_kind,capture_at,time_source,latitude,longitude,coordinate_system,accuracy_m FROM farm.photo_records WHERE photo_id=%s",
            (legacy, record, pid),
        )
        c.execute(
            "INSERT INTO farm.photo_content_revisions(revision_id,organization_id,photo_id,category_code,effective_capture_at,time_basis) VALUES(%s,%s,%s,'NORMAL',%s,'USER_REPORTED')",
            (revision, ids["org"], legacy, AT),
        )
        c.execute(
            "INSERT INTO farm.photo_assignment_revisions(assignment_id,organization_id,photo_id,revision_id,assignment_version,station_id,unit_id,cycle_id,state,method,geometry_version_id) SELECT %s,organization_id,%s,%s,1,station_id,unit_id,cycle_id,state,'AUTO',geometry_version_id FROM farm.photo_assignment_revisions WHERE assignment_id=(SELECT current_assignment_id FROM farm.photo_records WHERE photo_id=%s)",
            (assignment, legacy, revision, pid),
        )
        c.execute(
            "UPDATE farm.photo_records SET current_assignment_id=%s WHERE photo_id=%s", (assignment, legacy)
        )
    assert read(client, base, legacy)["capture_date_basis"] == "LEGACY_UNCONFIRMED"
    geometry(post, ids["ua"], 2, 122, 32)
    post("/production/events", supplement(client, base, ids["ua"]))
    unknown = read(client, base, pid)
    assert unknown["assignment_state"] == "UNASSIGNED" and unknown["unit_id"] is None
    assert unknown["date_version"] == 1 and unknown["capture_date_station_id"] == ids["a"]
    assert read(client, base, legacy)["current_capture_date_id"] is None
    geometry(post, ids["ub"], 2)
    moved = read(client, base, pid)
    assert moved["unit_id"] == ids["ub"] and moved["capture_local_date"] == "2026-10-15"
    assert moved["date_version"] == 2
    legacy_now = read(client, base, legacy)
    assert legacy_now["unit_id"] == ids["ub"] and legacy_now["current_capture_date_id"] is None
    assert legacy_now["capture_date_basis"] == "LEGACY_UNCONFIRMED"
    assert history(client, base, legacy, "capture-date-history") == []
