from uuid import uuid4

from test_phase2_metadata_crud import API_PREFIX as P
from test_phase2_metadata_crud import _app, _client, _post_headers, _repository

from huahai_iot.remote_monitoring import default_bbox


def request(status="UNCONFIRMED"):
    return {"enabled": True, "bbox_wgs84": default_bbox(111.9, 21.73), "ownership_status": status}


def body():
    return {
        "organization_id": "org-a",
        "name": "自动遥感基地",
        "station_type": "AQUACULTURE",
        "province": "广东省",
        "city": "阳江市",
        "district": "江城区",
        "address_detail": "测试地址",
        "longitude": 111.9,
        "latitude": 21.73,
    }


def test_creation_enrolls_location_atomically_and_retries_do_not_create_another_job():
    repo = _repository()
    client, headers = _client(_app(repo), repo, "org-admin-a")
    start = len(repo.list_stations())
    key = "auto-" + uuid4().hex
    first = client.post(P + "/stations", json=body(), headers=_post_headers(headers, key))
    assert first.status_code == 201
    value = first.json()["data"]
    config = value["remote_monitoring"]
    assert config["enabled"] and config["revision"] == 1 and config["ownership_status"] == "CONFIRMED"
    again = client.post(P + "/stations", json=body(), headers=_post_headers(headers, key))
    assert again.json()["data"] == value and len(repo.list_stations()) == start + 1
    code = value["station_code"]
    rename = client.patch(
        P + "/stations/" + code, json={"name": "改名", "version": value["version"]}, headers=headers
    )
    assert rename.status_code == 200 and rename.json()["data"]["remote_monitoring"] == config


def test_company_range_is_saved_confirmed_but_cannot_save_another_company_scope():
    repo = _repository()
    client, headers = _client(_app(repo), repo, "org-admin-a")
    start = len(repo.list_stations())
    # 基地属于所在公司：公司保存的范围直接按已确认保存，旧客户端传“待确认”也一样。
    for status in ("CONFIRMED", "UNCONFIRMED"):
        saved = client.post(
            P + "/stations",
            json={**body(), "remote_monitoring": request(status)},
            headers=_post_headers(headers, uuid4().hex),
        )
        assert saved.status_code == 201
        assert saved.json()["data"]["remote_monitoring"]["ownership_status"] == "CONFIRMED"
    start = len(repo.list_stations())
    foreign = client.post(
        P + "/stations",
        json={**body(), "organization_id": "org-b"},
        headers=_post_headers(headers, uuid4().hex),
    )
    assert foreign.status_code == 403 and len(repo.list_stations()) == start
    invalid = client.post(
        P + "/stations",
        json={**body(), "remote_monitoring": {**request(), "bbox_wgs84": [110, 20, 113, 23]}},
        headers=_post_headers(headers, uuid4().hex),
    )
    assert invalid.status_code == 422 and len(repo.list_stations()) == start


def test_company_range_change_stays_confirmed_and_cas_is_separate_from_other_base_fields():
    repo = _repository()
    app = _app(repo)
    admin, headers = _client(app, repo, "platform")
    first = admin.post(
        P + "/stations",
        json={**body(), "remote_monitoring": request("CONFIRMED")},
        headers=_post_headers(headers, uuid4().hex),
    ).json()["data"]
    company, ch = _client(app, repo, "org-admin-a")
    changed = request()
    changed["bbox_wgs84"][0] -= 0.001
    response = company.patch(
        P + "/stations/" + first["station_code"],
        json={"version": first["version"], "remote_monitoring": changed},
        headers=ch,
    )
    assert response.status_code == 200
    current = response.json()["data"]
    assert current["remote_monitoring"]["revision"] == 2
    assert current["remote_monitoring"]["ownership_status"] == "CONFIRMED"
    stale = admin.patch(
        P + "/stations/" + first["station_code"],
        json={"version": first["version"], "remote_monitoring": request("CONFIRMED")},
        headers=headers,
    )
    assert stale.status_code == 409
    code = current["station_code"]
    rejected = company.patch(
        P + "/stations/" + code, json={"version": current["version"], "longitude": 120}, headers=ch
    )
    assert rejected.status_code == 422
    assert repo.get_station(code).longitude == 111.9
