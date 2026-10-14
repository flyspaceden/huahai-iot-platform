from fastapi.testclient import TestClient

from scripts.remote_sensing_preview import PREFIX, YONGXING, create_preview_app


def test_local_preview_requires_a_session_and_valid_origin_and_forbids_business_writes():
    client = TestClient(create_preview_app())
    endpoint = PREFIX + "/local-preview/session"
    assert client.get(PREFIX + "/remote-sensing").status_code == 401
    assert client.post(endpoint, json={"role": "platform"}).status_code == 403
    headers = {"Origin": "http://127.0.0.1:4174"}
    assert client.post(endpoint, json={"role": "invalid"}, headers=headers).status_code == 422
    assert (
        client.post(endpoint, json={"role": "platform", "organization_id": "x"}, headers=headers).status_code
        == 422
    )
    assert client.post(endpoint, json={"role": "platform"}, headers=headers).status_code == 200
    assert len(client.get(PREFIX + "/remote-sensing").json()["data"]["items"]) == 2
    assert (
        client.patch(
            PREFIX + f"/stations/{YONGXING}/screen-draft",
            json={"expected_version": 0, "config": {}},
            headers=headers,
        ).status_code
        == 403
    )


def test_local_company_preview_returns_only_own_bases_and_no_unconfirmed_imagery():
    client = TestClient(create_preview_app())
    assert (
        client.post(
            PREFIX + "/local-preview/session",
            json={"role": "company-a"},
            headers={"Origin": "http://127.0.0.1:4174"},
        ).status_code
        == 200
    )
    items = client.get(PREFIX + "/screens").json()["data"]["items"]
    assert {item["station_id"] for item in items} == {YONGXING, "local-overlap-a"}
    assert client.get(PREFIX + "/remote-sensing").json()["data"]["items"] == []
    for dataset in ["pinggang-20261010", "maoming-20260930"]:
        assert client.get(PREFIX + f"/remote-sensing/{dataset}").status_code == 404
        assert client.get(PREFIX + f"/remote-sensing/{dataset}/image").status_code == 404
